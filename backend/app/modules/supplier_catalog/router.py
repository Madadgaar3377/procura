"""Admin API: hierarchical capability selection, supplier products, brands and brand partners.

All endpoints require a platform administrator and operate on exactly one supplier organization
named in the path; every product/partner id is checked to belong to that supplier.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Brand, BrandAlias, Capability, Material, SupplierBrandPartner, SupplierProduct, User
from app.modules.materials.service import normalize_text, normalize_unit
from app.modules.supplier_catalog.imports import router as imports_router
from app.modules.supplier_catalog.service import (
    RELATIONSHIP_TYPES,
    ProductInput,
    ProductResolver,
    add_brand_alias,
    apply_product,
    brand_names,
    brand_partner_rows,
    capability_selection,
    category_tree,
    clean_label,
    derived_keywords,
    find_brands,
    get_or_create_brand,
    load_taxonomy,
    normalize_brand,
    normalize_model,
    product_rows,
    refresh_auto_keywords,
    remove_products,
    require_catalog_tables,
    save_capability_selection,
    similar_brands,
    supplier_or_404,
    sync_capability_links,
    upsert_partner,
)
from app.security import admin_user, audit

router = APIRouter()
router.include_router(imports_router)

Relationship = Literal['brand_partner', 'distributor', 'authorized_distributor', 'authorized_agent', 'manufacturer',
                       'dealer', 'reseller']


# ---------------------------------------------------------------- taxonomy & capabilities

@router.get('/admin/supplier-catalog/category-tree')
def supplier_category_tree(admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    """Discipline → Main Category → Subcategory from Material Master with product counts."""
    return category_tree(db)


@router.get('/admin/suppliers/{org_id}/capability-selection')
def get_capability_selection(org_id: str, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    return capability_selection(db, supplier_or_404(db, org_id))


class CapabilitySelectionInput(BaseModel):
    category_ids: list[str] = Field(max_length=3000)
    remove_unselected: bool = False


@router.put('/admin/suppliers/{org_id}/capability-selection')
def put_capability_selection(org_id: str, payload: CapabilitySelectionInput, admin: User = Depends(admin_user),
                             db: Session = Depends(get_db)):
    """Save many disciplines/main categories/subcategories at once. Re-saving is a no-op.

    Deselected categories are removed only with ``remove_unselected`` and only when they hold no
    supplier products; categories with products are kept and reported.
    """
    org = supplier_or_404(db, org_id, lock=True)
    result = save_capability_selection(db, org, payload.category_ids, payload.remove_unselected)
    audit(db, admin, 'supplier.capability_selection_saved', org_id, org_id, **result)
    db.commit()
    return {**result, **capability_selection(db, org)}


@router.get('/admin/suppliers/{org_id}/catalog/keywords')
def get_derived_keywords(org_id: str, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    return {'groups': derived_keywords(db, supplier_or_404(db, org_id))}


# ---------------------------------------------------------------- products

@router.get('/admin/suppliers/{org_id}/catalog/products')
def list_supplier_products(org_id: str, q: str = Query('', max_length=200), discipline: str = Query('', max_length=60),
                           main_category_id: str = Query('', max_length=36), category_id: str = Query('', max_length=36),
                           brand_id: str = Query('', max_length=36),
                           status: str = Query('', pattern='^(|active|inactive|material_archived)$'),
                           kind: str = Query('', pattern='^(|product|capability_link)$'),
                           limit: int = Query(10, ge=1, le=100), offset: int = Query(0, ge=0),
                           admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    org = supplier_or_404(db, org_id)
    tax = load_taxonomy(db)
    rows = product_rows(db, org, tax)
    facets = {
        'disciplines': sorted({r['discipline'] for r in rows if r['discipline']}),
        'categories': sorted(({'id': r['category_id'], 'discipline': r['discipline'], 'main_category': r['main_category'],
                               'subcategory': r['subcategory']} for r in rows if r['category_id']),
                             key=lambda c: ((c['main_category'] or ''), (c['subcategory'] or ''))),
        'brands': sorted({(r['brand_id'], r['brand']) for r in rows if r['brand_id']}, key=lambda b: b[1].casefold()),
    }
    facets['categories'] = list({c['id']: c for c in facets['categories']}.values())
    facets['brands'] = [{'id': b[0], 'name': b[1]} for b in facets['brands']]
    if discipline:
        rows = [r for r in rows if (r['discipline'] or '') == discipline]
    if main_category_id:
        rows = [r for r in rows if r['main_category_id'] == main_category_id]
    if category_id:
        rows = [r for r in rows if r['category_id'] == category_id]
    if brand_id:
        rows = [r for r in rows if r['brand_id'] == brand_id]
    if status:
        rows = [r for r in rows if r['status'] == status]
    if kind:
        rows = [r for r in rows if r['kind'] == kind]
    needle = normalize_text(q)
    if needle:
        def text(r):
            return normalize_text(' '.join(filter(None, [r['description'], r.get('description_ar'), r['brand'], r['model'],
                                                         r['main_category'], r['subcategory'], r['discipline']])))
        rows = [r for r in rows if all(term in text(r) for term in needle.split())]
    rows.sort(key=lambda r: (r['discipline'] or '~', r['main_category'] or '~', r['subcategory'] or '~',
                             r['description'].casefold(), (r['brand'] or '').casefold(), r['model'] or ''))
    return {'total': len(rows), 'limit': limit, 'offset': offset, 'items': rows[offset:offset + limit], 'facets': facets}


class LinkProductsInput(BaseModel):
    material_ids: list[str] = Field(min_length=1, max_length=500)
    brand_id: str | None = Field(default=None, max_length=36)
    brand_name: str | None = Field(default=None, max_length=150)
    model: str = Field(default='', max_length=150)


@router.post('/admin/suppliers/{org_id}/catalog/products/link')
def link_existing_products(org_id: str, payload: LinkProductsInput, admin: User = Depends(admin_user),
                           db: Session = Depends(get_db)):
    """Link selected Material Master products to the supplier without creating master records."""
    require_catalog_tables(db)
    org = supplier_or_404(db, org_id, lock=True)
    brand_name = ''
    if payload.brand_id:
        brand = db.get(Brand, payload.brand_id)
        if not brand:
            raise HTTPException(422, 'Brand not found')
        brand_name = brand.name
    elif payload.brand_name:
        brand_name = clean_label(payload.brand_name, 150)
    rows = [ProductInput(description='', material_id=mid, brand=brand_name, model=clean_label(payload.model, 150))
            for mid in dict.fromkeys(payload.material_ids)]
    return _apply_rows(db, org, admin, rows, [None] * len(rows), 'material_master')


class ProductRowInput(BaseModel):
    description: str = Field(default='', max_length=250)
    discipline: str = Field(default='', max_length=60)
    main_category: str = Field(default='', max_length=180)
    subcategory: str = Field(default='', max_length=180)
    main_category_id: str | None = Field(default=None, max_length=36)
    subcategory_id: str | None = Field(default=None, max_length=36)
    material_id: str | None = Field(default=None, max_length=36)
    brand: str = Field(default='', max_length=150)
    model: str = Field(default='', max_length=150)
    unit: str = Field(default='', max_length=30)
    specification: str = Field(default='', max_length=4000)
    keywords: str = Field(default='', max_length=1000)
    decision: str | None = Field(default=None, pattern='^(auto|create_new|skip|use_existing:[0-9a-fA-F-]{1,36})$')


class ProductRowsInput(BaseModel):
    rows: list[ProductRowInput] = Field(min_length=1, max_length=200)


@router.post('/admin/suppliers/{org_id}/catalog/products/preview')
def preview_product_rows(org_id: str, payload: ProductRowsInput, admin: User = Depends(admin_user),
                         db: Session = Depends(get_db)):
    """Classify manually entered rows (existing / new / already assigned / possible duplicate / invalid)."""
    require_catalog_tables(db)
    org = supplier_or_404(db, org_id)
    rows = [ProductInput.from_dict(r.model_dump()) for r in payload.rows]
    resolver = ProductResolver(db, org)
    resolver.preload(rows)
    results = []
    for index, row in enumerate(rows):
        resolution = resolver.resolve(row)
        results.append({'index': index, **resolution.as_dict()})
    summary = {}
    for item in results:
        summary[item['status']] = summary.get(item['status'], 0) + 1
    summary['new_brands'] = len({normalize_brand(r['brand_name']) for r in results if r['new_brand'] and r['brand_name']})
    return {'items': results, 'summary': summary}


@router.post('/admin/suppliers/{org_id}/catalog/products/bulk')
def save_product_rows(org_id: str, payload: ProductRowsInput, admin: User = Depends(admin_user),
                      db: Session = Depends(get_db)):
    """Save manual (bulk) rows. Rows needing review are skipped unless a decision is supplied."""
    require_catalog_tables(db)
    org = supplier_or_404(db, org_id, lock=True)
    rows = [ProductInput.from_dict(r.model_dump()) for r in payload.rows]
    decisions = [None if (r.decision in (None, 'auto')) else r.decision for r in payload.rows]
    return _apply_rows(db, org, admin, rows, decisions, 'manual')


def _apply_rows(db: Session, org, admin: User, rows: list[ProductInput], decisions: list[str | None], source: str) -> dict:
    resolver = ProductResolver(db, org)
    resolver.preload(rows)
    links: dict[str, set[str]] = {}
    categories: set[str] = set()
    results = []
    brand_cache: dict = {}
    for index, (row, decision) in enumerate(zip(rows, decisions)):
        resolution = resolver.resolve(row)
        outcome = apply_product(db, resolver, row, resolution, decision, admin, source, None, brand_cache, links)
        if resolution.category_id:
            categories.add(resolution.category_id)
        results.append({'index': index, 'classification': resolution.status, 'result': outcome.status,
                        'message': outcome.message or resolution.message, 'product_id': outcome.product_id,
                        'material_id': outcome.material_id or resolution.material_id,
                        'candidates': resolution.candidates, 'category_id': resolution.category_id})
    sync_capability_links(db, org, links)
    refresh_auto_keywords(db, org.id, categories | set(links))
    summary: dict[str, int] = {}
    for item in results:
        summary[item['result']] = summary.get(item['result'], 0) + 1
    audit(db, admin, 'supplier.products_saved', org.id, org.id, source=source, **summary)
    db.commit()
    return {'items': results, 'summary': summary}


class ProductPatch(BaseModel):
    brand_id: str | None = Field(default=None, max_length=36)
    brand_name: str | None = Field(default=None, max_length=150)
    clear_brand: bool = False
    model: str | None = Field(default=None, max_length=150)
    unit: str | None = Field(default=None, max_length=30)
    specification: str | None = Field(default=None, max_length=4000)
    keywords: str | None = Field(default=None, max_length=1000)
    status: Literal['active', 'inactive'] | None = None


def _owned_product(db: Session, org_id: str, product_id: str) -> SupplierProduct:
    product = db.get(SupplierProduct, product_id)
    if not product or product.org_id != org_id:
        raise HTTPException(404, 'Supplier product not found')
    return product


def _patch_product(db: Session, org, admin: User, product: SupplierProduct, payload: ProductPatch) -> SupplierProduct:
    values = payload.model_dump(exclude_unset=True)
    brand_id = product.brand_id
    if payload.clear_brand:
        brand_id = None
    elif payload.brand_id:
        if not db.get(Brand, payload.brand_id):
            raise HTTPException(422, 'Brand not found')
        brand_id = payload.brand_id
    elif payload.brand_name:
        brand, _ = get_or_create_brand(db, payload.brand_name, admin)
        brand_id = brand.id
    model = clean_label(payload.model, 150) if payload.model is not None else product.model
    if (brand_id or '', normalize_model(model)) != (product.brand_key, product.model_key):
        clash = db.scalar(select(SupplierProduct.id).where(
            SupplierProduct.org_id == org.id, SupplierProduct.material_id == product.material_id,
            SupplierProduct.brand_key == (brand_id or ''), SupplierProduct.model_key == normalize_model(model),
            SupplierProduct.id != product.id))
        if clash:
            raise HTTPException(409, 'This supplier already offers this product with the same brand and model')
    product.brand_id, product.brand_key = brand_id, brand_id or ''
    product.model, product.model_key = model, normalize_model(model)
    if 'unit' in values and payload.unit is not None:
        product.unit = normalize_unit(payload.unit) if payload.unit.strip() else ''
    if 'specification' in values and payload.specification is not None:
        product.specification = payload.specification.strip()
    if 'keywords' in values and payload.keywords is not None:
        product.keywords = payload.keywords.strip()
    if payload.status:
        product.status = payload.status
    return product


@router.patch('/admin/suppliers/{org_id}/catalog/products/{product_id}')
def update_supplier_product(org_id: str, product_id: str, payload: ProductPatch, admin: User = Depends(admin_user),
                            db: Session = Depends(get_db)):
    """Edit one offering. A ``link:<material_id>`` id adopts a legacy capability link as a product."""
    require_catalog_tables(db)
    org = supplier_or_404(db, org_id, lock=True)
    if product_id.startswith('link:'):
        material_id = product_id.split(':', 1)[1]
        linked = any(material_id in (ids or []) for ids in db.scalars(
            select(Capability.material_ids).where(Capability.org_id == org.id)))
        material = db.get(Material, material_id)
        if not linked or not material:
            raise HTTPException(404, 'Supplier product not found')
        product = db.scalar(select(SupplierProduct).where(
            SupplierProduct.org_id == org.id, SupplierProduct.material_id == material_id,
            SupplierProduct.brand_key == '', SupplierProduct.model_key == ''))
        if product is None:
            product = SupplierProduct(org_id=org.id, material_id=material_id,
                                      category_id=material.subcategory_id or material.category_id, brand_key='', model='',
                                      model_key='', status='active', source='material_master', created_by=admin.id)
            db.add(product)
            db.flush()
    else:
        product = _owned_product(db, org.id, product_id)
    try:
        _patch_product(db, org, admin, product, payload)
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, 'This supplier already offers this product with the same brand and model') from exc
    if product.status == 'active':
        sync_capability_links(db, org, {product.category_id: {product.material_id}})
    refresh_auto_keywords(db, org.id, [product.category_id])
    audit(db, admin, 'supplier.product_updated', org.id, product.id, fields=sorted(payload.model_dump(exclude_unset=True)))
    db.commit()
    return {'saved': True, 'id': product.id}


class ProductIdsInput(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)


@router.post('/admin/suppliers/{org_id}/catalog/products/remove')
def remove_supplier_products(org_id: str, payload: ProductIdsInput, admin: User = Depends(admin_user),
                             db: Session = Depends(get_db)):
    """Remove offerings from the supplier. Material Master, prices and other suppliers are untouched."""
    org = supplier_or_404(db, org_id, lock=True)
    result = remove_products(db, org, list(dict.fromkeys(payload.ids)))
    audit(db, admin, 'supplier.products_removed', org.id, org.id, ids=payload.ids[:100], **result)
    db.commit()
    return result


class BulkProductUpdate(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)
    status: Literal['active', 'inactive'] | None = None
    brand_name: str | None = Field(default=None, max_length=150)


@router.post('/admin/suppliers/{org_id}/catalog/products/bulk-update')
def bulk_update_products(org_id: str, payload: BulkProductUpdate, admin: User = Depends(admin_user),
                         db: Session = Depends(get_db)):
    """Bulk status change or brand assignment. Conflicting brand/model combinations are skipped."""
    require_catalog_tables(db)
    org = supplier_or_404(db, org_id, lock=True)
    products = db.scalars(select(SupplierProduct).where(SupplierProduct.org_id == org.id,
                                                       SupplierProduct.id.in_(payload.ids))).all()
    if len(products) != len(set(i for i in payload.ids if not i.startswith('link:'))):
        raise HTTPException(404, 'One or more products do not belong to this supplier')
    brand_id = None
    if payload.brand_name:
        brand_id = get_or_create_brand(db, payload.brand_name, admin)[0].id
    updated, skipped = 0, 0
    for product in products:
        if brand_id and product.brand_id != brand_id:
            clash = db.scalar(select(SupplierProduct.id).where(
                SupplierProduct.org_id == org.id, SupplierProduct.material_id == product.material_id,
                SupplierProduct.brand_key == brand_id, SupplierProduct.model_key == product.model_key))
            if clash:
                skipped += 1
                continue
            product.brand_id, product.brand_key = brand_id, brand_id
        if payload.status:
            product.status = payload.status
        updated += 1
    db.flush()
    refresh_auto_keywords(db, org.id, {p.category_id for p in products})
    audit(db, admin, 'supplier.products_bulk_updated', org.id, org.id, updated=updated, skipped=skipped)
    db.commit()
    return {'updated': updated, 'skipped': skipped}


# ---------------------------------------------------------------- brands

@router.get('/admin/brands')
def search_brands(q: str = Query('', max_length=100), limit: int = Query(20, ge=1, le=50),
                  admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    require_catalog_tables(db)
    key = normalize_brand(q)
    query = select(Brand).where(Brand.active.is_(True))
    if key:
        escaped = key.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        alias_hits = select(BrandAlias.brand_id).where(BrandAlias.normalized_alias.like(f'%{escaped}%', escape='\\'))
        query = query.where(or_(Brand.normalized_name.like(f'%{escaped}%', escape='\\'), Brand.id.in_(alias_hits)))
    brands = db.scalars(query.order_by(func.length(Brand.normalized_name), Brand.normalized_name).limit(limit)).all()
    names = brand_names(db, [b.id for b in brands])
    return [{'id': b.id, 'name': b.name, 'aliases': names.get(b.id, {}).get('aliases', [])} for b in brands]


class BrandInput(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    aliases: list[str] = Field(default_factory=list, max_length=20)
    allow_similar: bool = False


@router.post('/admin/brands')
def create_brand(payload: BrandInput, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    """Create a brand unless the name or an approved alias already identifies one.

    Near-identical spellings are returned for confirmation (``allow_similar``) instead of
    being merged automatically.
    """
    require_catalog_tables(db)
    existing = find_brands(db, [payload.name]).get(normalize_brand(payload.name))
    if existing:
        return {'brand': {'id': existing.id, 'name': existing.name}, 'created': False, 'duplicate': True}
    if not payload.allow_similar:
        similar = similar_brands(db, payload.name)
        if similar:
            return {'brand': None, 'created': False, 'duplicate': False,
                    'similar': [{'id': b.id, 'name': b.name} for b in similar]}
    brand, created = get_or_create_brand(db, payload.name, admin, payload.aliases)
    audit(db, admin, 'brand.created', None, brand.id, name=brand.name)
    db.commit()
    return {'brand': {'id': brand.id, 'name': brand.name}, 'created': created, 'duplicate': not created}


class AliasInput(BaseModel):
    alias: str = Field(min_length=1, max_length=150)


@router.post('/admin/brands/{brand_id}/aliases')
def add_alias(brand_id: str, payload: AliasInput, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    require_catalog_tables(db)
    brand = db.get(Brand, brand_id)
    if not brand:
        raise HTTPException(404, 'Brand not found')
    added = add_brand_alias(db, brand, payload.alias)
    audit(db, admin, 'brand.alias_added', None, brand.id, alias=payload.alias)
    db.commit()
    return {'added': added}


# ---------------------------------------------------------------- brand partners

@router.get('/admin/suppliers/{org_id}/brand-partners')
def list_brand_partners(org_id: str, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    org = supplier_or_404(db, org_id)
    require_catalog_tables(db)
    return {'items': brand_partner_rows(db, org), 'relationship_types': list(RELATIONSHIP_TYPES)}


class PartnerInput(BaseModel):
    brand_ids: list[str] = Field(default_factory=list, max_length=200)
    brand_names: list[str] = Field(default_factory=list, max_length=200)
    relationship_type: Relationship = 'brand_partner'
    category_ids: list[str] | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=1000)
    confirm_authorization: bool = False


@router.post('/admin/suppliers/{org_id}/brand-partners')
def add_brand_partners(org_id: str, payload: PartnerInput, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    """Assign several existing and/or new brands to the supplier in one operation."""
    require_catalog_tables(db)
    org = supplier_or_404(db, org_id, lock=True)
    brands = []
    for brand_id in dict.fromkeys(payload.brand_ids):
        brand = db.get(Brand, brand_id)
        if not brand:
            raise HTTPException(422, 'Brand not found')
        brands.append(brand)
    created_brands = 0
    for name in payload.brand_names:
        if clean_label(name, 150):
            brand, created = get_or_create_brand(db, name, admin)
            created_brands += int(created)
            brands.append(brand)
    if not brands:
        raise HTTPException(422, 'Choose at least one brand')
    added = 0
    for brand in {b.id: b for b in brands}.values():
        _, created = upsert_partner(db, org, brand, admin, relationship_type=payload.relationship_type,
                                    category_ids=payload.category_ids, notes=payload.notes,
                                    confirm_authorization=payload.confirm_authorization)
        added += int(created)
    audit(db, admin, 'supplier.brand_partners_added', org.id, org.id, added=added, brands_created=created_brands)
    db.commit()
    return {'added': added, 'already_assigned': len({b.id for b in brands}) - added, 'brands_created': created_brands,
            'items': brand_partner_rows(db, org)}


class PartnerPatch(BaseModel):
    relationship_type: Relationship | None = None
    category_ids: list[str] | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=1000)
    authorization_status: Literal['unconfirmed', 'confirmed'] | None = None


@router.patch('/admin/suppliers/{org_id}/brand-partners/{partner_id}')
def update_brand_partner(org_id: str, partner_id: str, payload: PartnerPatch, admin: User = Depends(admin_user),
                         db: Session = Depends(get_db)):
    require_catalog_tables(db)
    org = supplier_or_404(db, org_id, lock=True)
    partner = db.get(SupplierBrandPartner, partner_id)
    if not partner or partner.org_id != org.id:
        raise HTTPException(404, 'Brand partner not found')
    brand = db.get(Brand, partner.brand_id)
    relationship = payload.relationship_type or partner.relationship_type
    if payload.authorization_status == 'confirmed' and relationship not in {'authorized_distributor', 'authorized_agent'}:
        raise HTTPException(422, 'Only authorized distributor or agent relationships can be confirmed')
    if payload.authorization_status == 'unconfirmed':
        partner.authorization_status, partner.authorization_confirmed_at, partner.authorization_confirmed_by = 'unconfirmed', None, None
    upsert_partner(db, org, brand, admin, relationship_type=relationship, category_ids=payload.category_ids,
                   notes=payload.notes, confirm_authorization=payload.authorization_status == 'confirmed')
    audit(db, admin, 'supplier.brand_partner_updated', org.id, partner.id, fields=sorted(payload.model_dump(exclude_unset=True)))
    db.commit()
    return {'saved': True, 'items': brand_partner_rows(db, org)}


@router.delete('/admin/suppliers/{org_id}/brand-partners/{partner_id}')
def remove_brand_partner(org_id: str, partner_id: str, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    """Remove the supplier-level relationship only; product brand mappings are kept."""
    require_catalog_tables(db)
    org = supplier_or_404(db, org_id, lock=True)
    partner = db.get(SupplierBrandPartner, partner_id)
    if not partner or partner.org_id != org.id:
        raise HTTPException(404, 'Brand partner not found')
    products = int(db.scalar(select(func.count()).where(SupplierProduct.org_id == org.id,
                                                        SupplierProduct.brand_id == partner.brand_id)) or 0)
    audit(db, admin, 'supplier.brand_partner_removed', org.id, partner.id, brand_id=partner.brand_id, products_kept=products)
    db.delete(partner)
    db.commit()
    return {'removed': True, 'products_kept': products}
