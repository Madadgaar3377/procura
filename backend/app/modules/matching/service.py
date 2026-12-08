"""RFQ supplier matching entry points, shared helpers and the durable matching job.

The matching rules live in ``app.modules.matching.hierarchical`` (product description
first, then subcategory, then main-category fallback, per RFQ line).
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import logging
import re
import time
from types import SimpleNamespace

from sqlalchemy import cast, func, literal, or_, select
from sqlalchemy.dialects.postgresql import JSONB, insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app import catalog_cache
from app.config import get_settings
from app.models import RFQ, Capability, Category, Invitation, Material, Outbox, RFQItem, RFQMatch, User
from app.modules.materials.service import normalize_text
from app.modules.rfqs.material_matching import (
    canonical_product_text,
    category_pair,
    extract_keywords,
    family_similarity,
    product_search_terms,
    product_tokens,
    technical_conflict,
)
from app.security import as_utc

log = logging.getLogger(__name__)

LEVEL_EXACT = 'exact material'
LEVEL_ALIAS = 'product alias'
LEVEL_FAMILY = 'product family'
LEVEL_POTENTIAL = 'potential product'
LEVEL_SUB = 'subcategory'
LEVEL_MAIN = 'main category'
LEVEL_AI = 'AI-assisted semantic match'
LEVEL_ORDER = (LEVEL_EXACT, LEVEL_ALIAS, LEVEL_FAMILY, LEVEL_POTENTIAL, LEVEL_SUB, LEVEL_MAIN, LEVEL_AI)
PRODUCT_LEVELS = frozenset({LEVEL_EXACT, LEVEL_ALIAS, LEVEL_FAMILY})
# Product matches (stage 1). 'potential' (category fallback) is shown separately and never auto-invited.
MATCHED_STATUSES = ('eligible', 'partial')
LEVEL_MARKER = {
    LEVEL_EXACT: 'exact_material_item:',
    LEVEL_ALIAS: 'alias_item:',
    LEVEL_FAMILY: 'family_item:',
    LEVEL_POTENTIAL: 'potential_product_item:',
    LEVEL_SUB: 'exact_subcategory_item:',
    LEVEL_MAIN: 'main_category_item:',
    LEVEL_AI: 'ai_semantic_item:',
}
LEVEL_LABEL = {
    LEVEL_EXACT: 'Approved exact material capability',
    LEVEL_ALIAS: 'Approved product alias match',
    LEVEL_FAMILY: 'Approved product family match',
    LEVEL_POTENTIAL: 'Related supplier product (identity not confirmed)',
    LEVEL_SUB: 'Approved exact subcategory capability',
    LEVEL_MAIN: 'Approved main category capability',
    LEVEL_AI: 'AI-assisted semantic match based on verified supplier profile',
}
CATEGORY_WIDE_MIN_LINKS = 20
CATEGORY_WIDE_SHARE = 0.8
INTERNAL_REASON_PREFIXES = (
    'item:', 'coverage:', 'exact_materials:', 'taxonomy:', 'broad_only', 'buyer_approved_fallback',
    'fuzzy_item:', 'keyword_item:', *LEVEL_MARKER.values(),
)

BRAND_CLAUSE = re.compile(r'\bbrands?\s*:\s*([^;\n]+)', re.I)
MANDATORY_BRAND = re.compile(
    r'\b(?:only|mandatory|strictly|no\s+(?:alternatives?|equivalents?|substitut\w*))\b|\(\s*must\s*\)',
    re.I,
)


def requested_brand(item) -> tuple[str, set[str], bool] | None:
    """(display text, wanted brands, mandatory) from the RFQ line, or None when no brand is requested."""
    explicit = (getattr(item, 'required_brand', '') or '').strip()
    if explicit:
        names = {v.strip().casefold() for v in re.split(r'[,/|]|\bor\b', explicit) if v.strip()}
        return explicit, names, True
    raw_text = f'{item.description}\n{item.specifications or ""}'
    found = BRAND_CLAUSE.search(raw_text)
    if not found:
        return None
    clause = found.group(1).strip()
    mandatory = bool(MANDATORY_BRAND.search(clause))
    names = MANDATORY_BRAND.sub(' ', clause).replace('(', ' ').replace(')', ' ')
    wanted = {v.strip().casefold() for v in re.split(r'[,/|]|\bor\b', names) if v.strip()}
    return clause, wanted, mandatory


def match_level(reasons: list[str] | None, item_id: str | None = None) -> list[str]:
    """Evidence levels recorded in persisted markers (optionally for one RFQ line)."""
    found = []
    for level in LEVEL_ORDER:
        marker = LEVEL_MARKER[level]
        if any(r.startswith(marker) and (item_id is None or r == marker + item_id) for r in reasons or []):
            found.append(level)
    return found


NATIONWIDE_KEYWORDS = {
    'all', 'all cities', 'nationwide', 'kingdom-wide', 'kingdom wide', 'ksa', 'saudi arabia',
    'all saudi arabia', 'all ksa', 'all over saudi arabia', 'all over ksa', 'all kingdom', 'whole kingdom',
    'المملكة', 'جميع المدن', 'كل المدن', 'كافة المدن', 'السعودية',
}

CITY_ALIASES: dict[str, str] = {
    'riyadh': 'riyadh', 'al riyadh': 'riyadh', 'الرياض': 'riyadh',
    'jeddah': 'jeddah', 'jiddah': 'jeddah', 'جدة': 'jeddah', 'جده': 'jeddah',
    'dammam': 'dammam', 'al dammam': 'dammam', 'الدمام': 'dammam',
    'khobar': 'khobar', 'al khobar': 'khobar', 'alkhobar': 'khobar', 'الخبر': 'khobar',
    'dhahran': 'dhahran', 'الظهران': 'dhahran',
    'jubail': 'jubail', 'al jubail': 'jubail', 'الجبيل': 'jubail',
    'makkah': 'makkah', 'mecca': 'makkah', 'مكة': 'makkah', 'مكة المكرمة': 'makkah',
    'madinah': 'madinah', 'medina': 'madinah', 'المدينة': 'madinah', 'المدينة المنورة': 'madinah',
    'taif': 'taif', 'al taif': 'taif', 'الطائف': 'taif',
    'yanbu': 'yanbu', 'ينبع': 'yanbu',
    'abha': 'abha', 'أبها': 'abha', 'ابها': 'abha',
    'tabuk': 'tabuk', 'تبوك': 'tabuk',
    'qassim': 'qassim', 'buraydah': 'qassim', 'buraidah': 'qassim', 'القصيم': 'qassim', 'بريدة': 'qassim',
    'hofuf': 'hofuf', 'al ahsa': 'hofuf', 'alahsa': 'hofuf', 'الأحساء': 'hofuf', 'الهفوف': 'hofuf',
    'qatif': 'qatif', 'القطيف': 'qatif',
    'kharj': 'kharj', 'al kharj': 'kharj', 'الخرج': 'kharj',
    'hail': 'hail', 'حائل': 'hail',
    'najran': 'najran', 'نجران': 'najran',
    'jazan': 'jazan', 'jizan': 'jazan', 'جازان': 'jazan',
}

REGION_CITIES: dict[str, set[str]] = {
    'eastern province': {'dammam', 'khobar', 'dhahran', 'jubail', 'qatif', 'hofuf'},
    'eastern region': {'dammam', 'khobar', 'dhahran', 'jubail', 'qatif', 'hofuf'},
    'المنطقة الشرقية': {'dammam', 'khobar', 'dhahran', 'jubail', 'qatif', 'hofuf'},
    'الشرقية': {'dammam', 'khobar', 'dhahran', 'jubail', 'qatif', 'hofuf'},
    'riyadh region': {'riyadh', 'kharj'},
    'منطقة الرياض': {'riyadh', 'kharj'},
    'makkah region': {'jeddah', 'makkah', 'taif'},
    'western region': {'jeddah', 'makkah', 'taif', 'madinah', 'yanbu'},
    'western province': {'jeddah', 'makkah', 'taif', 'madinah', 'yanbu'},
    'منطقة مكة': {'jeddah', 'makkah', 'taif'},
    'المنطقة الغربية': {'jeddah', 'makkah', 'taif', 'madinah', 'yanbu'},
    'central region': {'riyadh', 'kharj', 'qassim'},
    'المنطقة الوسطى': {'riyadh', 'kharj', 'qassim'},
}


def normalize_city(value: str | None) -> str:
    raw = normalize_text(value or '')
    return CITY_ALIASES.get(raw, raw)


def normalize_product(value: str | None) -> str:
    """Normalize buyer and supplier wording without changing stored descriptions."""
    return canonical_product_text(value)


def city_covered_by(rfq_city: str | None, cap_city: str | None) -> tuple[bool, bool]:
    """Return (covered, exact_city_match) respecting Saudi city aliases, regions, and nationwide coverage."""
    rfq_norm = normalize_city(rfq_city)
    if not rfq_norm:
        return True, False
    cap_raw = normalize_text(cap_city or '')
    if not cap_raw:
        return False, False
    if any(separator in cap_raw for separator in (',', ';', '|')):
        return (True, False) if any(city_covered_by(rfq_city, part)[0] for part in re.split(r'[,;|]', cap_raw)) else (False, False)
    if cap_raw in NATIONWIDE_KEYWORDS:
        return True, False
    cap_norm = normalize_city(cap_raw)
    if cap_norm == rfq_norm:
        return True, True
    if rfq_norm in REGION_CITIES.get(cap_raw, set()):
        return True, False
    if cap_norm in REGION_CITIES.get(rfq_norm, set()):
        return True, False
    return False, False


def material_link(db, material_id):
    """JSON membership is evaluated by SQL, never by a supplier-wide Python scan."""
    if db.bind.dialect.name == 'postgresql':
        return cast(Capability.material_ids, JSONB).contains(func.jsonb_build_array(material_id))
    values = func.json_each(Capability.material_ids).table_valued('value')
    return select(literal(1)).select_from(values).where(values.c.value == material_id).exists()


def rfq_fingerprint(rfq: RFQ, items: list) -> str:
    """Deterministic fingerprint of an RFQ's matching-relevant fields and lines."""
    payload = {
        'rev': int(getattr(rfq, 'revision', 0) or 0),
        'city': rfq.city or '',
        'country': getattr(rfq, 'delivery_country', '') or '',
        'quals': sorted(rfq.required_qualifications or []),
        'items': [
            (
                i.id,
                i.material_id or '',
                i.main_category_id or '',
                i.subcategory_id or '',
                i.description or '',
                i.specifications or '',
                getattr(i, 'discipline', '') or '',
                getattr(i, 'required_brand', '') or '',
            )
            for i in items
        ],
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()[:24]


def match_and_invite(
    db: Session,
    rfq: RFQ,
    actor: User | None = None,
    limit: int | None = None,
    after_supplier_id: str | None = None,
    bounded: bool = False,
    single_batch: bool = False,
    time_budget: float | None = None,
    changed_item_ids: set[str] | None = None,
    expected_revision: int | None = None,
    skip_evaluated_revision: int | None = None,
    invite: bool = True,
) -> dict:
    """Match every RFQ line with the three-stage product-first engine and persist once.

    Paging arguments are accepted for job compatibility; the engine evaluates the RFQ in
    one set-based pass, so ``next_cursor`` is always None. Every line is re-evaluated even
    when ``changed_item_ids`` is given, so a revision's saved result is always complete.
    """
    from app.modules.matching import hierarchical
    empty = {
        'eligible_suppliers': 0, 'new_invitations': 0, 'invitations': [], 'evaluated_suppliers': 0,
        'ineligible_suppliers': 0, 'candidate_query_ms': 0.0, 'db_write_ms': 0.0, 'quotation_jobs_queued': 0,
        'notification_jobs_queued': 0, 'rejection_counts': {}, 'next_cursor': None,
    }
    if rfq.status not in {'published', 'collecting_quotes'} or as_utc(rfq.response_deadline) <= datetime.now(timezone.utc):
        return empty
    current_rev = int(getattr(rfq, 'revision', 0) or 0)
    if expected_revision is not None and expected_revision < current_rev:
        return {**empty, 'stale_revision': True}
    plan = hierarchical.evaluate(db, rfq)
    if expected_revision is not None:
        live_rev = db.scalar(select(RFQ.revision).where(RFQ.id == rfq.id))
        if live_rev is not None and int(live_rev) > expected_revision:
            return {**empty, 'stale_revision': True}
    summary = hierarchical.apply(db, plan, actor, invite=invite)
    db.flush()
    return {**empty, **summary, 'next_cursor': None}


_CATEGORY_CACHE: dict[tuple, tuple[float, dict]] = {}
_CATEGORY_CACHE_TTL = 120.0
_CATALOG_STAMP_CACHE: dict[tuple, tuple[float, object]] = {}
_CATALOG_STAMP_TTL = 15.0


def active_categories(db: Session) -> dict[str, SimpleNamespace]:
    """Active taxonomy as plain values; cached briefly per PostgreSQL database and catalog epoch."""
    postgres = db.bind.dialect.name == 'postgresql'
    key = (str(db.bind.url), catalog_cache._epoch()) if postgres else None
    if key:
        hit = _CATEGORY_CACHE.get(key)
        if hit and time.monotonic() - hit[0] < _CATEGORY_CACHE_TTL:
            return hit[1]
    rows = db.execute(select(
        Category.id, Category.name_en, Category.name_ar, Category.parent_id, Category.normalized_name
    ).where(Category.active.is_(True))).all()
    categories = {
        row.id: SimpleNamespace(
            id=row.id, name_en=row.name_en, name_ar=row.name_ar,
            parent_id=row.parent_id, normalized_name=row.normalized_name, active=True,
        )
        for row in rows
    }
    if key:
        _CATEGORY_CACHE.clear()
        _CATEGORY_CACHE[key] = (time.monotonic(), categories)
    return categories


def _product_description(description: str | None) -> str:
    """Product wording only: brand clauses describe a requirement, not the product."""
    return re.sub(r'(?:^|[;\n,])\s*brands?\s*:[^;\n]*', ' ', description or '', flags=re.I).strip()


def taxonomy_label(categories: dict, main: str | None, sub: str | None) -> str:
    return ' / '.join(categories[cid].name_en for cid in (main, sub) if cid and cid in categories)


def resolve_item_scopes(db: Session, requested, categories: dict) -> tuple[list[dict], dict]:
    """Resolve buyer taxonomy plus the Material Master product family for every RFQ line."""
    from app.modules.imports.bulk import normalize_discipline
    children: dict[str, set[str]] = {}
    for cid, category in categories.items():
        if category.parent_id:
            children.setdefault(category.parent_id, set()).add(cid)
    scopes: list[dict] = []
    terms: set[str] = set()
    for item, material in requested:
        main = item.main_category_id or (material.main_category_id if material else None)
        sub = item.subcategory_id or (material.subcategory_id if material else None)
        if not main and material:
            leaf = categories.get(material.category_id)
            if leaf:
                main = leaf.parent_id or leaf.id
                sub = leaf.id if leaf.parent_id else None
        clean_desc = _product_description(item.description)
        tokens = product_tokens(clean_desc)
        item_disc = getattr(item, 'discipline', '') or ''
        blocked = bool(
            (material and material.discipline and not normalize_discipline(material.discipline))
            or (item_disc and not normalize_discipline(item_disc))
        )
        scopes.append({
            'id': item.id, 'item': item, 'material': material, 'material_id': item.material_id,
            'main': main, 'sub': sub, 'tokens': tokens, 'phrase': canonical_product_text(clean_desc),
            'keywords': extract_keywords(clean_desc), 'blocked': blocked,
            'code': material.code.strip().casefold() if material and material.code else None,
        })
        terms.update(product_search_terms(tokens)[:6])

    info: dict[str, tuple[str, str | None, str | None, set[str]]] = {}
    exact_ids = {scope['material_id'] for scope in scopes if scope['material_id']}
    clauses = [
        Material.name_en.ilike('%' + t.replace('_', '\\_').replace('%', '\\%') + '%', escape='\\')
        for t in sorted(terms)[:120]
    ]
    if exact_ids:
        clauses.append(Material.id.in_(exact_ids))
    if clauses:
        for row in db.execute(select(
            Material.id, Material.name_en, Material.name_ar,
            Material.main_category_id, Material.subcategory_id, Material.category_id,
        ).where(Material.active.is_(True), or_(*clauses))).all():
            pair = category_pair(row, categories)
            if pair[0] not in categories:
                continue
            info[row.id] = (row.name_en, pair[0], pair[1], product_tokens(row.name_en) | product_tokens(row.name_ar))

    for scope in scopes:
        request = _product_description(scope['item'].description)
        specs = _product_description(scope['item'].specifications)
        family = {
            mid: sim for mid, value in info.items()
            if (sim := family_similarity(scope['tokens'], value[3]))
            and not technical_conflict(request, value[0], specs)
        }
        if len(scope['tokens']) == 1 and scope['sub']:
            (word,) = scope['tokens']
            family.update({
                mid: 0.5 for mid, value in info.items()
                if mid not in family and value[2] == scope['sub']
                and word in value[3] and not technical_conflict(request, value[0], specs)
            })
        if scope['material_id'] in info:
            family[scope['material_id']] = 1.0
        if scope['main']:
            family = {mid: sim for mid, sim in family.items() if info[mid][1] == scope['main']}
        pairs = Counter((info[mid][1], info[mid][2]) for mid in family)
        family_main, family_sub = pairs.most_common(1)[0][0] if pairs else (None, None)
        family_subs = {sub for _, sub in pairs if sub}
        scope_mains = {cid for cid in {scope['main'], *(main for main, _ in pairs)} if cid}
        scope_subs = {cid for cid in {scope['sub'], *family_subs} if cid}
        exact_sub = info[scope['material_id']][2] if scope['material_id'] in info else None
        capability_subs = {
            cid for cid in (scope['sub'], exact_sub, family_sub)
            if cid and cid in categories
            and (not scope['main'] or cid == scope['sub'] or categories[cid].parent_id == scope['main'])
        }
        exact_sub_id = info[scope['material_id']][2] if scope['material_id'] in info else None
        generic_cats = set()
        for cid in {scope['main'], scope['sub'], exact_sub_id, family_sub} - {None}:
            if cid not in categories:
                continue
            words = product_tokens(categories[cid].name_en)
            if categories[cid].parent_id in categories:
                words |= product_tokens(categories[categories[cid].parent_id].name_en)
            if not scope['tokens'] or scope['tokens'] <= words:
                generic_cats.add(cid)
        scope['generic_cats'] = generic_cats
        scope['generic'] = bool(generic_cats)
        scope.update({
            'capability_subs': capability_subs,
            'family': family,
            'family_main': family_main,
            'family_sub': family_sub,
            'family_label': taxonomy_label(categories, family_main, family_sub),
            'scope_mains': scope_mains,
            'scope_subs': scope_subs,
            'descriptive_subs': {
                sid for sid in scope_subs
                if sid in categories and scope['tokens'] & product_tokens(categories[sid].name_en)
            },
            'related': scope_mains | scope_subs | capability_subs | {c for m in scope_mains for c in children.get(m, ())},
            'conflict': bool(family and scope['main'] and (
                family_main != scope['main'] or (scope['sub'] and scope['sub'] not in family_subs)
            )),
            'clean_request': request,
            'clean_specs': specs,
        })
    return scopes, info


def _dialect_insert(db: Session, model):
    if db.bind.dialect.name == 'postgresql':
        return pg_insert(model)
    return sqlite_insert(model)



def _match_batch(db: Session, rfq: RFQ, actor: User | None = None, limit: int | None = None,
                 after_supplier_id: str | None = None, bounded: bool = False, evaluate_only: bool = False,
                 supplier_ids: list[str] | None = None, **_legacy) -> dict:
    """Compatibility entry point. ``evaluate_only`` returns the read-only evaluation for given suppliers."""
    if not evaluate_only:
        return match_and_invite(db, rfq, actor)
    from app.modules.matching import hierarchical
    if rfq.status not in {'published', 'collecting_quotes'} or as_utc(rfq.response_deadline) <= datetime.now(timezone.utc):
        return {'eligible_ids': [], 'auto_invite_ids': [], 'evaluated_suppliers': 0, 'ineligible_by_status': {},
                'ineligible_detail': {}, 'covered_items': {}, 'item_evidence': {}, 'match_levels': {}, 'item_levels': {}}
    plan = hierarchical.evaluate(db, rfq)
    results = hierarchical.supplier_results(plan)
    wanted = set(supplier_ids) if supplier_ids is not None else set(results)
    rows = {oid: row for oid, row in results.items() if oid in wanted}
    product = [oid for oid, row in sorted(rows.items(), key=lambda kv: -kv[1]['score']) if row['status'] in MATCHED_STATUSES]
    shown = product + [oid for oid, row in rows.items() if row['status'] == hierarchical.POTENTIAL_STATUS]
    level = {hierarchical.EXACT: LEVEL_EXACT, hierarchical.FUZZY: LEVEL_FAMILY, hierarchical.SUB: LEVEL_SUB, hierarchical.MAIN: LEVEL_MAIN}
    return {
        'eligible_ids': shown,
        'auto_invite_ids': product,
        'evaluated_suppliers': len(rows),
        'ineligible_by_status': dict(Counter(row['status'] for row in rows.values() if row['status'] not in {*MATCHED_STATUSES, hierarchical.POTENTIAL_STATUS})),
        'ineligible_detail': {oid: f"{row['status']}: {next(iter(row['excluded'].values()))[1]}"
                              for oid, row in rows.items() if row['excluded'] and not row['product'] and not row['fallback']},
        'covered_items': {oid: sorted(row['product'] or row['fallback']) for oid, row in rows.items() if row['product'] or row['fallback']},
        'item_evidence': {oid: hierarchical.invitation_evidence(plan, row, hierarchical.PRODUCT_TYPES + hierarchical.FALLBACK_TYPES)
                          for oid, row in rows.items()},
        'match_levels': {oid: sorted({level[e.type] for e in {**row['fallback'], **row['product']}.values()}, key=LEVEL_ORDER.index)
                         for oid, row in rows.items()},
        'item_levels': {e.item.id: dict(Counter(level[ev.type] for oid, ev in e.matches.items() if oid in wanted)) for e in plan.items},
        'candidate_query_ms': round(plan.query_ms, 2),
    }


RECEIVED_DELIVERY_STATUSES = ('processed', 'awaiting_status', 'uncertain')


def supersede_plan(db, rfq, org_ids) -> dict:
    """Read-only: which active invitations of these suppliers would be cancelled or preserved."""
    from app.models import Quotation
    empty = {'cancel': [], 'preserve': [], 'deliveries': [], 'unsent_events': 0}
    if not org_ids:
        return empty
    candidates = db.scalars(select(Invitation).where(
        Invitation.rfq_id == rfq.id,
        Invitation.status.in_({'invited', 'accepted', 'declined'}),
        Invitation.supplier_org_id.in_(list(org_ids)),
    )).all()
    if not candidates:
        return empty
    ids = [inv.supplier_org_id for inv in candidates]
    answered = set(db.scalars(select(Quotation.supplier_org_id).where(
        Quotation.rfq_id == rfq.id, Quotation.supplier_org_id.in_(ids), Quotation.status != 'draft'
    )))
    deliveries = db.scalars(select(Outbox).where(
        Outbox.event == 'notification.delivery',
        Outbox.payload['context']['rfq_id'].as_string() == rfq.id,
        Outbox.payload['context']['org_id'].as_string().in_(ids),
    )).all()
    received = {e.payload['context']['org_id'] for e in deliveries if e.status in RECEIVED_DELIVERY_STATUSES}
    cancel = [
        inv for inv in candidates
        if inv.status == 'invited' and inv.supplier_org_id not in answered and inv.supplier_org_id not in received
    ]
    cancel_orgs = {inv.supplier_org_id for inv in cancel}
    unsent = sum(1 for e in deliveries if e.payload['context']['org_id'] in cancel_orgs and e.status in {'pending', 'retry'})
    if cancel:
        unsent += int(db.scalar(select(func.count()).select_from(Outbox).where(
            Outbox.event == 'rfq.invitation',
            Outbox.status.in_({'pending', 'retry'}),
            Outbox.payload['invitation_id'].as_string().in_([inv.id for inv in cancel]),
        )) or 0)
    return {
        'cancel': cancel,
        'preserve': [inv for inv in candidates if inv.supplier_org_id not in cancel_orgs],
        'deliveries': deliveries,
        'unsent_events': unsent,
    }


def supersede_invitations(db, rfq, reasons_by_org: dict[str, str], actor=None) -> int:
    """Cancel never-delivered invitations of suppliers that no longer qualify."""
    if not reasons_by_org:
        return 0
    from app.security import audit
    plan = supersede_plan(db, rfq, list(reasons_by_org))
    deliveries = plan['deliveries']
    now = datetime.now(timezone.utc)
    cancelled = 0
    cancel_ids = [inv.id for inv in plan['cancel']]
    inv_events_by_inv: dict[str, list[Outbox]] = {}
    if cancel_ids:
        for ev in db.scalars(select(Outbox).where(
            Outbox.event == 'rfq.invitation',
            Outbox.payload['invitation_id'].as_string().in_(cancel_ids),
            Outbox.status.in_({'pending', 'retry'}),
        )):
            inv_events_by_inv.setdefault(ev.payload.get('invitation_id'), []).append(ev)
    for inv in plan['cancel']:
        reason = reasons_by_org[inv.supplier_org_id][:200]
        inv.status, inv.cancelled_at, inv.cancellation_reason = 'cancelled', now, reason
        for event in inv_events_by_inv.get(inv.id, []):
            event.status, event.delivery_status, event.next_attempt_at = 'skipped', 'superseded_not_eligible', None
        for event in deliveries:
            if event.payload['context']['org_id'] == inv.supplier_org_id and event.status in {'pending', 'retry'}:
                event.status, event.delivery_status, event.next_attempt_at = 'skipped', 'superseded_not_eligible', None
        audit(
            db, actor, 'rfq.invitation_superseded', rfq.buyer_org_id, inv.id,
            rfq_id=rfq.id, supplier_org_id=inv.supplier_org_id, reason=reason,
        )
        cancelled += 1
    return cancelled


def eligible_supplier_ids(db, rfq, org_ids):
    return {oid for oid, reason in supplier_eligibility(db, rfq, org_ids).items() if reason is None}


BROAD_ONLY_REASON = (
    'review_required: category fallback only (product availability not confirmed); '
    'shown to the buyer for review, never invited automatically'
)
NOT_CANDIDATE_REASON = 'not_matched: no capability, product or price-list evidence for any RFQ line'


def supplier_eligibility(db, rfq, org_ids) -> dict[str, str | None]:
    return {oid: entry['reason'] for oid, entry in supplier_evaluations(db, rfq, org_ids).items()}


def supplier_evaluations(db, rfq, org_ids) -> dict[str, dict]:
    """Read-only evaluation for the given suppliers (one engine pass, memoised per session)."""
    memo = db.info.setdefault('eligibility_memo', {})
    ids = [oid for oid in dict.fromkeys(org_ids) if (rfq.id, oid) not in memo]
    if ids:
        result = _match_batch(db, rfq, evaluate_only=True, supplier_ids=ids)
        auto = set(result.get('auto_invite_ids', []))
        shown = set(result.get('eligible_ids', []))
        detail = result.get('ineligible_detail', {})
        for oid in ids:
            memo[(rfq.id, oid)] = {
                'reason': (
                    None if oid in auto else BROAD_ONLY_REASON if oid in shown
                    else detail.get(oid, NOT_CANDIDATE_REASON)
                ),
                'covered_items': result.get('covered_items', {}).get(oid, []),
                'item_evidence': result.get('item_evidence', {}).get(oid, {}),
            }
    return {oid: memo[(rfq.id, oid)] for oid in org_ids}


def _emit_matching_log(
    *,
    rfq_id: str | None,
    rfq_revision: int,
    job_id: str,
    queue_wait_ms: float,
    candidate_query_ms: float,
    candidates_found: int,
    filtered_suppliers: int,
    rejection_counts: dict[str, int],
    db_write_ms: float,
    total_matching_ms: float,
    quotation_jobs_queued: int,
    notification_jobs_queued: int,
    status: str,
    worker_error: str | None = None,
) -> None:
    record_data = {
        'event': 'rfq.matching.telemetry',
        'rfq_id': rfq_id,
        'rfq_revision': rfq_revision,
        'job_id': job_id,
        'status': status,
        'queue_wait_ms': round(queue_wait_ms, 1),
        'candidate_query_ms': round(candidate_query_ms, 1),
        'candidates_found': candidates_found,
        'filtered_suppliers': filtered_suppliers,
        'rejection_counts': rejection_counts,
        'db_write_ms': round(db_write_ms, 1),
        'total_matching_ms': round(total_matching_ms, 1),
        'quotation_jobs_queued': quotation_jobs_queued,
        'notification_jobs_queued': notification_jobs_queued,
        'worker_error': worker_error,
    }
    if worker_error:
        log.error('rfq_matching %s', json.dumps(record_data, sort_keys=True))
    else:
        log.info('rfq_matching %s', json.dumps(record_data, sort_keys=True))


def run_matching_job(
    bind,
    job_id: str,
    *,
    time_budget: float | None,
    restart: bool = False,
    leased: bool = False,
) -> dict | None:
    """Advance one durable rfq.published job with revision safety and structured telemetry."""
    from sqlalchemy.orm import sessionmaker
    sessions = sessionmaker(bind=bind, autoflush=False, expire_on_commit=False)
    started = time.monotonic()
    summary: dict | None = None
    first = True
    while True:
        with sessions() as db:
            rfq_id = None
            rfq_rev = 0
            queue_wait_ms = 0.0
            try:
                job = db.scalar(
                    select(Outbox)
                    .where(
                        Outbox.id == job_id,
                        Outbox.status.in_({'processing'} if leased else {'pending', 'retry'}),
                    )
                    .with_for_update(skip_locked=True)
                )
                if job is None:
                    db.rollback()
                    return summary
                rfq_id = (job.payload or {}).get('rfq_id')
                # Serialize each page with revision publication. Without the RFQ
                # row lock, an older worker can pass the revision check and then
                # commit its match/invitation writes after a newer revision.
                rfq = db.scalar(select(RFQ).where(RFQ.id == rfq_id).with_for_update()) if rfq_id else None
                if rfq is None or rfq.status not in {'published', 'collecting_quotes'}:
                    db.rollback()
                    return summary
                rfq_rev = int(getattr(rfq, 'revision', 0) or 0)
                job_rev = (job.payload or {}).get('revision')
                if job.created_at:
                    queue_wait_ms = max(0.0, (datetime.now(timezone.utc) - as_utc(job.created_at)).total_seconds() * 1000.0)

                # Stale-revision protection: never let an older job overwrite a newer RFQ revision.
                if job_rev is not None and int(job_rev) < rfq_rev:
                    job.status = 'skipped'
                    job.delivery_status = 'stale_rfq_revision'
                    job.next_attempt_at = None
                    job.lock_until = None
                    db.commit()
                    _emit_matching_log(
                        rfq_id=rfq.id, rfq_revision=rfq_rev, job_id=job.id, queue_wait_ms=queue_wait_ms,
                        candidate_query_ms=0.0, candidates_found=0, filtered_suppliers=0, rejection_counts={},
                        db_write_ms=0.0, total_matching_ms=0.0, quotation_jobs_queued=0, notification_jobs_queued=0,
                        status='skipped_stale_revision',
                    )
                    return summary

                # Revision-based idempotency: if another job already completed matching for this exact revision & fingerprint,
                # skip redundant re-evaluation unless an explicit admin rerun/restart was requested.
                active_items = db.scalars(
                    select(RFQItem).where(RFQItem.rfq_id == rfq.id, RFQItem.is_active.is_(True))
                    .order_by(RFQItem.line_number, RFQItem.created_at, RFQItem.id)
                ).all()
                fp = rfq_fingerprint(rfq, active_items)
                is_explicit_rerun = bool(
                    restart or (job.payload or {}).get('requested_by') or (job.payload or {}).get('repaired')
                )
                if not is_explicit_rerun and not (job.payload or {}).get('cursor'):
                    already_done = db.scalar(select(Outbox.id).where(
                        Outbox.id != job.id,
                        Outbox.event == 'rfq.published',
                        Outbox.status == 'processed',
                        Outbox.payload['rfq_id'].as_string() == rfq.id,
                        Outbox.payload['fingerprint'].as_string() == fp,
                    ).limit(1))
                    if already_done:
                        job.status = 'skipped'
                        job.delivery_status = 'duplicate_revision_match'
                        job.next_attempt_at = None
                        job.lock_until = None
                        db.commit()
                        matched_cnt = int(db.scalar(select(func.count()).select_from(RFQMatch).where(
                            RFQMatch.rfq_id == rfq.id, RFQMatch.status.in_(MATCHED_STATUSES)
                        )) or 0)
                        return {
                            'eligible_suppliers': matched_cnt, 'new_invitations': 0, 'invitations': [],
                            'evaluated_suppliers': 0, 'ineligible_suppliers': 0, 'next_cursor': None,
                        }

                page_started = time.monotonic()
                fresh = restart and first
                changed = (
                    None if job.payload.get('full_rematch') or 'matching_item_ids' not in job.payload
                    else set(job.payload['matching_item_ids'])
                )
                saved_cursor = None if fresh else job.payload.get('cursor')
                skip_rev = (
                    rfq_rev
                    if (not fresh and not is_explicit_rerun and changed is None and rfq_rev > 0 and saved_cursor is not None)
                    else None
                )
                page = match_and_invite(
                    db,
                    rfq,
                    bounded=True,
                    single_batch=True,
                    limit=get_settings().matching_batch_size,
                    after_supplier_id=saved_cursor,
                    changed_item_ids=changed,
                    expected_revision=int(job_rev) if job_rev is not None else rfq_rev,
                    skip_evaluated_revision=skip_rev,
                )
                if page.get('stale_revision'):
                    db.rollback()
                    with sessions() as s2:
                        j2 = s2.get(Outbox, job_id)
                        if j2:
                            j2.status = 'skipped'
                            j2.delivery_status = 'stale_rfq_revision'
                            j2.lock_until = None
                            s2.commit()
                    return summary

                cursor = page.get('next_cursor')
                payload = {key: value for key, value in job.payload.items() if key != 'cursor'}
                previous_ms = 0.0 if fresh else float(job.payload.get('matching_duration_ms') or 0.0)
                previous_evaluated = 0 if fresh else int(job.payload.get('evaluated_suppliers') or 0)
                previous_cand_ms = 0.0 if fresh else float(job.payload.get('candidate_query_ms') or 0.0)
                previous_write_ms = 0.0 if fresh else float(job.payload.get('db_write_ms') or 0.0)
                previous_quote_jobs = 0 if fresh else int(job.payload.get('quotation_jobs_queued') or 0)
                previous_notif_jobs = 0 if fresh else int(job.payload.get('notification_jobs_queued') or 0)
                merged_rejections = {} if fresh else dict(job.payload.get('rejection_counts') or {})
                for rk, rv in (page.get('rejection_counts') or {}).items():
                    merged_rejections[rk] = merged_rejections.get(rk, 0) + rv

                page_ms = (time.monotonic() - page_started) * 1000.0
                total_ms = round(previous_ms + page_ms, 1)
                total_eval = previous_evaluated + page.get('evaluated_suppliers', 0)
                total_cand_ms = round(previous_cand_ms + float(page.get('candidate_query_ms', 0.0)), 1)
                total_write_ms = round(previous_write_ms + float(page.get('db_write_ms', 0.0)), 1)
                total_quote_jobs = previous_quote_jobs + page.get('quotation_jobs_queued', 0)
                total_notif_jobs = previous_notif_jobs + page.get('notification_jobs_queued', 0)

                payload.update(
                    progressed_at=datetime.now(timezone.utc).isoformat(),
                    matching_duration_ms=total_ms,
                    evaluated_suppliers=total_eval,
                    candidate_query_ms=total_cand_ms,
                    db_write_ms=total_write_ms,
                    queue_wait_ms=round(queue_wait_ms, 1),
                    quotation_jobs_queued=total_quote_jobs,
                    notification_jobs_queued=total_notif_jobs,
                    rejection_counts=merged_rejections,
                    rfq_revision=rfq_rev,
                    fingerprint=fp,
                )
                if cursor:
                    payload['cursor'] = cursor
                else:
                    payload['completed_at'] = payload['progressed_at']
                job.payload = payload
                over_budget = time_budget is not None and time.monotonic() - started >= time_budget
                eligible_total = int(db.scalar(select(func.count()).select_from(RFQMatch).where(
                    RFQMatch.rfq_id == rfq.id, RFQMatch.status.in_({'eligible', 'partial'})
                )) or 0)
                if not cursor and job.payload.get('revision'):
                    from app.models import RFQRevision
                    revision = db.scalar(select(RFQRevision).where(
                        RFQRevision.rfq_id == rfq.id, RFQRevision.number == job.payload['revision']
                    ))
                    if revision:
                        revision.matching_summary = {
                            'evaluated_suppliers': total_eval,
                            'eligible_suppliers': eligible_total,
                            'active_invitations': int(db.scalar(select(func.count()).select_from(Invitation).where(
                                Invitation.rfq_id == rfq.id, Invitation.status != 'cancelled'
                            )) or 0),
                            'completed_at': payload['completed_at'],
                        }
                job.status = 'processed' if not cursor else ('processing' if leased and not over_budget else 'pending')
                if job.status != 'processing':
                    job.lock_until = None
                job.next_attempt_at = None
                job.last_error = None
                db.commit()

                if not cursor:
                    _emit_matching_log(
                        rfq_id=rfq.id,
                        rfq_revision=rfq_rev,
                        job_id=job.id,
                        queue_wait_ms=queue_wait_ms,
                        candidate_query_ms=total_cand_ms,
                        candidates_found=total_eval,
                        filtered_suppliers=eligible_total,
                        rejection_counts=merged_rejections,
                        db_write_ms=total_write_ms,
                        total_matching_ms=total_ms,
                        quotation_jobs_queued=total_quote_jobs,
                        notification_jobs_queued=total_notif_jobs,
                        status='completed',
                    )
            except Exception as exc:
                db.rollback()
                _emit_matching_log(
                    rfq_id=rfq_id,
                    rfq_revision=rfq_rev,
                    job_id=job_id,
                    queue_wait_ms=queue_wait_ms,
                    candidate_query_ms=0.0,
                    candidates_found=0,
                    filtered_suppliers=0,
                    rejection_counts={},
                    db_write_ms=0.0,
                    total_matching_ms=(time.monotonic() - started) * 1000.0,
                    quotation_jobs_queued=0,
                    notification_jobs_queued=0,
                    status='error',
                    worker_error=type(exc).__name__,
                )
                raise
        first = False
        if summary is None:
            summary = {
                'eligible_suppliers': 0, 'new_invitations': 0, 'invitations': [],
                'evaluated_suppliers': 0, 'ineligible_suppliers': 0,
            }
        for key in ('eligible_suppliers', 'new_invitations', 'evaluated_suppliers', 'ineligible_suppliers'):
            summary[key] += page.get(key, 0)
        summary['invitations'].extend(page.get('invitations', []))
        summary['next_cursor'] = cursor
        if not cursor or (time_budget is not None and time.monotonic() - started >= time_budget):
            return summary
