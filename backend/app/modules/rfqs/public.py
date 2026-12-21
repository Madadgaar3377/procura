from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, aliased

from app.database import get_db
from app.models import Category, Organization, RFQ, RFQItem, PurchaseOrder, SupplierProduct

router = APIRouter(prefix='/public/rfqs', tags=['Public RFQ Opportunities'])

def open_rfq():
    now = datetime.now(UTC)
    return select(RFQ).join(Organization, Organization.id == RFQ.buyer_org_id).where(
        RFQ.public_display_authorized.is_(True), RFQ.status.in_(['published', 'collecting_quotes']),
        RFQ.response_deadline > now, Organization.is_active.is_(True))

@router.get('/stats')
def stats(db: Session = Depends(get_db)):
    base = open_rfq().subquery()
    total = db.scalar(select(func.count()).select_from(base)) or 0
    items = db.scalar(select(func.count(RFQItem.id)).join(base, RFQItem.rfq_id == base.c.id).where(RFQItem.is_active.is_(True))) or 0
    disciplines = {name: db.scalar(select(func.count(func.distinct(base.c.id))).select_from(base).where(
        select(RFQItem.id).where(RFQItem.rfq_id == base.c.id, RFQItem.is_active.is_(True), func.lower(RFQItem.discipline) == name).exists())) or 0
        for name in ('civil', 'electrical', 'mechanical')}
    return {'total_open_rfqs': total, 'open_rfq_items': items, 'disciplines': disciplines}

@router.get('/activity')
def activity(db: Session = Depends(get_db)):
    closed = db.scalar(select(func.count(RFQ.id)).where(RFQ.status == 'closed')) or 0
    orders = db.scalar(select(func.count(PurchaseOrder.id)).where(PurchaseOrder.status.in_(['issued','acknowledged','partially_delivered','delivered']))) or 0
    products = db.scalar(select(func.count(func.distinct(SupplierProduct.material_id))).join(
        Organization, Organization.id == SupplierProduct.org_id).where(SupplierProduct.status == 'active',
        Organization.is_supplier.is_(True), Organization.is_active.is_(True), Organization.verified_status == 'verified')) or 0
    return {'open_rfqs': stats(db)['total_open_rfqs'], 'closed_rfqs': closed,
            'orders_placed': orders, 'supplier_listed_materials': products}

@router.get('')
def listing(q: str = Query('', max_length=100), discipline: str | None = None,
            page: int = Query(1, ge=1), limit: int = Query(20, ge=1, le=100),
            sort: str = Query('newest', pattern='^(newest|closing_soon)$'), db: Session = Depends(get_db)):
    query = open_rfq()
    if q.strip():
        escaped = q.strip().replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        pattern = f'%{escaped}%'
        query = query.where(or_(
            RFQ.reference.ilike(pattern, escape='\\'),
            RFQ.title.ilike(pattern, escape='\\'),
            select(RFQItem.id).where(
                RFQItem.rfq_id == RFQ.id,
                RFQItem.is_active.is_(True),
                RFQItem.description.ilike(pattern, escape='\\'),
            ).exists(),
        ))
    if discipline:
        query = query.where(select(RFQItem.id).where(RFQItem.rfq_id == RFQ.id, RFQItem.is_active.is_(True),
            func.lower(RFQItem.discipline) == discipline.lower()).exists())
    query = query.order_by(RFQ.response_deadline.asc() if sort == 'closing_soon' else RFQ.published_at.desc())
    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    records = db.scalars(query.offset((page-1)*limit).limit(limit)).all()
    rfq_ids = [r.id for r in records]
    MainCat = aliased(Category)
    SubCat = aliased(Category)
    items_by_rfq: dict[str, list] = {rid: [] for rid in rfq_ids}
    if rfq_ids:
        rows = db.execute(
            select(RFQItem.rfq_id, RFQItem.description, RFQItem.discipline, MainCat.name_en, MainCat.name_ar, SubCat.name_en, SubCat.name_ar)
            .outerjoin(MainCat, MainCat.id == RFQItem.main_category_id)
            .outerjoin(SubCat, SubCat.id == RFQItem.subcategory_id)
            .where(RFQItem.rfq_id.in_(rfq_ids), RFQItem.is_active.is_(True))
            .order_by(RFQItem.line_number, RFQItem.created_at, RFQItem.id)
        ).all()
        for row in rows:
            items_by_rfq[row[0]].append(row)
    soon_cutoff = datetime.now(UTC) + timedelta(days=3)
    out = []
    for r in records:
        rfq_rows = items_by_rfq.get(r.id, [])
        disciplines = list(dict.fromkeys(row[2].strip() for row in rfq_rows if row[2] and row[2].strip()))
        categories = list(dict.fromkeys(
            f'{row[3]} / {row[5]}' if row[3] and row[5] else (row[3] or row[5])
            for row in rfq_rows if row[3] or row[5]
        ))
        categories_ar = list(dict.fromkeys(
            f'{row[4] or row[3]} / {row[6] or row[5]}' if (row[4] or row[3]) and (row[6] or row[5]) else (row[4] or row[3] or row[6] or row[5])
            for row in rfq_rows if row[3] or row[4] or row[5] or row[6]
        ))
        descriptions = list(dict.fromkeys(row[1].strip() for row in rfq_rows if row[1] and row[1].strip()))
        summary = ', '.join(descriptions[:3])
        if len(descriptions) > 3:
            summary += f' (+{len(descriptions) - 3})'
        dl = r.response_deadline.replace(tzinfo=UTC) if r.response_deadline.tzinfo is None else r.response_deadline.astimezone(UTC)
        out.append({
            'reference': r.reference,
            'title': r.title,
            'city': r.city,
            'published_at': r.published_at,
            'deadline': r.response_deadline,
            'item_count': len(rfq_rows),
            'disciplines': disciplines,
            'categories': categories[:3],
            'categories_ar': categories_ar[:3],
            'material_summary': summary,
            'closing_soon': dl <= soon_cutoff,
        })
    return {'items': out, 'total': total, 'page': page, 'limit': limit}

@router.get('/{reference}')
def detail(reference: str, db: Session = Depends(get_db)):
    rfq = db.scalar(open_rfq().where(RFQ.reference == reference))
    if not rfq:
        raise HTTPException(404, 'RFQ not found')
    lines = db.execute(select(RFQItem, Category).outerjoin(Category, Category.id == RFQItem.main_category_id).where(
        RFQItem.rfq_id == rfq.id, RFQItem.is_active.is_(True))).all()
    return {'reference': rfq.reference, 'title': rfq.title,
        'city': rfq.city, 'deadline': rfq.response_deadline, 'published_at': rfq.published_at,
        'items': [{'description': line.description, 'discipline': line.discipline,
                   'category': category.name_en if category else None} for line, category in lines]}
