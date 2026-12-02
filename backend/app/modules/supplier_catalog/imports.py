"""Supplier-specific product import (Excel/CSV) with column mapping, preview, review and apply.

Lifecycle of an ``import_batches`` row with ``kind='supplier_products'``:

    mapping_required -> queued_preview -> previewing -> preview_ready -> queued_apply -> applying -> completed

Small files (``INLINE_ROWS`` or fewer) are processed in the request. Larger files are processed by
the existing import worker lane (``python -m app.material_import_worker --lane imports``) in bounded
steps with short transactions, so RFQ matching (its own lane) never waits for an import and an
import never enqueues RFQ matching. Every row is re-resolved at apply time and supplier products
are unique per (supplier, material, brand, model), so applying the same file twice is idempotent.
"""
from __future__ import annotations

import csv
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta
from io import BytesIO, StringIO
from itertools import islice
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app import catalog_cache
from app.database import get_db
from app.import_storage import get_import_storage
from app.models import ImportBatch, ImportedRow, User
from app.modules.materials.service import normalize_text
from app.modules.organizations.supplier_admin import split_discipline
from app.modules.pricebooks.imports import _clean_cell, _select_data_sheet
from app.modules.supplier_catalog.service import (
    REVIEW_STATUSES,
    ROW_ASSIGNED,
    ROW_DUPLICATE,
    ROW_EXISTING,
    ROW_INVALID,
    ROW_NEW,
    ProductInput,
    ProductResolver,
    Resolution,
    add_brand_alias,
    apply_product,
    catalog_tables_ready,
    clean_label,
    find_brands,
    get_or_create_brand,
    load_taxonomy,
    normalize_brand,
    refresh_auto_keywords,
    require_catalog_tables,
    supplier_or_404,
    sync_capability_links,
    upsert_partner,
    RELATIONSHIP_TYPES,
)
from app.security import admin_user, audit

router = APIRouter()

KIND = 'supplier_products'
MAX_ROWS = 10_000
MAX_BYTES = 8_000_000
MAX_COLUMNS = 60
INLINE_ROWS = 200
STEP_ROWS = 300
APPLY_CHUNK = 30
LEASE_SECONDS = 300

FIELDS = ('discipline', 'main_category', 'subcategory', 'description', 'brand', 'model', 'unit', 'specification', 'keywords')
TEMPLATE_HEADERS = ['Discipline', 'Main Category', 'Subcategory', 'Product Description', 'Brand', 'Model', 'Unit',
                    'Specification', 'Matching Keywords (optional)']
HEADER_ALIASES = {
    'discipline': 'discipline', 'trade': 'discipline', 'التخصص': 'discipline',
    'main category': 'main_category', 'main': 'main_category', 'category': 'main_category',
    'main category name': 'main_category', 'الفئة الرئيسية': 'main_category',
    'subcategory': 'subcategory', 'sub category': 'subcategory', 'sub-category': 'subcategory',
    'sub': 'subcategory', 'الفئة الفرعية': 'subcategory',
    'product description': 'description', 'description': 'description', 'product': 'description',
    'product name': 'description', 'item description': 'description', 'material description': 'description',
    'material': 'description', 'item': 'description', 'وصف المنتج': 'description', 'المنتج': 'description',
    'brand': 'brand', 'brands': 'brand', 'make': 'brand', 'manufacturer': 'brand', 'العلامة التجارية': 'brand',
    'model': 'model', 'model no': 'model', 'model number': 'model', 'part number': 'model', 'الموديل': 'model',
    'unit': 'unit', 'uom': 'unit', 'unit of measure': 'unit', 'الوحدة': 'unit',
    'specification': 'specification', 'specifications': 'specification', 'technical specification': 'specification',
    'specs': 'specification', 'المواصفات': 'specification',
    'matching keywords': 'keywords', 'keywords': 'keywords', 'matching keywords (optional)': 'keywords',
    'الكلمات المفتاحية': 'keywords',
}
STATUS_FILTERS = {
    'all': None, 'existing': [ROW_EXISTING], 'new': [ROW_NEW], 'already_assigned': [ROW_ASSIGNED],
    'possible_duplicate': [ROW_DUPLICATE], 'invalid': [ROW_INVALID], 'review': sorted(REVIEW_STATUSES),
    'linked': ['linked'], 'created': ['created'], 'skipped': ['skipped'], 'failed': ['failed'],
}


def _now():
    return datetime.now(UTC)


def _header_key(value: object) -> str:
    raw = normalize_text(_clean_cell(value)).replace('*', '').strip()
    return HEADER_ALIASES.get(raw) or HEADER_ALIASES.get(raw.replace(' (optional)', '')) or ''


def suggest_mapping(headers: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for index, header in enumerate(headers):
        key = _header_key(header)
        if key and key not in mapping:
            mapping[key] = index
    return mapping


def mapping_complete(mapping: dict[str, int]) -> bool:
    return 'description' in mapping and ('subcategory' in mapping or 'main_category' in mapping)


# ---------------------------------------------------------------- file reading

def _read_table(data: bytes, filename: str) -> tuple[list[str], list[list[str]]]:
    """(header row, data rows) from the first visible data sheet; the header is auto-detected."""
    if filename.lower().endswith('.csv'):
        try:
            decoded = data.decode('utf-8-sig')
        except UnicodeDecodeError:
            decoded = data.decode('cp1256', errors='replace')
        rows = [[_clean_cell(v) for v in row[:MAX_COLUMNS]] for row in islice(csv.reader(StringIO(decoded)), MAX_ROWS + 6)]
    else:
        try:
            with ZipFile(BytesIO(data)) as archive:
                infos = archive.infolist()
                if len(infos) > 500 or sum(item.file_size for item in infos) > 64_000_000:
                    raise ValueError('Workbook exceeds the safe expanded size')
        except BadZipFile as exc:
            raise ValueError('File is not a valid .xlsx workbook') from exc
        book = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            sheet = _select_data_sheet(book)
            if sheet is None:
                raise ValueError('Workbook contains no readable worksheet')
            if hasattr(sheet, 'reset_dimensions'):
                sheet.reset_dimensions()
            rows = [[_clean_cell(v) for v in row]
                    for row in sheet.iter_rows(max_col=MAX_COLUMNS, max_row=MAX_ROWS + 6, values_only=True)]
        finally:
            book.close()
    rows = [row for row in rows if any(cell for cell in row)]
    if not rows:
        raise ValueError('The file has no rows')
    header_index = 0
    best = -1
    for index, row in enumerate(rows[:5]):
        score = sum(1 for cell in row if _header_key(cell))
        if score > best:
            best, header_index = score, index
    def used(row):
        return max((i + 1 for i, cell in enumerate(row) if cell), default=0)
    width = max([used(rows[header_index]), *(used(row) for row in rows[header_index + 1:])])
    header_row = list(rows[header_index][:width]) + [''] * max(0, width - len(rows[header_index]))
    headers = [cell or f'Column {i + 1}' for i, cell in enumerate(header_row)]
    body = [row[:width] for row in rows[header_index + 1:]]
    if len(body) > MAX_ROWS:
        raise ValueError(f'Import is limited to {MAX_ROWS} data rows')
    return headers, body


def _row_values(row: list[str], mapping: dict[str, int]) -> dict:
    return {field: (row[index] if index < len(row) else '') for field, index in mapping.items()}


# ---------------------------------------------------------------- template

def product_template(db: Session) -> BytesIO:
    tax = load_taxonomy(db)
    book = Workbook()
    sheet = book.active
    sheet.title = 'Products'
    sheet.append(TEMPLATE_HEADERS)
    fill = PatternFill('solid', fgColor='1F3A5F')
    for index, cell in enumerate(sheet[1], start=1):
        cell.font = Font(bold=True, color='FFFFFF')
        cell.fill = fill
        cell.alignment = Alignment(vertical='center', wrap_text=True)
        sheet.column_dimensions[cell.column_letter].width = 42 if index == 4 else 24
    sheet.freeze_panes = 'A2'
    guide = book.create_sheet('Instructions')
    for line in (
        ['Procumaterial supplier product import'],
        ['Required: Product Description and the category (Main Category and/or Subcategory).'],
        ['Optional: Discipline, Brand, Model, Unit, Specification and Matching Keywords.'],
        ['Use the category names from the "Categories reference" sheet. Existing products are linked, not duplicated.'],
        ['Rows with the same product but a different Brand or Model are kept as separate supplier offerings.'],
        ['Separate several matching keywords with semicolons. Keywords are optional; they are derived automatically.'],
    ):
        guide.append(line)
    guide.column_dimensions['A'].width = 110
    reference = book.create_sheet('Categories reference')
    reference.append(['Discipline', 'Main Category', 'Subcategory'])
    for cell in reference[1]:
        cell.font = Font(bold=True)
    for main in sorted((c for c in tax.categories.values() if not c.parent_id), key=lambda c: c.name_en.casefold()):
        discipline = ', '.join(d for d in tax.discipline_of_main.get(main.id, []))
        name = split_discipline(main.name_en)[1] or main.name_en
        subs = tax.children.get(main.id, [])
        if not subs:
            reference.append([discipline, name, ''])
        for sid in subs:
            reference.append([discipline, name, tax.categories[sid].name_en])
    for column in 'ABC':
        reference.column_dimensions[column].width = 40
    output = BytesIO()
    book.save(output)
    output.seek(0)
    return output


@router.get('/admin/supplier-catalog/product-import-template')
def download_product_template(admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    return StreamingResponse(product_template(db), media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                             headers={'Content-Disposition': 'attachment; filename="supplier-products-template.xlsx"'})


@router.get('/admin/supplier-catalog/brand-import-template')
def download_brand_template(admin: User = Depends(admin_user)):
    book = Workbook()
    sheet = book.active
    sheet.title = 'Brand partners'
    sheet.append(['Brand', 'Relationship', 'Categories (optional)', 'Aliases (optional)', 'Notes (optional)'])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for column in 'ABCDE':
        sheet.column_dimensions[column].width = 32
    guide = book.create_sheet('Instructions')
    guide.append(['Relationship values: ' + ', '.join(RELATIONSHIP_TYPES)])
    guide.append(['Categories: subcategory or main category names separated by semicolons.'])
    guide.append(['Authorized distributor or agent status is recorded as unconfirmed until an administrator confirms it.'])
    output = BytesIO()
    book.save(output)
    output.seek(0)
    return StreamingResponse(output, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                             headers={'Content-Disposition': 'attachment; filename="brand-partners-template.xlsx"'})


# ---------------------------------------------------------------- batch state

def owned_batch(db: Session, org_id: str, batch_id: str, lock: bool = False) -> ImportBatch:
    query = select(ImportBatch).where(ImportBatch.id == batch_id, ImportBatch.kind == KIND)
    if lock:
        query = query.with_for_update()
    batch = db.scalar(query)
    if not batch or (batch.import_options or {}).get('org_id') != org_id:
        raise HTTPException(404, 'Import not found for this supplier')
    return batch


def _meta(batch: ImportBatch) -> dict:
    return dict(batch.preview_metadata or {})


def _set_meta(batch: ImportBatch, **values):
    meta = _meta(batch)
    meta.update(values)
    batch.preview_metadata = meta


def summarize(db: Session, batch: ImportBatch) -> dict:
    counts = Counter(dict(db.execute(select(ImportedRow.status, func.count()).where(
        ImportedRow.batch_id == batch.id).group_by(ImportedRow.status)).all()))
    new_brands: set[str] = set()
    invalid_categories = 0
    for raw in db.scalars(select(ImportedRow.raw).where(ImportedRow.batch_id == batch.id)):
        classification = (raw or {}).get('classification') or {}
        if classification.get('new_brand') and classification.get('brand_name'):
            new_brands.add(normalize_text(classification['brand_name']))
        if classification.get('status') == ROW_INVALID and classification.get('category_id') is None \
                and (raw or {}).get('row', {}).get('description'):
            invalid_categories += 1
    preview = {key: int(counts.get(key, 0)) for key in (ROW_EXISTING, ROW_NEW, ROW_ASSIGNED, ROW_DUPLICATE, ROW_INVALID)}
    preview['new_brands'] = len(new_brands)
    preview['invalid_categories'] = invalid_categories
    preview['needs_review'] = preview[ROW_DUPLICATE] + preview[ROW_INVALID]
    results = {key: int(counts.get(key, 0)) for key in ('linked', 'created', 'skipped', 'failed')}
    results['already_assigned'] = int(counts.get('applied_already_assigned', 0))
    return {'preview': preview, 'results': results, 'pending': int(counts.get('pending', 0))}


def batch_view(db: Session, batch: ImportBatch, status_filter: str = 'all', limit: int = 10, offset: int = 0) -> dict:
    options = batch.import_options or {}
    meta = _meta(batch)
    statuses = STATUS_FILTERS.get(status_filter)
    query = select(ImportedRow).where(ImportedRow.batch_id == batch.id)
    if statuses is not None:
        if status_filter == 'already_assigned':
            statuses = [ROW_ASSIGNED, 'applied_already_assigned']
        query = query.where(ImportedRow.status.in_(statuses))
    total = int(db.scalar(select(func.count()).select_from(query.subquery())) or 0)
    rows = db.scalars(query.order_by(ImportedRow.row_number).limit(limit).offset(offset)).all()
    return {
        'id': batch.id, 'filename': batch.filename, 'status': batch.status, 'stage': batch.stage,
        'rows': batch.rows, 'completed_rows': batch.completed_rows, 'failure_reason': batch.failure_reason,
        'progress_percent': int(meta.get('progress_percent', 0)), 'processing': 'background' if batch.rows > INLINE_ROWS else 'inline',
        'headers': options.get('headers', []), 'mapping': options.get('mapping') or {},
        'suggested_mapping': options.get('suggested_mapping') or {}, 'fields': list(FIELDS),
        'sample_rows': options.get('sample_rows', []),
        'summary': meta.get('summary') or {'preview': {}, 'results': {}},
        'created_at': batch.created_at, 'updated_at': batch.updated_at,
        'items': [{'id': row.id, 'row_number': row.row_number, 'status': row.status, 'issue': row.issue,
                   'row': (row.raw or {}).get('row', {}), 'classification': (row.raw or {}).get('classification'),
                   'decision': (row.raw or {}).get('decision'), 'result': (row.raw or {}).get('result')}
                  for row in rows],
        'total': total, 'limit': limit, 'offset': offset,
    }


# ---------------------------------------------------------------- processing steps

def _resolution(data: dict | None) -> Resolution:
    data = data or {}
    allowed = Resolution.__dataclass_fields__
    return Resolution(**{k: v for k, v in data.items() if k in allowed})


def _parse_file(db: Session, batch: ImportBatch):
    options = batch.import_options or {}
    data = get_import_storage().read(batch.source_storage_key)
    _, body = _read_table(data, batch.filename)
    mapping = {k: int(v) for k, v in (options.get('mapping') or {}).items()}
    db.execute(delete(ImportedRow).where(ImportedRow.batch_id == batch.id))
    rows = []
    for number, row in enumerate(body, start=1):
        values = _row_values(row, mapping)
        if not any(values.values()):
            continue
        rows.append({'batch_id': batch.id, 'row_number': number, 'status': 'pending', 'raw': {'row': values}})
    for start in range(0, len(rows), 500):
        db.execute(ImportedRow.__table__.insert(), [{'id': str(uuid.uuid4()), 'created_at': _now(), **r}
                                                    for r in rows[start:start + 500]])
    batch.rows = len(rows)
    batch.completed_rows = 0
    batch.stage = 'classify'
    _set_meta(batch, progress_percent=10)


def _classify_step(db: Session, batch: ImportBatch, org) -> bool:
    pending = db.scalars(select(ImportedRow).where(ImportedRow.batch_id == batch.id, ImportedRow.status == 'pending')
                         .order_by(ImportedRow.row_number).limit(STEP_ROWS)).all()
    if not pending:
        return False
    inputs = [ProductInput.from_dict((row.raw or {}).get('row', {})) for row in pending]
    resolver = ProductResolver(db, org)
    resolver.preload(inputs)
    for row, item in zip(pending, inputs):
        resolution = resolver.resolve(item)
        row.status = resolution.status
        row.issue = (resolution.message or None) and resolution.message[:300]
        row.raw = {**(row.raw or {}), 'classification': resolution.as_dict()}
    batch.completed_rows = int(db.scalar(select(func.count()).where(
        ImportedRow.batch_id == batch.id, ImportedRow.status != 'pending')) or 0)
    _set_meta(batch, progress_percent=10 + int(80 * batch.completed_rows / max(1, batch.rows)))
    return True


def _apply_step(db: Session, batch: ImportBatch, org, actor: User | None) -> bool:
    actionable = [ROW_EXISTING, ROW_NEW, ROW_DUPLICATE, ROW_ASSIGNED, ROW_INVALID]
    rows = db.scalars(select(ImportedRow).where(ImportedRow.batch_id == batch.id, ImportedRow.status.in_(actionable))
                      .order_by(ImportedRow.row_number).limit(STEP_ROWS)).all()
    if not rows:
        return False
    tax = load_taxonomy(db)
    brand_cache: dict = {}
    for start in range(0, len(rows), APPLY_CHUNK):
        chunk = rows[start:start + APPLY_CHUNK]
        inputs = [ProductInput.from_dict((row.raw or {}).get('row', {})) for row in chunk]
        resolver = ProductResolver(db, org, tax)
        resolver.preload(inputs)
        links: dict[str, set[str]] = {}
        categories: set[str] = set()
        for row, item in zip(chunk, inputs):
            previous = _resolution((row.raw or {}).get('classification'))
            decision = (row.raw or {}).get('decision')
            current = resolver.resolve(item)
            # A reviewed duplicate keeps its reviewed candidates; everything else is re-resolved
            # against the current database so a repeated import never duplicates.
            if previous.status == ROW_DUPLICATE and current.status == ROW_DUPLICATE and decision:
                current.candidates = previous.candidates or current.candidates
            outcome = apply_product(db, resolver, item, current, decision, actor, 'import', batch.id, brand_cache, links)
            status = 'applied_already_assigned' if outcome.status == 'already_assigned' else outcome.status
            row.status = status
            row.issue = (outcome.message or None) and outcome.message[:300]
            row.raw = {**(row.raw or {}), 'result': {'status': outcome.status, 'material_id': outcome.material_id,
                                                     'product_id': outcome.product_id, 'brand_created': outcome.brand_created}}
            if current.category_id:
                categories.add(current.category_id)
        sync_capability_links(db, org, links)
        refresh_auto_keywords(db, org.id, categories | set(links))
        batch.completed_rows = int(db.scalar(select(func.count()).where(
            ImportedRow.batch_id == batch.id, ImportedRow.status.not_in(actionable))) or 0)
        _set_meta(batch, progress_percent=int(100 * batch.completed_rows / max(1, batch.rows)))
        db.commit()
    return True


def run_step(db: Session, batch: ImportBatch) -> bool:
    """Advance one bounded step. Returns True while more work remains."""
    options = batch.import_options or {}
    org = supplier_or_404(db, options.get('org_id', ''))
    actor = db.get(User, batch.initiated_by)
    try:
        if batch.status in {'queued_preview', 'previewing'}:
            if batch.status == 'queued_preview' or batch.stage == 'parse':
                batch.status = 'previewing'
                _parse_file(db, batch)
                db.commit()
                return True
            if _classify_step(db, batch, org):
                db.commit()
                return True
            batch.status, batch.stage = 'preview_ready', 'review'
            _set_meta(batch, progress_percent=100, summary=summarize(db, batch))
            db.commit()
            return False
        if batch.status in {'queued_apply', 'applying'}:
            batch.status = 'applying'
            if _apply_step(db, batch, org, actor):
                db.commit()
                return True
            batch.status, batch.stage = 'completed', 'done'
            _set_meta(batch, progress_percent=100, summary=summarize(db, batch), finished_at=_now().isoformat())
            audit(db, actor, 'supplier.products_import_completed', org.id, batch.id,
                  results=_meta(batch)['summary']['results'])
            db.commit()
            catalog_cache.invalidate()
            return False
    except ValueError as exc:
        db.rollback()
        batch = db.get(ImportBatch, batch.id)
        batch.status, batch.failure_reason = 'failed', str(exc)[:500]
        db.commit()
    return False


def _run_inline(db: Session, batch: ImportBatch):
    for _ in range(200):
        if not run_step(db, batch):
            break
        db.refresh(batch)


def process_supplier_product_imports(db: Session, max_steps: int = 5) -> list[str]:
    """Import-lane worker entry point: claim one leased batch and advance it a few bounded steps."""
    if not catalog_tables_ready(db):
        return []
    now = _now()
    candidates = db.scalars(select(ImportBatch).where(
        ImportBatch.kind == KIND, ImportBatch.status.in_(['queued_preview', 'previewing', 'queued_apply', 'applying']))
        .order_by(ImportBatch.updated_at).limit(5).with_for_update(skip_locked=True)).all()
    batch = None
    for item in candidates:
        lease = (item.import_options or {}).get('lease_until')
        if not lease or datetime.fromisoformat(lease) < now:
            batch = item
            break
    if batch is None:
        db.rollback()
        return []
    batch.import_options = {**(batch.import_options or {}), 'lease_until': (now + timedelta(seconds=LEASE_SECONDS)).isoformat()}
    db.commit()
    processed = [batch.id]
    try:
        for _ in range(max_steps):
            if not run_step(db, batch):
                break
            db.refresh(batch)
    except Exception:
        db.rollback()
        failed = db.get(ImportBatch, batch.id)
        if failed:
            failed.retry_count = (failed.retry_count or 0) + 1
            if failed.retry_count >= 3:
                failed.status = 'failed'
                failed.failure_reason = 'The import worker could not finish this batch. Saved rows are preserved.'
            db.commit()
        raise
    finally:
        current = db.get(ImportBatch, batch.id)
        if current:
            options = dict(current.import_options or {})
            options.pop('lease_until', None)
            current.import_options = options
            db.commit()
    return processed


# ---------------------------------------------------------------- endpoints

@router.post('/admin/suppliers/{org_id}/product-imports', status_code=201)
def upload_products(org_id: str, file: UploadFile = File(...), admin: User = Depends(admin_user),
                    db: Session = Depends(get_db)):
    require_catalog_tables(db)
    supplier_or_404(db, org_id)
    filename = (file.filename or 'products.xlsx').strip()[:200]
    if not filename.lower().endswith(('.xlsx', '.csv')):
        raise HTTPException(415, 'Upload an .xlsx or .csv file')
    batch = ImportBatch(kind=KIND, filename=filename, status='uploaded', stage='parse', initiated_by=admin.id,
                        import_options={'org_id': org_id}, preview_metadata={'progress_percent': 2})
    db.add(batch)
    db.flush()
    key = f'supplier-products/{org_id}/{batch.id}{".csv" if filename.lower().endswith(".csv") else ".xlsx"}'
    try:
        size, digest = get_import_storage().write(key, file.file, MAX_BYTES)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(413, 'Import file exceeds the 8 MB limit') from exc
    try:
        headers, body = _read_table(get_import_storage().read(key), filename)
    except ValueError as exc:
        db.rollback()
        get_import_storage().delete(key)
        raise HTTPException(422, str(exc)) from exc
    suggested = suggest_mapping(headers)
    batch.source_storage_key, batch.source_bytes, batch.source_sha256 = key, size, digest.hex()
    batch.rows = len(body)
    ready = mapping_complete(suggested)
    batch.import_options = {'org_id': org_id, 'headers': headers, 'suggested_mapping': suggested,
                            'mapping': suggested if ready else None, 'sample_rows': body[:3]}
    batch.status = 'queued_preview' if ready else 'mapping_required'
    audit(db, admin, 'supplier.products_import_uploaded', org_id, batch.id, filename=filename, rows=len(body))
    db.commit()
    if ready and batch.rows <= INLINE_ROWS:
        _run_inline(db, batch)
    db.refresh(batch)
    return batch_view(db, batch)


@router.get('/admin/suppliers/{org_id}/product-imports')
def recent_product_imports(org_id: str, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    supplier_or_404(db, org_id)
    batches = db.scalars(select(ImportBatch).where(ImportBatch.kind == KIND).order_by(ImportBatch.created_at.desc())
                         .limit(50)).all()
    return [{'id': b.id, 'filename': b.filename, 'status': b.status, 'rows': b.rows, 'created_at': b.created_at,
             'summary': _meta(b).get('summary')} for b in batches if (b.import_options or {}).get('org_id') == org_id][:10]


@router.get('/admin/suppliers/{org_id}/product-imports/{batch_id}')
def product_import_status(org_id: str, batch_id: str, status: str = Query('all', max_length=30),
                          limit: int = Query(10, ge=1, le=100), offset: int = Query(0, ge=0),
                          admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    if status not in STATUS_FILTERS:
        raise HTTPException(422, 'Unknown row status filter')
    return batch_view(db, owned_batch(db, org_id, batch_id), status, limit, offset)


class MappingInput(BaseModel):
    mapping: dict[str, int] = Field(max_length=len(FIELDS))


@router.put('/admin/suppliers/{org_id}/product-imports/{batch_id}/mapping')
def set_product_import_mapping(org_id: str, batch_id: str, payload: MappingInput, admin: User = Depends(admin_user),
                               db: Session = Depends(get_db)):
    batch = owned_batch(db, org_id, batch_id, lock=True)
    if batch.status not in {'mapping_required', 'preview_ready', 'failed'}:
        raise HTTPException(409, 'Columns can be mapped only before the import is confirmed')
    headers = (batch.import_options or {}).get('headers', [])
    mapping = {k: v for k, v in payload.mapping.items() if k in FIELDS}
    if any(v < 0 or v >= len(headers) for v in mapping.values()) or len(set(mapping.values())) != len(mapping):
        raise HTTPException(422, 'Map each field to a different spreadsheet column')
    if not mapping_complete(mapping):
        raise HTTPException(422, 'Map Product Description and Main Category or Subcategory')
    batch.import_options = {**(batch.import_options or {}), 'mapping': mapping}
    batch.status, batch.stage, batch.failure_reason = 'queued_preview', 'parse', None
    db.commit()
    if batch.rows <= INLINE_ROWS:
        _run_inline(db, batch)
    db.refresh(batch)
    return batch_view(db, batch)


class RowDecision(BaseModel):
    decision: str = Field(pattern='^(auto|use_existing|create_new|skip)$')
    material_id: str | None = Field(default=None, max_length=36)
    main_category_id: str | None = Field(default=None, max_length=36)
    subcategory_id: str | None = Field(default=None, max_length=36)


@router.post('/admin/suppliers/{org_id}/product-imports/{batch_id}/rows/{row_id}/decision')
def decide_product_import_row(org_id: str, batch_id: str, row_id: str, payload: RowDecision,
                              admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    batch = owned_batch(db, org_id, batch_id, lock=True)
    if batch.status != 'preview_ready':
        raise HTTPException(409, 'Rows can be reviewed only while the preview is open')
    row = db.scalar(select(ImportedRow).where(ImportedRow.id == row_id, ImportedRow.batch_id == batch.id))
    if not row:
        raise HTTPException(404, 'Import row not found')
    raw = dict(row.raw or {})
    org = supplier_or_404(db, org_id)
    if payload.main_category_id or payload.subcategory_id:
        raw['row'] = {**raw.get('row', {}), 'main_category_id': payload.main_category_id,
                      'subcategory_id': payload.subcategory_id}
        item = ProductInput.from_dict(raw['row'])
        resolver = ProductResolver(db, org)
        resolver.preload([item])
        resolution = resolver.resolve(item)
        raw['classification'] = resolution.as_dict()
        row.status, row.issue = resolution.status, (resolution.message or None) and resolution.message[:300]
    decision = None
    if payload.decision == 'use_existing':
        candidates = {c['id'] for c in (raw.get('classification') or {}).get('candidates', [])}
        if payload.material_id not in candidates:
            raise HTTPException(422, 'Choose one of the suggested existing products')
        decision = f'use_existing:{payload.material_id}'
    elif payload.decision in {'create_new', 'skip'}:
        decision = payload.decision
    raw['decision'] = decision
    row.raw = raw
    _set_meta(batch, summary=summarize(db, batch))
    db.commit()
    return {'id': row.id, 'status': row.status, 'issue': row.issue, 'classification': raw.get('classification'),
            'decision': decision, 'row': raw.get('row')}


@router.post('/admin/suppliers/{org_id}/product-imports/{batch_id}/confirm')
def confirm_product_import(org_id: str, batch_id: str, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    batch = owned_batch(db, org_id, batch_id, lock=True)
    if batch.status in {'queued_apply', 'applying', 'completed'}:
        db.rollback()
        return batch_view(db, owned_batch(db, org_id, batch_id))
    if batch.status != 'preview_ready':
        raise HTTPException(409, 'Wait for the import preview before confirming')
    batch.status, batch.stage = 'queued_apply', 'apply'
    _set_meta(batch, progress_percent=0)
    audit(db, admin, 'supplier.products_import_confirmed', org_id, batch.id, rows=batch.rows)
    db.commit()
    if batch.rows <= INLINE_ROWS:
        _run_inline(db, batch)
    db.refresh(batch)
    return batch_view(db, batch)


# ---------------------------------------------------------------- brand partner import

BRAND_HEADERS = {'brand': 'brand', 'brand name': 'brand', 'brands': 'brand', 'العلامة التجارية': 'brand',
                 'relationship': 'relationship', 'relationship type': 'relationship', 'type': 'relationship',
                 'categories': 'categories', 'categories (optional)': 'categories', 'category': 'categories',
                 'aliases': 'aliases', 'aliases (optional)': 'aliases', 'alias': 'aliases',
                 'notes': 'notes', 'notes (optional)': 'notes'}


@router.post('/admin/suppliers/{org_id}/brand-partners/import')
def import_brand_partners(org_id: str, file: UploadFile = File(...), admin: User = Depends(admin_user),
                          db: Session = Depends(get_db)):
    require_catalog_tables(db)
    org = supplier_or_404(db, org_id, lock=True)
    filename = (file.filename or 'brands.xlsx').strip()
    if not filename.lower().endswith(('.xlsx', '.csv')):
        raise HTTPException(415, 'Upload an .xlsx or .csv file')
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, 'Import file exceeds the 8 MB limit')
    try:
        headers, body = _read_table(data, filename)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    columns = {BRAND_HEADERS.get(normalize_text(h)): i for i, h in enumerate(headers) if BRAND_HEADERS.get(normalize_text(h))}
    if 'brand' not in columns:
        raise HTTPException(422, 'The file needs a Brand column')
    if len(body) > 2000:
        raise HTTPException(422, 'Brand partner import is limited to 2,000 rows')
    tax = load_taxonomy(db)
    resolver = ProductResolver(db, org, tax)
    cache: dict = {}
    result = Counter()
    issues = []
    existing_brands = find_brands(db, [row[columns['brand']] for row in body if columns['brand'] < len(row)])
    for number, row in enumerate(body, start=2):
        def cell(key):
            index = columns.get(key)
            return row[index] if index is not None and index < len(row) else ''
        name = clean_label(cell('brand'), 150)
        if not name:
            result['invalid'] += 1
            issues.append({'row': number, 'issue': 'Brand name is empty'})
            continue
        relationship = normalize_text(cell('relationship')).replace(' ', '_') or 'brand_partner'
        if relationship not in RELATIONSHIP_TYPES:
            issues.append({'row': number, 'issue': f'Unknown relationship "{cell("relationship")}"; saved as brand partner'})
            relationship = 'brand_partner'
        category_ids = []
        for label in [p for p in cell('categories').replace('|', ';').split(';') if p.strip()]:
            leaf, problem = resolver._category(ProductInput(description='x', subcategory=label.strip()))
            if not leaf:
                leaf, problem = resolver._category(ProductInput(description='x', main_category=label.strip()))
                if not leaf:
                    options = resolver._mains_by_name.get(normalize_text(label), [])
                    leaf = options[0].id if len(options) == 1 else None
            if leaf:
                category_ids.append(leaf)
            else:
                issues.append({'row': number, 'issue': f'Category "{label.strip()}" was not found'})
        aliases = [a for a in cell('aliases').replace('|', ';').split(';') if a.strip()]
        known = existing_brands.get(normalize_brand(name))
        brand, created = (known, False) if known else get_or_create_brand(db, name, admin, cache=cache)
        for alias in aliases:
            try:
                add_brand_alias(db, brand, alias)
            except HTTPException as exc:
                issues.append({'row': number, 'issue': str(exc.detail)})
        result['brands_created'] += int(created)
        _, partner_created = upsert_partner(db, org, brand, admin, relationship_type=relationship,
                                            category_ids=category_ids, notes=clean_label(cell('notes'), 1000) or None,
                                            source='import')
        result['assigned' if partner_created else 'already_assigned'] += 1
    audit(db, admin, 'supplier.brand_partners_imported', org_id, org_id, **dict(result))
    db.commit()
    return {'rows': len(body), 'assigned': result['assigned'], 'already_assigned': result['already_assigned'],
            'brands_created': result['brands_created'], 'invalid': result['invalid'], 'issues': issues[:200]}
