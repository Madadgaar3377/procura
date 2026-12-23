"""Shared authoritative supplier capability, product, brand, and contact counts.

Both the admin supplier overview/capability endpoints and the public supplier
directory use the exact same eligibility predicate so published counts always
reconcile, while pending and inactive/rejected records are counted separately.
"""
from __future__ import annotations

import re

from sqlalchemy import exists, func, inspect, or_, select
from sqlalchemy.orm import Session, aliased

from app.models import (
    Brand,
    Capability,
    Category,
    Contact,
    ImportedSupplierTrade,
    Material,
    SupplierBrandPartner,
    SupplierProduct,
)


def split_discipline(root_name: str | None) -> tuple[str | None, str]:
    """``'Civil - Infrastructure Interfaces'`` -> ``('Civil', 'Infrastructure Interfaces')``."""
    name = ' '.join((root_name or '').split())
    found = re.match(r'^(civil|electrical|mechanical)\b\s*(?:[-–—:]\s*(.*))?$', name, re.I)
    if not found:
        return None, name
    return found.group(1).title(), (found.group(2) or '').strip() or name


def eligible_capability_filters(category_alias=Category, parent_alias=None):
    """Canonical SQLAlchemy filter tuple for public/published supplier capabilities."""
    clauses = [
        Capability.confirmed.is_(True),
        Capability.accepts_rfqs.is_(True),
        Capability.eligibility_status == 'enabled',
        category_alias.active.is_(True),
    ]
    if parent_alias is not None:
        clauses.append(or_(category_alias.parent_id.is_(None), parent_alias.active.is_(True)))
    return tuple(clauses)


def _catalog_tables_ready(db: Session) -> bool:
    key = 'procura.supplier_catalog_tables'
    if key not in db.info:
        inspector = inspect(db.connection())
        db.info[key] = (
            inspector.has_table('supplier_products')
            and inspector.has_table('supplier_brand_partners')
            and inspector.has_table('brands')
        )
    return bool(db.info[key])


def supplier_catalog_counts(db: Session, org_id: str) -> dict:
    """Compute authoritative, join-safe supplier statistics from PostgreSQL/SQLite."""
    parent = aliased(Category)
    cap_rows = db.execute(
        select(
            Capability.category_id,
            Capability.confirmed,
            Capability.accepts_rfqs,
            Capability.eligibility_status,
            Category.name_en.label('cat_name'),
            Category.parent_id.label('parent_id'),
            Category.active.label('cat_active'),
            parent.name_en.label('parent_name'),
            parent.active.label('parent_active'),
        )
        .join(Category, Category.id == Capability.category_id)
        .outerjoin(parent, parent.id == Category.parent_id)
        .where(Capability.org_id == org_id)
    ).all()

    approved_disciplines: set[str] = set()
    pending_disciplines: set[str] = set()
    approved_mains: set[str] = set()
    pending_mains: set[str] = set()
    inactive_mains: set[str] = set()
    approved_subs: set[str] = set()
    pending_subs: set[str] = set()
    inactive_subs: set[str] = set()
    approved_groups: set[str] = set()
    pending_cap_groups: set[str] = set()
    inactive_cap_groups: set[str] = set()

    for row in cap_rows:
        cat_active = bool(row.cat_active) and (row.parent_id is None or bool(row.parent_active))
        root_name = row.parent_name if row.parent_id else row.cat_name
        discipline, _ = split_discipline(root_name)
        disc_key = discipline or 'Unassigned'
        main_id = row.parent_id or row.category_id
        sub_id = row.category_id if row.parent_id else None

        if row.eligibility_status != 'enabled' or not cat_active:
            inactive_cap_groups.add(row.category_id)
            inactive_mains.add(main_id)
            if sub_id:
                inactive_subs.add(sub_id)
        elif row.confirmed and row.accepts_rfqs:
            approved_groups.add(row.category_id)
            approved_disciplines.add(disc_key)
            approved_mains.add(main_id)
            if sub_id:
                approved_subs.add(sub_id)
        else:
            pending_cap_groups.add(row.category_id)
            pending_disciplines.add(disc_key)
            pending_mains.add(main_id)
            if sub_id:
                pending_subs.add(sub_id)

    pending_trades = int(
        db.scalar(
            select(func.count(func.distinct(ImportedSupplierTrade.id))).where(
                ImportedSupplierTrade.org_id == org_id,
                ImportedSupplierTrade.mapping_status.notin_(('mapped', 'approved')),
            )
        )
        or 0
    )

    products = 0
    pending_products = 0
    inactive_products = 0
    brands = 0
    confirmed_brands = 0

    if _catalog_tables_ready(db):
        prod_parent = aliased(Category)
        eligible_cap_exists = exists(
            select(Capability.id).where(
                Capability.org_id == SupplierProduct.org_id,
                Capability.category_id == SupplierProduct.category_id,
                Capability.confirmed.is_(True),
                Capability.accepts_rfqs.is_(True),
                Capability.eligibility_status == 'enabled',
            )
        )
        pending_cap_exists = exists(
            select(Capability.id).where(
                Capability.org_id == SupplierProduct.org_id,
                Capability.category_id == SupplierProduct.category_id,
                Capability.eligibility_status == 'enabled',
                or_(Capability.confirmed.is_(False), Capability.accepts_rfqs.is_(False)),
            )
        )

        # Published products: distinct active SupplierProduct rows in active, eligible categories
        products = int(
            db.scalar(
                select(func.count(func.distinct(SupplierProduct.id)))
                .join(Material, Material.id == SupplierProduct.material_id)
                .join(Category, Category.id == SupplierProduct.category_id)
                .outerjoin(prod_parent, prod_parent.id == Category.parent_id)
                .where(
                    SupplierProduct.org_id == org_id,
                    SupplierProduct.status == 'active',
                    Material.active.is_(True),
                    Category.active.is_(True),
                    or_(Category.parent_id.is_(None), prod_parent.active.is_(True)),
                    eligible_cap_exists,
                )
            )
            or 0
        )

        # Also include any main/sub categories that have active eligible SupplierProducts
        active_prod_cats = db.execute(
            select(
                Category.id,
                Category.parent_id,
                Category.name_en,
                prod_parent.name_en.label('parent_name'),
            )
            .select_from(SupplierProduct)
            .join(Material, Material.id == SupplierProduct.material_id)
            .join(Category, Category.id == SupplierProduct.category_id)
            .outerjoin(prod_parent, prod_parent.id == Category.parent_id)
            .where(
                SupplierProduct.org_id == org_id,
                SupplierProduct.status == 'active',
                Material.active.is_(True),
                Category.active.is_(True),
                or_(Category.parent_id.is_(None), prod_parent.active.is_(True)),
                eligible_cap_exists,
            )
            .distinct()
        ).all()
        for cat_id, p_id, cat_name, p_name in active_prod_cats:
            main_id = p_id or cat_id
            approved_mains.add(main_id)
            if p_id:
                approved_subs.add(cat_id)
            disc, _ = split_discipline(p_name if p_id else cat_name)
            approved_disciplines.add(disc or 'Unassigned')

        # Pending products: active SupplierProduct in an active category with a pending capability (and no eligible cap)
        pending_products = int(
            db.scalar(
                select(func.count(func.distinct(SupplierProduct.id)))
                .join(Material, Material.id == SupplierProduct.material_id)
                .join(Category, Category.id == SupplierProduct.category_id)
                .outerjoin(prod_parent, prod_parent.id == Category.parent_id)
                .where(
                    SupplierProduct.org_id == org_id,
                    SupplierProduct.status == 'active',
                    Material.active.is_(True),
                    Category.active.is_(True),
                    or_(Category.parent_id.is_(None), prod_parent.active.is_(True)),
                    ~eligible_cap_exists,
                    pending_cap_exists,
                )
            )
            or 0
        )

        total_products = int(
            db.scalar(
                select(func.count(func.distinct(SupplierProduct.id))).where(SupplierProduct.org_id == org_id)
            )
            or 0
        )
        inactive_products = max(0, total_products - products - pending_products)

        brands = int(
            db.scalar(
                select(func.count(func.distinct(SupplierBrandPartner.brand_id)))
                .join(Brand, Brand.id == SupplierBrandPartner.brand_id)
                .where(SupplierBrandPartner.org_id == org_id, Brand.active.is_(True))
            )
            or 0
        )
        confirmed_brands = int(
            db.scalar(
                select(func.count(func.distinct(SupplierBrandPartner.brand_id)))
                .join(Brand, Brand.id == SupplierBrandPartner.brand_id)
                .where(
                    SupplierBrandPartner.org_id == org_id,
                    Brand.active.is_(True),
                    SupplierBrandPartner.authorization_status == 'confirmed',
                )
            )
            or 0
        )

    contacts = int(
        db.scalar(
            select(func.count(func.distinct(Contact.id))).where(
                Contact.org_id == org_id,
                Contact.deleted_at.is_(None),
                Contact.merged_into_contact_id.is_(None),
            )
        )
        or 0
    )

    pending_only_mains = pending_mains - approved_mains
    pending_only_subs = pending_subs - approved_subs
    inactive_only_mains = inactive_mains - approved_mains - pending_only_mains
    inactive_only_subs = inactive_subs - approved_subs - pending_only_subs
    inactive_only_groups = inactive_cap_groups - approved_groups - pending_cap_groups
    all_groups = approved_groups | pending_cap_groups | inactive_cap_groups

    return {
        'disciplines': len(approved_disciplines),
        'main_categories': len(approved_mains),
        'subcategories': len(approved_subs),
        'products': products,
        'brands': brands,
        'confirmed_brands': confirmed_brands,
        'contacts': contacts,
        'capability_groups': len(all_groups) + pending_trades,
        'approved_products': products,
        'pending_products': pending_products,
        'inactive_products': inactive_products,
        'approved_groups': len(approved_groups),
        'pending_groups': len(pending_cap_groups) + pending_trades,
        'inactive_groups': len(inactive_only_groups),
        'pending_disciplines': len(pending_disciplines - approved_disciplines),
        'pending_main_categories': len(pending_only_mains),
        'pending_subcategories': len(pending_only_subs),
        'inactive_main_categories': len(inactive_only_mains),
        'inactive_subcategories': len(inactive_only_subs),
        'pending_trades': pending_trades,
    }
