"""Set-based, permission-aware Excel (.xlsx) export for selected matched suppliers."""
from __future__ import annotations

from datetime import UTC, datetime
from io import BytesIO
import re
from typing import Literal

from fastapi import HTTPException
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    Capability,
    Category,
    Contact,
    ContactCapability,
    ContactChannel,
    Invitation,
    Material,
    Organization,
    PublicProfileConsent,
    Quotation,
    RFQ,
    RFQItem,
    RFQItemMatch,
    RFQMatch,
    SupplierProduct,
    SupplierProfileDetails,
    User,
)
from app.modules.capabilities.public_details import published_details_batch
from app.modules.organizations.public_profile import consent_available
from app.modules.matching import hierarchical
from app.modules.matching.router import MATCHED_STATUSES, _coverage_status
from app.security import org_member

ExportScope = Literal['product', 'potential', 'total', 'invitations']

EXPORT_COLUMNS: list[tuple[str, str, str, bool]] = [
    # (key, header_label, group, is_phone)
    ('supplier_name', 'Supplier / Company Name', 'supplier', False),
    ('supplier_id', 'Supplier ID', 'supplier', False),
    ('verification_status', 'Verification Status', 'supplier', False),
    ('country', 'Country', 'supplier', False),
    ('city', 'City', 'supplier', False),
    ('address', 'Full Business Address', 'supplier', False),
    ('website', 'Website', 'supplier', False),
    ('business_types', 'Trade / Business Type', 'supplier', False),
    ('disciplines', 'Main Disciplines', 'supplier', False),
    ('main_categories', 'Main Categories', 'supplier', False),
    ('subcategories', 'Subcategories', 'supplier', False),
    ('products_supplied', 'Products / Materials Supplied', 'supplier', False),
    ('contact_name', 'Contact Person Name', 'contact', False),
    ('business_email', 'Business Email', 'contact', False),
    ('additional_emails', 'Additional Business Emails', 'contact', False),
    ('business_phone', 'Business Phone', 'contact', True),
    ('additional_phones', 'Additional Business Phones', 'contact', True),
    ('contact_designation', 'Contact Designation', 'contact', False),
    ('rfq_reference', 'RFQ Reference', 'matching', False),
    ('rfq_title', 'RFQ Title', 'matching', False),
    ('matched_product', 'Matched Product / Material', 'matching', False),
    ('requested_description', 'Requested Product Description', 'matching', False),
    ('supplier_product_description', 'Supplier Matching Product Description', 'matching', False),
    ('match_type', 'Match Type', 'matching', False),
    ('match_status', 'Match Status', 'matching', False),
    ('location_coverage', 'Location Coverage', 'matching', False),
    ('invitation_status', 'Invitation Status', 'matching', False),
    ('quotation_status', 'Quotation Status', 'matching', False),
]

VALID_COLUMN_KEYS = {key for key, _, _, _ in EXPORT_COLUMNS}
COLUMN_META = {key: (label, group, is_phone) for key, label, group, is_phone in EXPORT_COLUMNS}
PHONE_COLUMNS = {key for key, _, _, is_phone in EXPORT_COLUMNS if is_phone}
DEFAULT_COLUMNS = [key for key, _, _, _ in EXPORT_COLUMNS]

_SAFE_FILENAME_RE = re.compile(r'[^A-Za-z0-9._-]+')


def sanitize_export_filename(requested: str | None, rfq_reference: str) -> str:
    today = datetime.now(UTC).strftime('%Y-%m-%d')
    default_name = f'Procumaterial_RFQ_Suppliers_{rfq_reference}_{today}.xlsx'
    if not requested or not requested.strip():
        return default_name
    base = requested.strip().rsplit('/', 1)[-1].rsplit('\\', 1)[-1]
    if base.lower().endswith('.xlsx'):
        base = base[:-5]
    cleaned = _SAFE_FILENAME_RE.sub('_', base).strip('._-')[:120]
    return f'{cleaned or f"Procumaterial_RFQ_Suppliers_{rfq_reference}_{today}"}.xlsx'


def normalize_selected_columns(columns: list[str] | None) -> list[str]:
    if not columns:
        return list(DEFAULT_COLUMNS)
    selected = [col for col in dict.fromkeys(columns) if col in VALID_COLUMN_KEYS]
    if 'supplier_name' not in selected:
        selected.insert(0, 'supplier_name')
    return selected


def _dedupe_join(values: list[str | None], sep: str = '; ') -> str:
    seen: list[str] = []
    seen_lower: set[str] = set()
    for val in values:
        if not val:
            continue
        clean = ' '.join(str(val).split())
        if not clean:
            continue
        key = clean.casefold()
        if key not in seen_lower:
            seen_lower.add(key)
            seen.append(clean)
    return sep.join(seen)


def _format_business_types(types: list | None) -> str:
    if not types:
        return ''
    return _dedupe_join([str(t).replace('_', ' ').title() for t in types if t])


def build_selected_suppliers_workbook(
    db: Session,
    *,
    rfq_id: str,
    supplier_ids: list[str],
    scope: ExportScope,
    columns: list[str] | None,
    user: User,
) -> tuple[bytes, str, int, int]:
    """Build an authoritative XLSX workbook for selected suppliers of an RFQ.

    Returns (xlsx_bytes, filename, exported_count, skipped_count).
    """
    rfq = db.get(RFQ, rfq_id)
    if not rfq:
        raise HTTPException(404, 'RFQ not found')
    org_member(db, user, rfq.buyer_org_id, {'owner', 'manager', 'buyer'})

    unique_ids = list(dict.fromkeys(sid.strip() for sid in supplier_ids if sid and sid.strip()))
    if not unique_ids:
        raise HTTPException(422, 'Select at least one supplier to export')
    if len(unique_ids) > 1000:
        raise HTTPException(422, 'At most 1000 suppliers can be exported at once')

    selected_cols = normalize_selected_columns(columns)

    org_filter = (
        Organization.is_supplier.is_(True),
        Organization.is_active.is_(True),
        Organization.verified_status.not_in({'rejected', 'suspended'}),
        Organization.id.in_(unique_ids),
    )

    # Validate supplier IDs against the permitted scope for this RFQ.
    matches_by_org: dict[str, RFQMatch] = {}
    orgs_by_id: dict[str, Organization] = {}
    invitations_by_org: dict[str, tuple[Invitation, str | None]] = {}

    if scope == 'invitations':
        inv_rows = db.execute(
            select(Invitation, Organization, Quotation.status)
            .join(Organization, Organization.id == Invitation.supplier_org_id)
            .outerjoin(Quotation, Quotation.invitation_id == Invitation.id)
            .where(Invitation.rfq_id == rfq.id, Invitation.status != 'cancelled', *org_filter)
        ).all()
        for inv, org, q_status in inv_rows:
            orgs_by_id[org.id] = org
            invitations_by_org[org.id] = (inv, q_status)
        if orgs_by_id:
            for m in db.scalars(select(RFQMatch).where(RFQMatch.rfq_id == rfq.id, RFQMatch.supplier_org_id.in_(list(orgs_by_id)))).all():
                matches_by_org[m.supplier_org_id] = m
    else:
        allowed_statuses = {
            'product': MATCHED_STATUSES,
            'potential': (hierarchical.POTENTIAL_STATUS,),
            'total': (*MATCHED_STATUSES, hierarchical.POTENTIAL_STATUS),
        }[scope]
        match_rows = db.execute(
            select(RFQMatch, Organization)
            .join(Organization, Organization.id == RFQMatch.supplier_org_id)
            .where(RFQMatch.rfq_id == rfq.id, RFQMatch.status.in_(allowed_statuses), *org_filter)
        ).all()
        for m, org in match_rows:
            matches_by_org[org.id] = m
            orgs_by_id[org.id] = org

    permitted_ids = [sid for sid in unique_ids if sid in orgs_by_id]
    if not permitted_ids:
        raise HTTPException(403, 'None of the selected suppliers are accessible in this RFQ scope')
    skipped_count = len(unique_ids) - len(permitted_ids)

    # Set-based batch loading for all remaining data (zero N+1 queries).
    rfq_items = db.scalars(select(RFQItem).where(RFQItem.rfq_id == rfq.id, RFQItem.is_active.is_(True))).all()
    items_by_id = {item.id: item for item in rfq_items}

    if scope != 'invitations':
        for inv, q_status in db.execute(
            select(Invitation, Quotation.status)
            .outerjoin(Quotation, Quotation.invitation_id == Invitation.id)
            .where(Invitation.rfq_id == rfq.id, Invitation.supplier_org_id.in_(permitted_ids))
        ).all():
            invitations_by_org[inv.supplier_org_id] = (inv, q_status)

    item_matches_by_org: dict[str, list[RFQItemMatch]] = {sid: [] for sid in permitted_ids}
    for row in db.scalars(
        select(RFQItemMatch).where(RFQItemMatch.rfq_id == rfq.id, RFQItemMatch.supplier_org_id.in_(permitted_ids))
    ).all():
        item_matches_by_org.setdefault(row.supplier_org_id, []).append(row)

    # Capabilities & categories & disciplines
    caps_by_org: dict[str, list[Capability]] = {sid: [] for sid in permitted_ids}
    cat_ids: set[str] = {
        cid for item in rfq_items for cid in (item.main_category_id, item.subcategory_id) if cid
    }
    for cap in db.scalars(
        select(Capability).where(
            Capability.org_id.in_(permitted_ids),
            Capability.confirmed.is_(True),
            Capability.accepts_rfqs.is_(True),
            Capability.eligibility_status == 'enabled',
        )
    ).all():
        caps_by_org[cap.org_id].append(cap)
        if cap.category_id:
            cat_ids.add(cap.category_id)
    for rows in item_matches_by_org.values():
        for row in rows:
            if row.category_id:
                cat_ids.add(row.category_id)

    categories = {c.id: c for c in db.scalars(select(Category).where(Category.id.in_(cat_ids))).all()} if cat_ids else {}
    parent_ids = {c.parent_id for c in categories.values() if c.parent_id} - set(categories)
    if parent_ids:
        for c in db.scalars(select(Category).where(Category.id.in_(parent_ids))).all():
            categories[c.id] = c

    # Business types
    profile_details = {
        p.org_id: p
        for p in db.scalars(select(SupplierProfileDetails).where(SupplierProfileDetails.org_id.in_(permitted_ids))).all()
    }

    # Supplier products supplied (from SupplierProduct + Material)
    products_by_org: dict[str, list[str]] = {sid: [] for sid in permitted_ids}
    for org_id, mat_name in db.execute(
        select(SupplierProduct.org_id, Material.name_en)
        .join(Material, Material.id == SupplierProduct.material_id)
        .where(SupplierProduct.org_id.in_(permitted_ids), SupplierProduct.status == 'active')
        .order_by(Material.name_en)
    ).all():
        if len(products_by_org[org_id]) < 25:
            products_by_org[org_id].append(mat_name)

    # Visibility & consent rules
    directory_visible_ids = [
        sid for sid in permitted_ids
        if orgs_by_id[sid].is_supplier and orgs_by_id[sid].is_active and orgs_by_id[sid].verified_status == 'verified'
    ]
    public_by_org = published_details_batch(db, directory_visible_ids, orgs_by_id)
    consented_fields_by_org: dict[str, set[str]] = {}
    if not user.is_admin and directory_visible_ids and consent_available(db):
        for oid, fields in db.execute(
            select(PublicProfileConsent.org_id, PublicProfileConsent.fields)
            .where(PublicProfileConsent.org_id.in_(directory_visible_ids))
        ).all():
            consented_fields_by_org[oid] = set(fields or [])

    # Contacts & channels & capability assignments (only loaded for orgs where contacts are authorized)
    authorized_contact_orgs = (
        permitted_ids
        if user.is_admin
        else [
            sid for sid in directory_visible_ids
            if {'business_email', 'business_phone'} & consented_fields_by_org.get(sid, set())
        ]
    )
    contacts_by_org: dict[str, list[Contact]] = {sid: [] for sid in permitted_ids}
    channels_by_contact: dict[str, list[ContactChannel]] = {}
    cap_links_by_contact: dict[str, list[ContactCapability]] = {}
    if authorized_contact_orgs:
        contacts = db.scalars(
            select(Contact)
            .where(
                Contact.org_id.in_(authorized_contact_orgs),
                Contact.merged_into_contact_id.is_(None),
                Contact.deleted_at.is_(None),
            )
            .order_by(Contact.is_primary.desc(), Contact.created_at, Contact.id)
        ).all()
        contact_ids = [c.id for c in contacts]
        for c in contacts:
            contacts_by_org[c.org_id].append(c)
        if contact_ids:
            for ch in db.scalars(
                select(ContactChannel)
                .where(ContactChannel.contact_id.in_(contact_ids), ContactChannel.kind.in_(['email', 'phone']))
                .order_by(ContactChannel.is_primary.desc(), ContactChannel.created_at)
            ).all():
                channels_by_contact.setdefault(ch.contact_id, []).append(ch)
            for link in db.scalars(
                select(ContactCapability).where(ContactCapability.contact_id.in_(contact_ids))
            ).all():
                cap_links_by_contact.setdefault(link.contact_id, []).append(link)

    # Assemble rows in exact requested order
    export_rows: list[dict[str, str]] = []
    for sid in permitted_ids:
        org = orgs_by_id[sid]
        match = matches_by_org.get(sid)
        inv_tuple = invitations_by_org.get(sid)
        inv, quote_status = inv_tuple if inv_tuple else (None, None)
        im_rows = sorted(
            item_matches_by_org.get(sid, []),
            key=lambda r: (items_by_id[r.rfq_item_id].line_number or 0) if r.rfq_item_id in items_by_id else 0,
        )
        public = public_by_org.get(sid, {})
        consented = consented_fields_by_org.get(sid, set())

        # Disciplines, main categories, subcategories from matched items + confirmed capabilities
        main_cats: list[str] = []
        sub_cats: list[str] = []
        disciplines: list[str] = []
        matched_cap_ids: set[str] = set()
        matched_mat_ids: set[str] = set()
        matched_cat_ids: set[str] = set()

        for row in im_rows:
            item = items_by_id.get(row.rfq_item_id)
            if item and item.discipline:
                disciplines.append(item.discipline)
            if item and item.material_id:
                matched_mat_ids.add(item.material_id)
            cid = row.category_id or (item.subcategory_id if item else None) or (item.main_category_id if item else None)
            if cid and cid in categories:
                matched_cat_ids.add(cid)
                cat = categories[cid]
                if cat.parent_id and cat.parent_id in categories:
                    parent = categories[cat.parent_id]
                    main_cats.append(parent.name_en)
                    sub_cats.append(cat.name_en)
                    disciplines.append(parent.name_en.split(' - ', 1)[0])
                else:
                    main_cats.append(cat.name_en)
                    disciplines.append(cat.name_en.split(' - ', 1)[0])

        for cap in caps_by_org.get(sid, []):
            if cap.category_id in matched_cat_ids or (matched_mat_ids & set(cap.material_ids or [])):
                matched_cap_ids.add(cap.id)
            if not im_rows and cap.category_id in categories:
                cat = categories[cap.category_id]
                if cat.parent_id and cat.parent_id in categories:
                    main_cats.append(categories[cat.parent_id].name_en)
                    sub_cats.append(cat.name_en)
                else:
                    main_cats.append(cat.name_en)

        # Contact resolution: prefer contacts assigned to matched capabilities/materials; never mix fax into phone
        org_contacts = contacts_by_org.get(sid, [])
        relevant_contacts: list[Contact] = []
        if org_contacts:
            for c in org_contacts:
                links = cap_links_by_contact.get(c.id, [])
                if any(
                    link.capability_id in matched_cap_ids or (matched_mat_ids & set(link.material_ids or []))
                    for link in links
                ):
                    relevant_contacts.append(c)
            if not relevant_contacts:
                primary = [c for c in org_contacts if c.is_primary]
                relevant_contacts = primary or [org_contacts[0]]

        emails: list[str] = []
        phones: list[str] = []
        contact_names: list[str] = []
        designations: list[str] = []

        allow_email = user.is_admin or ('business_email' in consented)
        allow_phone = user.is_admin or ('business_phone' in consented)

        if user.is_admin or sid in authorized_contact_orgs:
            for c in relevant_contacts:
                if c.name:
                    contact_names.append(c.name)
                if c.role:
                    designations.append(c.role)
                chs = channels_by_contact.get(c.id, [])
                c_emails = [ch.value for ch in chs if ch.kind == 'email']
                c_phones = [ch.value for ch in chs if ch.kind == 'phone']
                if allow_email:
                    emails.extend(c_emails or ([c.email] if c.email else []))
                if allow_phone:
                    phones.extend(c_phones or ([c.phone] if c.phone else []))

        # Include organization-level business email/phone if authorized
        org_email = org.business_email if user.is_admin else public.get('business_email')
        org_phone = org.business_phone if user.is_admin else public.get('business_phone')
        if org_email:
            emails.append(org_email)
        if org_phone:
            phones.append(org_phone)

        unique_emails = [e for e in _dedupe_join(emails, '\n').split('\n') if e]
        unique_phones = [p for p in _dedupe_join(phones, '\n').split('\n') if p]

        # Contact person fallback to organization general contact if authorized
        if not contact_names and (user.is_admin or allow_email or allow_phone):
            if org.contact_name:
                contact_names.append(org.contact_name)
            if org.designation and not designations:
                designations.append(org.designation)

        # Address & website visibility
        address_val = (org.address or '') if user.is_admin else (public.get('address') or '')
        website_val = (org.website or '') if user.is_admin else (public.get('website') or '')

        # Matching fields
        requested_descs = [items_by_id[r.rfq_item_id].description for r in im_rows if r.rfq_item_id in items_by_id]
        supplier_prod_descs = [
            r.evidence_text for r in im_rows
            if r.evidence_text and r.match_type in (*hierarchical.PRODUCT_TYPES, hierarchical.POTENTIAL_PRODUCT)
        ]
        match_types = [hierarchical.MATCH_LABELS.get(r.match_type, r.match_type) for r in im_rows]
        loc_cov = _coverage_status([{'location': (r.signals or {}).get('location')} for r in im_rows]) if im_rows else 'unknown'

        row_data = {
            'supplier_name': org.name or '',
            'supplier_id': org.id,
            'verification_status': (org.verified_status or '').replace('_', ' ').title(),
            'country': org.country or '',
            'city': org.city or '',
            'address': address_val,
            'website': website_val,
            'business_types': _format_business_types(profile_details[sid].business_types if sid in profile_details else []),
            'disciplines': _dedupe_join(disciplines),
            'main_categories': _dedupe_join(main_cats),
            'subcategories': _dedupe_join(sub_cats),
            'products_supplied': _dedupe_join(products_by_org.get(sid, [])),
            'contact_name': _dedupe_join(contact_names),
            'business_email': unique_emails[0] if unique_emails else '',
            'additional_emails': '; '.join(unique_emails[1:]) if len(unique_emails) > 1 else '',
            'business_phone': unique_phones[0] if unique_phones else '',
            'additional_phones': '; '.join(unique_phones[1:]) if len(unique_phones) > 1 else '',
            'contact_designation': _dedupe_join(designations),
            'rfq_reference': rfq.reference or '',
            'rfq_title': rfq.title or '',
            'matched_product': _dedupe_join(supplier_prod_descs or main_cats),
            'requested_description': _dedupe_join(requested_descs),
            'supplier_product_description': _dedupe_join(supplier_prod_descs),
            'match_type': _dedupe_join(match_types),
            'match_status': (match.status if match else 'invited').replace('_', ' ').title(),
            'location_coverage': loc_cov.replace('_', ' ').title(),
            'invitation_status': (inv.status if inv else 'not_invited').replace('_', ' ').title(),
            'quotation_status': (quote_status or 'not_submitted').replace('_', ' ').title(),
        }
        export_rows.append(row_data)

    # Build XLSX workbook
    wb = Workbook()
    wb.properties.creator = 'Procumaterial'
    wb.properties.title = f'Selected Suppliers - {rfq.reference}'

    ws = wb.active
    ws.title = 'Selected Suppliers'
    ws.views.sheetView[0].showGridLines = True

    header_fill = PatternFill(start_color='1E3A8A', end_color='1E3A8A', fill_type='solid')
    header_font = Font(name='Calibri', size=11, bold=True, color='FFFFFF')
    body_font = Font(name='Calibri', size=10.5, color='0F172A')
    alt_fill = PatternFill(start_color='F8FAFC', end_color='F8FAFC', fill_type='solid')
    border = Border(
        left=Side(style='thin', color='CBD5E1'),
        right=Side(style='thin', color='CBD5E1'),
        top=Side(style='thin', color='CBD5E1'),
        bottom=Side(style='thin', color='CBD5E1'),
    )

    headers = [COLUMN_META[col][0] for col in selected_cols]
    ws.append(headers)
    ws.row_dimensions[1].height = 28
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='left', vertical='center', wrap_text=True)
        cell.border = border

    for r_idx, rdata in enumerate(export_rows, start=2):
        values = [rdata.get(col, '') for col in selected_cols]
        ws.append(values)
        ws.row_dimensions[r_idx].height = 22
        for c_idx, col_key in enumerate(selected_cols, start=1):
            cell = ws.cell(row=r_idx, column=c_idx)
            cell.font = body_font
            cell.border = border
            cell.alignment = Alignment(horizontal='left', vertical='top', wrap_text=True)
            if r_idx % 2 == 1:
                cell.fill = alt_fill
            if col_key in PHONE_COLUMNS:
                cell.number_format = '@'

    ws.freeze_panes = 'A2'
    ws.auto_filter.ref = f'A1:{get_column_letter(len(headers))}{max(1, len(export_rows) + 1)}'

    for c_idx, col_key in enumerate(selected_cols, start=1):
        max_len = len(COLUMN_META[col_key][0])
        for rdata in export_rows[:200]:
            max_len = max(max_len, len(str(rdata.get(col_key, ''))))
        ws.column_dimensions[get_column_letter(c_idx)].width = min(max(max_len + 4, 14), 48)

    # Metadata sheet so header row in Selected Suppliers remains clean and filterable
    info_ws = wb.create_sheet(title='Export Info')
    info_rows = [
        ('Platform', 'Procumaterial'),
        ('RFQ Reference', rfq.reference),
        ('RFQ Title', rfq.title),
        ('Export Scope', scope.replace('_', ' ').title()),
        ('Exported Suppliers', len(export_rows)),
        ('Skipped / Unavailable', skipped_count),
        ('Exported At (UTC)', datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S UTC')),
    ]
    for label, val in info_rows:
        info_ws.append([label, val])
    info_ws.column_dimensions['A'].width = 24
    info_ws.column_dimensions['B'].width = 48

    out = BytesIO()
    wb.save(out)
    return out.getvalue(), sanitize_export_filename(None, rfq.reference), len(export_rows), skipped_count
