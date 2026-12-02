"""Supplier catalog domain logic shared by the admin API and the import worker.

Canonical relationships:

* ``supplier_capabilities`` — category capability (one row per category and delivery city).
* ``supplier_products`` — actual offerings of Material Master products, brand/model specific.
  Every active product's material is also kept in the matching capability's ``material_ids``
  so the existing RFQ matching engine and product-specific contact routing keep working.
* ``brands`` / ``brand_aliases`` — one brand registry; duplicates detected by normalized name
  and approved aliases.
* ``supplier_brand_partners`` (+ categories) — supplier-level brand relationships.

Nothing here enqueues RFQ matching: supplier edits are used by the next match run only.
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable

from fastapi import HTTPException
from sqlalchemy import delete, func, inspect, or_, select, true
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import catalog_cache
from app.models import (
    Brand,
    BrandAlias,
    Capability,
    Category,
    Contact,
    ContactCapability,
    Material,
    Organization,
    SupplierBrandCategory,
    SupplierBrandPartner,
    SupplierProduct,
    User,
)
from app.modules.materials.service import create_material_record, normalize_text, normalize_unit
from app.modules.organizations.supplier_admin import (
    _clean_cities,
    _delete_capability,
    split_discipline,
    split_list,
)
from app.modules.rfqs.material_matching import (
    canonical_product_text,
    family_similarity,
    product_tokens,
    technical_conflict,
)

DISCIPLINES = ('Civil', 'Electrical', 'Mechanical')
GENERAL_DISCIPLINE = 'General'
RELATIONSHIP_TYPES = ('brand_partner', 'distributor', 'authorized_distributor', 'authorized_agent',
                      'manufacturer', 'dealer', 'reseller')
# Relationship types that state an official authorization and therefore need explicit confirmation.
AUTHORIZED_TYPES = frozenset({'authorized_distributor', 'authorized_agent'})
POSSIBLE_DUPLICATE_SIMILARITY = 0.75
MAX_KEYWORDS_LENGTH = 4000
CHUNK = 900

ROW_EXISTING = 'existing'
ROW_NEW = 'new'
ROW_ASSIGNED = 'already_assigned'
ROW_DUPLICATE = 'possible_duplicate'
ROW_INVALID = 'invalid'
REVIEW_STATUSES = frozenset({ROW_DUPLICATE, ROW_INVALID})


# ---------------------------------------------------------------- normalization

def normalize_brand(value: str | None) -> str:
    """Case, width, punctuation and whitespace insensitive brand identity (keeps & and +)."""
    text = unicodedata.normalize('NFKC', value or '').casefold()
    text = re.sub(r"[^\w&+]+", ' ', text)
    return ' '.join(text.split())[:150]


def normalize_model(value: str | None) -> str:
    """Model identity ignoring case, spaces and separators: 'XL-200' == 'xl 200' == 'XL200'."""
    text = unicodedata.normalize('NFKC', value or '').casefold()
    return re.sub(r'[\s\-_/.\\]+', '', text)[:150]


_SPEC_TOKEN = re.compile(
    r'(?<![\w.])\d+(?:[.,/x×-]\d+)*\s*(?:mm2|sqmm|mm|cm|m2|m3|kw|kva|kv|hp|bar|psi|inch|core|kg|ton|dn|pn|m|v|a|w|"|in|l|t)?(?![a-z])',
    re.I)


def technical_signature(text: str | None) -> frozenset[str]:
    """Sizes, ratings and other number-bearing qualifiers ('4mm2', '32a', '3core', 'dn50')."""
    norm = normalize_text(text).replace('²', '2').replace('³', '3')
    norm = re.sub(r'\b(dn|pn)\s*(\d)', r'\1\2', norm)
    found = {re.sub(r'\s+', '', m.group(0)).replace(',', '.') for m in _SPEC_TOKEN.finditer(norm)}
    found |= set(re.findall(r'\b(?:dn|pn)\d+\b', norm))
    return frozenset(found)


def technically_different(a: str | None, b: str | None) -> bool:
    """True when both descriptions name sizes/ratings that differ, or the shared helper finds a conflict."""
    sig_a, sig_b = technical_signature(a), technical_signature(b)
    if sig_a and sig_b and sig_a != sig_b:
        return True
    return bool(technical_conflict(a, b) or technical_conflict(b, a))


def clean_label(value: str | None, limit: int) -> str:
    return ' '.join(unicodedata.normalize('NFKC', value or '').split())[:limit]


def _chunks(values: list, size: int = CHUNK):
    for start in range(0, len(values), size):
        yield values[start:start + size]


_READY: set[str] = set()


def catalog_tables_ready(db: Session) -> bool:
    """True once migration zr61b8c9d0e1 exists. Positive answers are cached per database URL."""
    bind = db.get_bind()
    url = str(getattr(bind, 'engine', bind).url)
    if url in _READY and ':memory:' not in url:
        return True
    key = 'procura.supplier_catalog_tables'
    if key not in db.info:
        inspector = inspect(db.connection())
        db.info[key] = inspector.has_table('supplier_products') and inspector.has_table('brands') and any(
            col['name'] == 'auto_keywords' for col in inspector.get_columns('supplier_capabilities'))
        if db.info[key]:
            _READY.add(url)
    return db.info[key]


def require_catalog_tables(db: Session):
    if not catalog_tables_ready(db):
        raise HTTPException(503, 'Supplier products migration zr61b8c9d0e1 is pending. Run: python -m alembic upgrade head')


# ---------------------------------------------------------------- taxonomy

@dataclass
class Taxonomy:
    categories: dict[str, Category]
    children: dict[str, list[str]]
    discipline_of_main: dict[str, list[str]]
    material_counts: Counter

    def main_of(self, category_id: str) -> str | None:
        category = self.categories.get(category_id)
        if not category:
            return None
        return category.parent_id or category.id

    def path(self, category_id: str | None) -> tuple[str | None, Category | None, Category | None]:
        """(discipline, main, subcategory) for any active category id."""
        category = self.categories.get(category_id or '')
        if not category:
            return None, None, None
        main = self.categories.get(category.parent_id) if category.parent_id else category
        sub = category if category.parent_id else None
        disciplines = self.discipline_of_main.get(main.id if main else '', [])
        return (disciplines[0] if disciplines else None), main, sub


def load_taxonomy(db: Session) -> Taxonomy:
    categories = {c.id: c for c in db.scalars(select(Category).where(Category.active.is_(True)))}
    children: dict[str, list[str]] = defaultdict(list)
    for category in sorted(categories.values(), key=lambda c: (c.sort_order or 0, c.name_en.casefold())):
        if category.parent_id and category.parent_id in categories:
            children[category.parent_id].append(category.id)
    leaf = func.coalesce(Material.subcategory_id, Material.category_id)
    rows = db.execute(select(leaf.label('leaf'), Material.main_category_id, Material.discipline, func.count())
                      .where(Material.active.is_(True)).group_by(leaf, Material.main_category_id, Material.discipline)).all()
    counts: Counter = Counter()
    main_disciplines: dict[str, Counter] = defaultdict(Counter)
    for leaf_id, main_id, discipline, count in rows:
        counts[leaf_id] += int(count or 0)
        category = categories.get(leaf_id)
        main = main_id or (category.parent_id if category and category.parent_id else leaf_id)
        if main and main != leaf_id:
            counts[main] += 0
        name = (discipline or '').strip().title()
        if main and name in DISCIPLINES:
            main_disciplines[main][name] += int(count or 0)
    discipline_of_main: dict[str, list[str]] = {}
    for category in categories.values():
        if category.parent_id:
            continue
        prefix, _ = split_discipline(category.name_en)
        found = [name for name, _ in main_disciplines[category.id].most_common()]
        if prefix and prefix not in found:
            found.insert(0, prefix)
        discipline_of_main[category.id] = found or [GENERAL_DISCIPLINE]
    return Taxonomy(categories, children, discipline_of_main, counts)


def category_tree(db: Session) -> dict:
    """Discipline → Main Category → Subcategory from Material Master (cached with the catalog)."""
    epoch = catalog_cache.version()
    cached = catalog_cache.get('supplier-capability-tree', {'v': 1}, epoch)
    if cached is not None:
        return cached
    tax = load_taxonomy(db)
    disciplines: dict[str, list[dict]] = defaultdict(list)
    for main in sorted((c for c in tax.categories.values() if not c.parent_id),
                       key=lambda c: ((c.sort_order or 0), split_discipline(c.name_en)[1].casefold())):
        subs = [{'id': sid, 'name_en': tax.categories[sid].name_en, 'name_ar': tax.categories[sid].name_ar or '',
                 'material_count': tax.material_counts.get(sid, 0)} for sid in tax.children.get(main.id, [])]
        node = {'id': main.id, 'name_en': split_discipline(main.name_en)[1] or main.name_en, 'full_name': main.name_en,
                'name_ar': main.name_ar or '', 'subcategories': subs,
                'material_count': tax.material_counts.get(main.id, 0) + sum(s['material_count'] for s in subs)}
        for discipline in tax.discipline_of_main.get(main.id, [GENERAL_DISCIPLINE]):
            disciplines[discipline].append(node)
    order = [*DISCIPLINES, GENERAL_DISCIPLINE]
    value = {'disciplines': [{'name': name, 'main_categories': disciplines[name],
                              'main_category_count': len(disciplines[name]),
                              'subcategory_count': sum(len(m['subcategories']) for m in disciplines[name])}
                             for name in order if disciplines.get(name)]}
    catalog_cache.set('supplier-capability-tree', {'v': 1}, value, ttl=900, epoch=epoch)
    return value


# ---------------------------------------------------------------- capabilities

def supplier_or_404(db: Session, org_id: str, lock: bool = False) -> Organization:
    query = select(Organization).where(Organization.id == org_id)
    if lock:
        query = query.with_for_update()
    org = db.scalar(query)
    if not org or not org.is_supplier:
        raise HTTPException(404, 'Supplier not found')
    return org


def default_cities(db: Session, org: Organization) -> list[str]:
    cities = _clean_cities(list(db.scalars(select(Capability.city).where(Capability.org_id == org.id).distinct())))
    return cities or _clean_cities([org.city or '']) or ['']


def capability_selection(db: Session, org: Organization) -> dict:
    rows = db.execute(select(Capability.category_id, Capability.confirmed, Capability.eligibility_status,
                             Capability.accepts_rfqs).where(Capability.org_id == org.id)).all()
    status: dict[str, str] = {}
    for category_id, confirmed, eligibility, accepts in rows:
        value = eligibility if eligibility in {'rejected', 'revoked', 'suspended'} else (
            'approved' if confirmed and accepts else 'pending')
        if status.get(category_id) != 'approved':
            status[category_id] = value
    product_counts = dict(db.execute(select(SupplierProduct.category_id, func.count()).where(
        SupplierProduct.org_id == org.id).group_by(SupplierProduct.category_id)).all()) if catalog_tables_ready(db) else {}
    return {'category_ids': sorted(status), 'statuses': status,
            'product_counts': {k: int(v) for k, v in product_counts.items()}}


def ensure_capabilities(db: Session, org: Organization, category_ids: Iterable[str]) -> list[str]:
    """Create missing capability rows (one per default delivery city); returns newly added categories."""
    wanted = list(dict.fromkeys(category_ids))
    if not wanted:
        return []
    existing = set(db.scalars(select(Capability.category_id).where(
        Capability.org_id == org.id, Capability.category_id.in_(wanted)).distinct()))
    missing = [cid for cid in wanted if cid not in existing]
    if not missing:
        return []
    cities = default_cities(db, org)
    for category_id in missing:
        for city in cities:
            db.add(Capability(org_id=org.id, category_id=category_id, city=city, material_ids=[], brands=[],
                              qualifications=[], trade_keywords='', auto_keywords='', confirmed=True,
                              accepts_rfqs=True, eligibility_status='enabled', mapping_source='admin'))
    db.flush()
    return missing


def save_capability_selection(db: Session, org: Organization, category_ids: list[str], remove_unselected: bool) -> dict:
    """Add every selected category in one operation; optionally drop deselected empty ones."""
    ids = list(dict.fromkeys(category_ids))
    valid = set()
    for chunk in _chunks(ids):
        valid.update(db.scalars(select(Category.id).where(Category.id.in_(chunk), Category.active.is_(True))))
    invalid = [cid for cid in ids if cid not in valid]
    if invalid:
        raise HTTPException(422, f'{len(invalid)} selected categories are inactive or no longer exist. Refresh the category list.')
    added = ensure_capabilities(db, org, ids)
    removed: list[str] = []
    kept: list[str] = []
    if remove_unselected:
        current = set(db.scalars(select(Capability.category_id).where(Capability.org_id == org.id).distinct()))
        stale = sorted(current - set(ids))
        with_products = set()
        if stale and catalog_tables_ready(db):
            with_products = set(db.scalars(select(SupplierProduct.category_id).where(
                SupplierProduct.org_id == org.id, SupplierProduct.category_id.in_(stale)).distinct()))
        for cap in db.scalars(select(Capability).where(Capability.org_id == org.id, Capability.category_id.in_(stale))) if stale else []:
            if cap.category_id in with_products or cap.material_ids:
                if cap.category_id not in kept:
                    kept.append(cap.category_id)
                continue
            _delete_capability(db, cap)
            if cap.category_id not in removed:
                removed.append(cap.category_id)
    if added:
        refresh_auto_keywords(db, org.id, added)
    return {'added': len(added), 'removed': len(removed), 'kept_with_products': kept,
            'total': len(set(db.scalars(select(Capability.category_id).where(Capability.org_id == org.id).distinct())))}


def sync_capability_links(db: Session, org: Organization, links: dict[str, set[str]]):
    """Add material ids to the capability rows of their category (creating the capability if needed)."""
    if not links:
        return
    ensure_capabilities(db, org, links.keys())
    caps = db.scalars(select(Capability).where(Capability.org_id == org.id, Capability.category_id.in_(list(links)))
                      .with_for_update()).all()
    for cap in caps:
        wanted = links.get(cap.category_id) or set()
        current = set(cap.material_ids or [])
        if not wanted <= current:
            cap.material_ids = sorted(current | wanted)


def unlink_orphan_materials(db: Session, org_id: str, material_ids: Iterable[str]) -> int:
    """Remove materials from capability links when no supplier product of them remains.

    Product-specific contact assignments drop only the removed products; an assignment that
    becomes empty falls back to the whole category, matching ``update_capability_group``.
    """
    ids = set(material_ids)
    if not ids:
        return 0
    remaining = set(db.scalars(select(SupplierProduct.material_id).where(
        SupplierProduct.org_id == org_id, SupplierProduct.material_id.in_(ids)).distinct()))
    orphan = ids - remaining
    if not orphan:
        return 0
    caps = db.scalars(select(Capability).where(Capability.org_id == org_id).with_for_update()).all()
    touched = []
    for cap in caps:
        current = cap.material_ids or []
        if orphan & set(current):
            cap.material_ids = [m for m in current if m not in orphan]
            touched.append(cap.id)
    if touched:
        for link in db.scalars(select(ContactCapability).where(ContactCapability.capability_id.in_(touched))):
            if link.material_ids is not None and orphan & set(link.material_ids):
                link.material_ids = [m for m in link.material_ids if m not in orphan] or None
    return len(orphan)


# ---------------------------------------------------------------- brands

def brand_names(db: Session, brand_ids: Iterable[str]) -> dict[str, dict]:
    ids = sorted(set(filter(None, brand_ids)))
    out: dict[str, dict] = {}
    for chunk in _chunks(ids):
        for brand in db.scalars(select(Brand).where(Brand.id.in_(chunk))):
            out[brand.id] = {'id': brand.id, 'name': brand.name, 'aliases': []}
        for alias in db.scalars(select(BrandAlias).where(BrandAlias.brand_id.in_(chunk))):
            if alias.brand_id in out:
                out[alias.brand_id]['aliases'].append(alias.alias)
    return out


def find_brands(db: Session, names: Iterable[str]) -> dict[str, Brand]:
    """normalized name -> Brand, matching names and approved aliases."""
    keys = sorted({normalize_brand(n) for n in names} - {''})
    found: dict[str, Brand] = {}
    for chunk in _chunks(keys):
        for brand in db.scalars(select(Brand).where(Brand.normalized_name.in_(chunk))):
            found[brand.normalized_name] = brand
        rows = db.execute(select(BrandAlias.normalized_alias, Brand).join(Brand, Brand.id == BrandAlias.brand_id)
                          .where(BrandAlias.normalized_alias.in_(chunk))).all()
        for alias, brand in rows:
            found.setdefault(alias, brand)
    return found


def similar_brands(db: Session, name: str, limit: int = 5) -> list[Brand]:
    key = normalize_brand(name)
    if len(key) < 2:
        return []
    compact = key.replace(' ', '')
    candidates = db.scalars(select(Brand).where(Brand.active.is_(True), or_(
        Brand.normalized_name.like(f'{key[:3]}%'), Brand.normalized_name.like(f'%{compact[:4]}%'))).limit(200)).all()
    from difflib import SequenceMatcher

    scored = sorted(((SequenceMatcher(None, compact, b.normalized_name.replace(' ', '')).ratio(), b) for b in candidates),
                    key=lambda item: -item[0])
    return [brand for score, brand in scored if score >= 0.8][:limit]


def get_or_create_brand(db: Session, name: str, actor: User | None, aliases: Iterable[str] = (),
                        cache: dict[str, Brand] | None = None) -> tuple[Brand, bool]:
    label = clean_label(name, 150)
    key = normalize_brand(label)
    if len(key) < 1:
        raise HTTPException(422, 'Enter a brand name')
    if cache is not None and key in cache:
        return cache[key], False
    existing = find_brands(db, [label]).get(key)
    if existing:
        if cache is not None:
            cache[key] = existing
        return existing, False
    brand = Brand(name=label, normalized_name=key, active=True, created_by=actor.id if actor else None)
    try:
        with db.begin_nested():
            db.add(brand)
            db.flush()
    except IntegrityError:
        brand = db.scalar(select(Brand).where(Brand.normalized_name == key))
        if brand is None:
            raise
        if cache is not None:
            cache[key] = brand
        return brand, False
    for alias in aliases:
        add_brand_alias(db, brand, alias)
    if cache is not None:
        cache[key] = brand
    return brand, True


def add_brand_alias(db: Session, brand: Brand, alias: str) -> bool:
    label = clean_label(alias, 150)
    key = normalize_brand(label)
    if not key or key == brand.normalized_name:
        return False
    owner = find_brands(db, [label]).get(key)
    if owner and owner.id != brand.id:
        raise HTTPException(409, f'"{label}" already identifies the brand {owner.name}')
    if owner:
        return False
    db.add(BrandAlias(brand_id=brand.id, alias=label, normalized_alias=key))
    db.flush()
    return True


# ---------------------------------------------------------------- keyword derivation

def refresh_auto_keywords(db: Session, org_id: str, category_ids: Iterable[str] | None = None):
    """Rebuild derived product keywords for the given capability categories (idempotent).

    Only the supplier's own product evidence is stored (descriptions, approved alias forms,
    product keywords and models). Category names already match through the taxonomy and brands
    through product brand mappings, so neither is duplicated into free text.
    """
    if not catalog_tables_ready(db):
        return
    query = select(Capability).where(Capability.org_id == org_id)
    ids = list(dict.fromkeys(category_ids)) if category_ids is not None else None
    if ids is not None:
        if not ids:
            return
        query = query.where(Capability.category_id.in_(ids))
    caps = db.scalars(query).all()
    if not caps:
        return
    by_category: dict[str, list[Capability]] = defaultdict(list)
    for cap in caps:
        by_category[cap.category_id].append(cap)
    material_ids = {m for cap in caps for m in (cap.material_ids or []) if isinstance(m, str)}
    products = db.execute(select(SupplierProduct.category_id, SupplierProduct.material_id, SupplierProduct.model,
                                 SupplierProduct.keywords).where(
        SupplierProduct.org_id == org_id, SupplierProduct.status == 'active',
        SupplierProduct.category_id.in_(list(by_category)))).all()
    material_ids |= {row.material_id for row in products}
    names: dict[str, str] = {}
    for chunk in _chunks(sorted(material_ids)):
        names.update(dict(db.execute(select(Material.id, Material.name_en).where(Material.id.in_(chunk))).all()))
    terms: dict[str, dict[str, str]] = defaultdict(dict)

    def add(category_id: str, value: str | None):
        label = clean_label(value, 250)
        if len(label) >= 3:
            terms[category_id].setdefault(label.casefold(), label)
            canonical = canonical_product_text(label)
            if canonical and canonical != normalize_text(label) and len(canonical) >= 3:
                terms[category_id].setdefault(canonical, canonical)

    for category_id, rows in by_category.items():
        for cap in rows:
            for mid in cap.material_ids or []:
                add(category_id, names.get(mid))
    for row in products:
        description = names.get(row.material_id)
        add(row.category_id, description)
        if row.model:
            add(row.category_id, f'{description} {row.model}' if description else row.model)
        for keyword in split_list(row.keywords, r'[;\n|,]'):
            add(row.category_id, keyword)
    for category_id, rows in by_category.items():
        value = ' | '.join(terms[category_id].values())
        if len(value) > MAX_KEYWORDS_LENGTH:
            value = value[:MAX_KEYWORDS_LENGTH].rsplit(' | ', 1)[0]
        for cap in rows:
            if (cap.auto_keywords or '') != value:
                cap.auto_keywords = value


def derived_keywords(db: Session, org: Organization) -> list[dict]:
    """Read-only preview: what matching derives per capability category."""
    tax = load_taxonomy(db)
    caps = db.scalars(select(Capability).where(Capability.org_id == org.id)).all()
    groups: dict[str, dict] = {}
    for cap in caps:
        group = groups.setdefault(cap.category_id, {'auto': [], 'manual': []})
        for term in split_list(cap.auto_keywords or '', r'\|'):
            if term.casefold() not in {t.casefold() for t in group['auto']}:
                group['auto'].append(term)
        for term in split_list(cap.trade_keywords or '', r'[|;\n]'):
            if term.casefold() not in {t.casefold() for t in group['manual']}:
                group['manual'].append(term)
    brands_by_category: dict[str, list[str]] = defaultdict(list)
    models_by_category: dict[str, list[str]] = defaultdict(list)
    if catalog_tables_ready(db) and groups:
        rows = db.execute(select(SupplierProduct.category_id, Brand.name, SupplierProduct.model)
                          .outerjoin(Brand, Brand.id == SupplierProduct.brand_id)
                          .where(SupplierProduct.org_id == org.id, SupplierProduct.status == 'active')).all()
        for category_id, brand, model in rows:
            if brand and brand not in brands_by_category[category_id]:
                brands_by_category[category_id].append(brand)
            if model and model not in models_by_category[category_id]:
                models_by_category[category_id].append(model)
    out = []
    for category_id, group in groups.items():
        discipline, main, sub = tax.path(category_id)
        category_terms = [t for t in [discipline, split_discipline(main.name_en)[1] if main else None,
                                      sub.name_en if sub else None] if t]
        out.append({'category_id': category_id, 'discipline': discipline,
                     'main_category': split_discipline(main.name_en)[1] if main else None,
                     'subcategory': sub.name_en if sub else None,
                     'category_terms': category_terms, 'product_terms': group['auto'],
                     'brands': brands_by_category.get(category_id, []), 'models': models_by_category.get(category_id, []),
                     'manual_keywords': group['manual']})
    out.sort(key=lambda g: (g['discipline'] or '~', g['main_category'] or '~', g['subcategory'] or ''))
    return out


# ---------------------------------------------------------------- product resolution

@dataclass
class ProductInput:
    description: str
    discipline: str = ''
    main_category: str = ''
    subcategory: str = ''
    main_category_id: str | None = None
    subcategory_id: str | None = None
    material_id: str | None = None
    brand: str = ''
    model: str = ''
    unit: str = ''
    specification: str = ''
    keywords: str = ''

    @classmethod
    def from_dict(cls, data: dict) -> 'ProductInput':
        def text(key, limit):
            return clean_label(str(data.get(key) or ''), limit)
        return cls(description=text('description', 250), discipline=text('discipline', 60),
                   main_category=text('main_category', 180), subcategory=text('subcategory', 180),
                   main_category_id=data.get('main_category_id') or None, subcategory_id=data.get('subcategory_id') or None,
                   material_id=data.get('material_id') or None, brand=text('brand', 150), model=text('model', 150),
                   unit=text('unit', 30), specification=str(data.get('specification') or '').strip()[:4000],
                   keywords=str(data.get('keywords') or '').strip()[:1000])


@dataclass
class Resolution:
    status: str
    message: str = ''
    category_id: str | None = None
    main_category_id: str | None = None
    subcategory_id: str | None = None
    discipline: str | None = None
    material_id: str | None = None
    material_name: str | None = None
    candidates: list[dict] = field(default_factory=list)
    brand_id: str | None = None
    brand_name: str | None = None
    new_brand: bool = False
    brand_suggestions: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items()}


class ProductResolver:
    """Classifies product rows against Material Master and the supplier's current products.

    Loads taxonomy, candidate materials, brands and the supplier's offerings in bulk so a
    batch of rows costs a fixed number of queries (no N+1).
    """

    def __init__(self, db: Session, org: Organization, taxonomy: Taxonomy | None = None):
        self.db = db
        self.org = org
        self.tax = taxonomy or load_taxonomy(db)
        self._mains_by_name: dict[str, list[Category]] = defaultdict(list)
        self._subs_by_name: dict[str, list[Category]] = defaultdict(list)
        for category in self.tax.categories.values():
            if category.parent_id:
                self._subs_by_name[normalize_text(category.name_en)].append(category)
                if category.name_ar:
                    self._subs_by_name[normalize_text(category.name_ar)].append(category)
            else:
                for name in {normalize_text(category.name_en), normalize_text(split_discipline(category.name_en)[1]),
                             normalize_text(category.name_ar or '')} - {''}:
                    self._mains_by_name[name].append(category)
        self._materials: dict[str, list] = {}
        self._brands: dict[str, Brand] = {}
        self._offerings: set[tuple[str, str, str]] = set()
        self._linked: set[str] = set()
        self.created_materials: dict[tuple[str, str, str], str] = {}

    # -- bulk preloading
    def preload(self, rows: list[ProductInput]):
        resolved = [self._category(row) for row in rows]
        leafs = {r[0] for r in resolved if r[0]}
        self._load_materials(leafs)
        explicit = {row.material_id for row in rows if row.material_id}
        if explicit:
            for chunk in _chunks(sorted(explicit)):
                for m in self.db.execute(select(Material.id, Material.name_en, Material.unit, Material.category_id,
                                                Material.subcategory_id, Material.main_category_id, Material.active)
                                         .where(Material.id.in_(chunk))):
                    self._materials.setdefault(f'id:{m.id}', [m])
        self._brands.update(find_brands(self.db, [row.brand for row in rows if row.brand]))
        if catalog_tables_ready(self.db):
            self._offerings = {(mid, bkey, mkey) for mid, bkey, mkey in self.db.execute(
                select(SupplierProduct.material_id, SupplierProduct.brand_key, SupplierProduct.model_key)
                .where(SupplierProduct.org_id == self.org.id))}
        self._linked = {m for ids in self.db.scalars(select(Capability.material_ids).where(Capability.org_id == self.org.id))
                        for m in (ids or []) if isinstance(m, str)}

    def _load_materials(self, leafs: set[str]):
        missing = [leaf for leaf in leafs if leaf not in self._materials]
        for leaf in missing:
            self._materials[leaf] = []
        for chunk in _chunks(sorted(missing)):
            rows = self.db.execute(select(Material.id, Material.name_en, Material.normalized_description, Material.unit,
                                          Material.category_id, Material.subcategory_id, Material.main_category_id,
                                          Material.active).where(
                Material.active.is_(True), func.coalesce(Material.subcategory_id, Material.category_id).in_(chunk))).all()
            for row in rows:
                self._materials[row.subcategory_id or row.category_id].append(row)

    # -- category
    def _category(self, row: ProductInput) -> tuple[str | None, str]:
        """(leaf category id, problem) — the leaf is the subcategory, or a main without subcategories."""
        cats = self.tax.categories
        if row.subcategory_id:
            sub = cats.get(row.subcategory_id)
            if not sub:
                return None, 'Selected subcategory is inactive or missing'
            if row.main_category_id and sub.parent_id and sub.parent_id != row.main_category_id:
                return None, 'Subcategory does not belong to the selected main category'
            if not sub.parent_id and self.tax.children.get(sub.id):
                return None, 'Choose a subcategory under this main category'
            return sub.id, ''
        main = cats.get(row.main_category_id) if row.main_category_id else None
        if row.main_category_id and (not main or main.parent_id):
            return None, 'Selected main category is inactive or missing'
        if main is None and row.main_category:
            options = self._mains_by_name.get(normalize_text(row.main_category), [])
            if row.discipline and len(options) > 1:
                wanted = row.discipline.strip().title()
                options = [c for c in options if wanted in self.tax.discipline_of_main.get(c.id, [])] or options
            if len(options) > 1:
                return None, f'Main category "{row.main_category}" is ambiguous'
            if not options:
                return None, f'Main category "{row.main_category}" was not found in Material Master'
            main = options[0]
        if row.subcategory:
            options = self._subs_by_name.get(normalize_text(row.subcategory), [])
            if main is not None:
                options = [c for c in options if c.parent_id == main.id]
            options = list({c.id: c for c in options}.values())
            if len(options) > 1:
                return None, f'Subcategory "{row.subcategory}" exists under several main categories; add the main category'
            if not options:
                where = f' under "{split_discipline(main.name_en)[1]}"' if main else ''
                return None, f'Subcategory "{row.subcategory}" was not found{where}'
            return options[0].id, ''
        if main is not None:
            if self.tax.children.get(main.id):
                return None, f'Choose a subcategory under "{split_discipline(main.name_en)[1]}"'
            return main.id, ''
        return None, 'Main category and subcategory are required'

    def _brand(self, row: ProductInput, result: Resolution):
        if not row.brand:
            return
        key = normalize_brand(row.brand)
        brand = self._brands.get(key)
        if brand:
            result.brand_id, result.brand_name = brand.id, brand.name
        else:
            result.new_brand, result.brand_name = True, row.brand
            result.brand_suggestions = [b.name for b in similar_brands(self.db, row.brand, 3)]

    def _assigned(self, material_id: str, brand_id: str | None, model: str, new_brand: bool) -> bool:
        if new_brand:
            return False
        if (material_id, brand_id or '', normalize_model(model)) in self._offerings:
            return True
        return False

    def resolve(self, row: ProductInput) -> Resolution:
        if row.material_id:
            found = self._materials.get(f'id:{row.material_id}') or []
            material = found[0] if found else None
            if not material or not material.active:
                return Resolution(ROW_INVALID, 'Selected Material Master product is inactive or missing')
            leaf = material.subcategory_id or material.category_id
            result = self._base(leaf)
            result.status, result.material_id, result.material_name = ROW_EXISTING, material.id, material.name_en
            self._brand(row, result)
            if self._assigned(material.id, result.brand_id, row.model, result.new_brand):
                result.status, result.message = ROW_ASSIGNED, 'Already assigned to this supplier'
            return result
        if len(normalize_text(row.description)) < 3:
            return Resolution(ROW_INVALID, 'Product description is required (at least 3 characters)')
        leaf, problem = self._category(row)
        if not leaf:
            result = Resolution(ROW_INVALID, problem)
            self._brand(row, result)
            return result
        result = self._base(leaf)
        self._brand(row, result)
        canonical = canonical_product_text(row.description)
        unit = normalize_unit(row.unit) if row.unit else ''
        exact, similar = [], []
        tokens = product_tokens(row.description)
        for material in self._materials.get(leaf, []):
            if canonical_product_text(material.name_en) == canonical:
                exact.append(material)
            elif tokens:
                score = family_similarity(tokens, product_tokens(material.name_en))
                # Similar wording alone never merges: different sizes/ratings are different products.
                if score >= POSSIBLE_DUPLICATE_SIMILARITY and not technically_different(row.description, material.name_en):
                    similar.append((score, material))
        if exact:
            same_unit = [m for m in exact if not unit or normalize_unit(m.unit or '') == unit]
            if len(same_unit) == 1 or (same_unit and len({m.id for m in same_unit}) == 1):
                material = same_unit[0]
                result.status, result.material_id, result.material_name = ROW_EXISTING, material.id, material.name_en
                if self._assigned(material.id, result.brand_id, row.model, result.new_brand):
                    result.status, result.message = ROW_ASSIGNED, 'Already assigned to this supplier'
                elif material.id in self._linked and not row.brand and not row.model:
                    result.message = 'Already linked through the supplier capability; recorded as a supplier product'
                return result
            result.status = ROW_DUPLICATE
            result.message = ('Several Material Master products have this description' if len(same_unit) > 1
                              else f'Existing product uses unit {exact[0].unit}; confirm whether it is the same product')
            result.candidates = [{'id': m.id, 'name': m.name_en, 'unit': m.unit} for m in (same_unit or exact)[:5]]
            return result
        created = self.created_materials.get((leaf, canonical, unit or 'NO.'))
        if created:
            result.status, result.material_id, result.material_name = ROW_EXISTING, created, row.description
            if self._assigned(created, result.brand_id, row.model, result.new_brand):
                result.status, result.message = ROW_ASSIGNED, 'Already assigned to this supplier'
            return result
        if similar:
            similar.sort(key=lambda item: -item[0])
            result.status = ROW_DUPLICATE
            result.message = 'A similar Material Master product exists; confirm whether it is the same product'
            result.candidates = [{'id': m.id, 'name': m.name_en, 'unit': m.unit, 'similarity': round(s, 2)}
                                 for s, m in similar[:5]]
            return result
        result.status, result.message = ROW_NEW, 'New Material Master product will be created'
        return result

    def _base(self, leaf: str) -> Resolution:
        discipline, main, sub = self.tax.path(leaf)
        return Resolution(ROW_INVALID, category_id=leaf, main_category_id=main.id if main else None,
                          subcategory_id=sub.id if sub else None, discipline=discipline)

    def register_offering(self, material_id: str, brand_id: str | None, model: str):
        self._offerings.add((material_id, brand_id or '', normalize_model(model)))


@dataclass
class ApplyOutcome:
    status: str  # linked | created | already_assigned | skipped | failed
    message: str = ''
    product_id: str | None = None
    material_id: str | None = None
    brand_created: bool = False


def apply_product(db: Session, resolver: ProductResolver, row: ProductInput, resolution: Resolution,
                  decision: str | None, actor: User | None, source: str, import_batch_id: str | None = None,
                  brand_cache: dict[str, Brand] | None = None, links: dict[str, set[str]] | None = None) -> ApplyOutcome:
    """Apply one classified row. Never overwrites an existing offering, material, price or contact.

    ``decision``: None/auto, ``use_existing:<material_id>``, ``create_new`` or ``skip``.
    The caller commits and calls ``sync_capability_links`` with the collected ``links``.
    """
    status = resolution.status
    if decision == 'skip':
        return ApplyOutcome('skipped', 'Skipped by administrator')
    if status == ROW_ASSIGNED:
        return ApplyOutcome('already_assigned', resolution.message or 'Already assigned', material_id=resolution.material_id)
    if status == ROW_INVALID:
        return ApplyOutcome('skipped', resolution.message or 'Needs review')
    material_id = resolution.material_id
    created = False
    if status == ROW_DUPLICATE:
        if decision and decision.startswith('use_existing:'):
            material_id = decision.split(':', 1)[1]
            allowed = {c['id'] for c in resolution.candidates}
            if material_id not in allowed:
                return ApplyOutcome('failed', 'Chosen product is not one of the suggested matches')
        elif decision == 'create_new':
            material_id = None
        else:
            return ApplyOutcome('skipped', 'Possible duplicate awaiting review')
    leaf = resolution.category_id
    if not material_id:
        main = resolver.tax.categories.get(resolution.main_category_id or '')
        sub = resolver.tax.categories.get(resolution.subcategory_id or '') if resolution.subcategory_id else None
        if not main or not leaf:
            return ApplyOutcome('failed', 'Category could not be resolved')
        discipline = (row.discipline or '').strip().title()
        if discipline not in DISCIPLINES:
            discipline = resolution.discipline if resolution.discipline in DISCIPLINES else None
        unit = row.unit or 'No.'
        try:
            with db.begin_nested():
                material, created = create_material_record(
                    db, actor=actor, main_category=main, subcategory=sub, description=row.description, unit=unit,
                    source_unit=row.unit or '', specifications=row.specification, discipline=discipline,
                    import_batch_id=None, create_unknown_unit=True)
                db.flush()
        except HTTPException as exc:
            if exc.status_code == 409:
                existing = db.scalar(select(Material).where(
                    Material.category_id == leaf, Material.active.is_(True),
                    Material.normalized_description == normalize_text(row.description)).limit(1))
                if not existing:
                    return ApplyOutcome('failed', 'An archived Material Master product with this identity exists')
                material, created = existing, False
            else:
                return ApplyOutcome('failed', str(exc.detail)[:280])
        except IntegrityError:
            return ApplyOutcome('failed', 'Material Master product could not be created; retry the row')
        material_id = material.id
        resolver.created_materials[(leaf, canonical_product_text(row.description), normalize_unit(unit))] = material_id
    else:
        material = db.get(Material, material_id)
        if not material or not material.active:
            return ApplyOutcome('failed', 'Material Master product is inactive or missing')
        leaf = material.subcategory_id or material.category_id
    brand_id = resolution.brand_id
    brand_created = False
    if row.brand and not brand_id:
        brand, brand_created = get_or_create_brand(db, row.brand, actor, cache=brand_cache)
        brand_id = brand.id
    model_key = normalize_model(row.model)
    if (material_id, brand_id or '', model_key) in resolver._offerings:
        return ApplyOutcome('already_assigned', 'Already assigned to this supplier', material_id=material_id,
                            brand_created=brand_created)
    product = SupplierProduct(org_id=resolver.org.id, material_id=material_id, category_id=leaf, brand_id=brand_id,
                              brand_key=brand_id or '', model=row.model, model_key=model_key,
                              unit=normalize_unit(row.unit) if row.unit else '', specification=row.specification,
                              keywords=row.keywords, status='active', source=source, import_batch_id=import_batch_id,
                              created_by=actor.id if actor else None)
    try:
        with db.begin_nested():
            db.add(product)
            db.flush()
    except IntegrityError:
        resolver.register_offering(material_id, brand_id, row.model)
        return ApplyOutcome('already_assigned', 'Already assigned to this supplier', material_id=material_id,
                            brand_created=brand_created)
    resolver.register_offering(material_id, brand_id, row.model)
    if links is not None:
        links.setdefault(leaf, set()).add(material_id)
    return ApplyOutcome('created' if created else 'linked', '', product.id, material_id, brand_created)


# ---------------------------------------------------------------- listing

def product_rows(db: Session, org: Organization, tax: Taxonomy | None = None) -> list[dict]:
    """Supplier products plus legacy capability-linked materials that have no product record yet."""
    tax = tax or load_taxonomy(db)
    products = db.scalars(select(SupplierProduct).where(SupplierProduct.org_id == org.id)).all() if catalog_tables_ready(db) else []
    caps = db.execute(select(Capability.category_id, Capability.material_ids).where(Capability.org_id == org.id)).all()
    legacy: dict[str, str] = {}
    offered = {p.material_id for p in products}
    for category_id, ids in caps:
        for mid in ids or []:
            if isinstance(mid, str) and mid not in offered:
                legacy.setdefault(mid, category_id)
    material_ids = sorted({p.material_id for p in products} | set(legacy))
    materials = {}
    for chunk in _chunks(material_ids):
        for m in db.execute(select(Material.id, Material.name_en, Material.name_ar, Material.unit, Material.active,
                                   Material.subcategory_id, Material.category_id).where(Material.id.in_(chunk))):
            materials[m.id] = m
    brands = brand_names(db, [p.brand_id for p in products])
    contact_scope = _contact_scope(db, org.id)
    rows = []

    def category_fields(category_id):
        discipline, main, sub = tax.path(category_id)
        return {'discipline': discipline, 'main_category_id': main.id if main else None,
                'main_category': split_discipline(main.name_en)[1] if main else None,
                'main_category_ar': main.name_ar if main else None,
                'subcategory_id': sub.id if sub else None, 'subcategory': sub.name_en if sub else None,
                'subcategory_ar': sub.name_ar if sub else None}

    for p in products:
        m = materials.get(p.material_id)
        brand = brands.get(p.brand_id or '')
        rows.append({'id': p.id, 'kind': 'product', 'material_id': p.material_id, 'category_id': p.category_id,
                     **category_fields(p.category_id),
                     'description': m.name_en if m else '(missing product)', 'description_ar': (m.name_ar if m else '') or None,
                     'brand_id': p.brand_id, 'brand': brand['name'] if brand else None, 'model': p.model or None,
                     'unit': p.unit or (m.unit if m else None), 'specification': p.specification or None,
                     'keywords': p.keywords or None,
                     'status': p.status if (m and m.active) else 'material_archived', 'source': p.source,
                     'contacts': contact_scope.get(p.material_id, []), 'updated_at': p.updated_at})
    for mid, category_id in legacy.items():
        m = materials.get(mid)
        if not m:
            continue
        leaf = m.subcategory_id or m.category_id or category_id
        rows.append({'id': f'link:{mid}', 'kind': 'capability_link', 'material_id': mid, 'category_id': leaf,
                     **category_fields(leaf), 'description': m.name_en, 'description_ar': m.name_ar or None,
                     'brand_id': None, 'brand': None, 'model': None, 'unit': m.unit, 'specification': None, 'keywords': None,
                     'status': 'active' if m.active else 'material_archived', 'source': 'capability_link',
                     'contacts': contact_scope.get(mid, []), 'updated_at': None})
    return rows


def _contact_scope(db: Session, org_id: str) -> dict[str, list[dict]]:
    """material id -> product-specific contacts (assignments that name the material)."""
    caps = {cid: ids for cid, ids in db.execute(select(Capability.id, Capability.material_ids).where(Capability.org_id == org_id))}
    if not caps:
        return {}
    contacts = {c.id: c for c in db.scalars(select(Contact).where(
        Contact.org_id == org_id, Contact.deleted_at.is_(None), Contact.merged_into_contact_id.is_(None)))}
    out: dict[str, dict[str, dict]] = defaultdict(dict)
    for chunk in _chunks(list(caps)):
        for link in db.scalars(select(ContactCapability).where(ContactCapability.capability_id.in_(chunk))):
            contact = contacts.get(link.contact_id)
            if not contact or link.material_ids is None:
                continue
            for mid in link.material_ids:
                out[mid][contact.id] = {'id': contact.id, 'name': contact.name or contact.email or 'Unnamed contact'}
    return {mid: list(values.values()) for mid, values in out.items()}


def remove_products(db: Session, org: Organization, ids: list[str]) -> dict:
    """Remove supplier products (or legacy capability links). Material Master is never touched."""
    product_ids = [i for i in ids if not i.startswith('link:')]
    link_ids = {i.split(':', 1)[1] for i in ids if i.startswith('link:')}
    removed = 0
    materials: set[str] = set(link_ids)
    categories: set[str] = set()
    if product_ids:
        rows = db.scalars(select(SupplierProduct).where(SupplierProduct.org_id == org.id,
                                                       SupplierProduct.id.in_(product_ids))).all()
        if len(rows) != len(set(product_ids)):
            raise HTTPException(404, 'One or more products do not belong to this supplier')
        for row in rows:
            materials.add(row.material_id)
            categories.add(row.category_id)
            db.delete(row)
            removed += 1
        db.flush()
    unlinked = unlink_orphan_materials(db, org.id, materials)
    caps_categories = set(db.scalars(select(Capability.category_id).where(Capability.org_id == org.id).distinct()))
    refresh_auto_keywords(db, org.id, categories | caps_categories if link_ids else categories)
    return {'removed': removed + len(link_ids), 'unlinked_materials': unlinked}


def brand_partner_rows(db: Session, org: Organization, tax: Taxonomy | None = None) -> list[dict]:
    partners = db.scalars(select(SupplierBrandPartner).where(SupplierBrandPartner.org_id == org.id)).all()
    if not partners:
        return []
    tax = tax or load_taxonomy(db)
    brands = brand_names(db, [p.brand_id for p in partners])
    cats: dict[str, list[str]] = defaultdict(list)
    for chunk in _chunks([p.id for p in partners]):
        for link in db.scalars(select(SupplierBrandCategory).where(SupplierBrandCategory.partner_id.in_(chunk))):
            cats[link.partner_id].append(link.category_id)
    counts = dict(db.execute(select(SupplierProduct.brand_id, func.count()).where(
        SupplierProduct.org_id == org.id, SupplierProduct.brand_id.is_not(None)).group_by(SupplierProduct.brand_id)).all())

    def label(cid):
        _, main, sub = tax.path(cid)
        if not main:
            return None
        return f"{split_discipline(main.name_en)[1]} / {sub.name_en}" if sub else split_discipline(main.name_en)[1]

    rows = []
    for p in partners:
        brand = brands.get(p.brand_id, {'name': '?', 'aliases': []})
        rows.append({'id': p.id, 'brand_id': p.brand_id, 'brand': brand['name'], 'aliases': brand['aliases'],
                     'relationship_type': p.relationship_type, 'authorization_status': p.authorization_status,
                     'authorization_confirmed_at': p.authorization_confirmed_at, 'notes': p.notes or None,
                     'source': p.source, 'category_ids': cats.get(p.id, []),
                     'categories': [x for x in (label(c) for c in cats.get(p.id, [])) if x],
                     'product_count': int(counts.get(p.brand_id, 0))})
    rows.sort(key=lambda r: r['brand'].casefold())
    return rows


def set_partner_categories(db: Session, partner: SupplierBrandPartner, category_ids: list[str]):
    ids = list(dict.fromkeys(category_ids))
    if ids:
        valid = set(db.scalars(select(Category.id).where(Category.id.in_(ids), Category.active.is_(True))))
        if len(valid) != len(ids):
            raise HTTPException(422, 'Brand categories must be active Material Master categories')
    db.execute(delete(SupplierBrandCategory).where(SupplierBrandCategory.partner_id == partner.id,
                                                   SupplierBrandCategory.category_id.not_in(ids) if ids else true()))
    existing = set(db.scalars(select(SupplierBrandCategory.category_id).where(SupplierBrandCategory.partner_id == partner.id)))
    for cid in ids:
        if cid not in existing:
            db.add(SupplierBrandCategory(partner_id=partner.id, category_id=cid))


def upsert_partner(db: Session, org: Organization, brand: Brand, actor: User, *, relationship_type: str = 'brand_partner',
                   category_ids: list[str] | None = None, notes: str | None = None, source: str = 'admin',
                   confirm_authorization: bool = False) -> tuple[SupplierBrandPartner, bool]:
    """Create or update one partner without ever downgrading an explicit authorization."""
    if relationship_type not in RELATIONSHIP_TYPES:
        raise HTTPException(422, 'Unsupported brand relationship type')
    partner = db.scalar(select(SupplierBrandPartner).where(SupplierBrandPartner.org_id == org.id,
                                                           SupplierBrandPartner.brand_id == brand.id))
    created = False
    if partner is None:
        partner = SupplierBrandPartner(org_id=org.id, brand_id=brand.id, relationship_type=relationship_type,
                                       authorization_status='unconfirmed', notes=notes or '', source=source)
        try:
            with db.begin_nested():
                db.add(partner)
                db.flush()
            created = True
        except IntegrityError:
            partner = db.scalar(select(SupplierBrandPartner).where(SupplierBrandPartner.org_id == org.id,
                                                                   SupplierBrandPartner.brand_id == brand.id))
    elif source == 'admin':
        partner.relationship_type = relationship_type
        if notes is not None:
            partner.notes = notes
    if confirm_authorization and partner.relationship_type in AUTHORIZED_TYPES:
        from datetime import UTC, datetime
        partner.authorization_status = 'confirmed'
        partner.authorization_confirmed_at = datetime.now(UTC)
        partner.authorization_confirmed_by = actor.id
    elif partner.relationship_type not in AUTHORIZED_TYPES:
        partner.authorization_status = 'unconfirmed'
        partner.authorization_confirmed_at = None
        partner.authorization_confirmed_by = None
    if category_ids is not None:
        if source == 'admin':
            set_partner_categories(db, partner, category_ids)
        else:
            existing = set(db.scalars(select(SupplierBrandCategory.category_id).where(
                SupplierBrandCategory.partner_id == partner.id)))
            set_partner_categories(db, partner, [*existing, *category_ids])
    return partner, created
