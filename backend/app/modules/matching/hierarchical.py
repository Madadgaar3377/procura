"""Product-first, three-stage RFQ supplier matching.

Every RFQ line is matched on its own:

1. Product description: the line is compared with the supplier's own product records
   (catalogue products, private price list, supplier-specific capability material links,
   supplier-specific imported product lists and the supplier's company description).
   Exact wording (after case, punctuation, plural, word order and approved alias
   normalisation) is an Exact Product Match; wording that covers the line's product words
   with spelling tolerance is a Fuzzy Product Match. When any qualified product match exists
   the line stops here.
2. Subcategory fallback, only when stage 1 found nothing: suppliers with approved
   capabilities or products in the line's subcategory. Product availability is not confirmed.
3. Main category fallback, only when stages 1 and 2 found nothing.

Discipline, category, location and brand rank and explain results; missing values never
reject a supplier. Mandatory buyer requirements (explicit brand, project qualifications)
and technical conflicts are respected. Imported product lists repeated verbatim for many
suppliers are category templates copied from the Material Master; they are never treated
as a supplier's own product evidence, only as a ranking signal inside the fallback stages.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from difflib import SequenceMatcher
from functools import lru_cache
import math
import re
import time
from uuid import uuid4

from sqlalchemy import delete, func, or_, select, text

from app.config import get_settings
from app.models import (
    RFQ, Brand, BrandAlias, Capability, SupplierBrandCategory, ImportedSupplierTrade, Invitation, Material, Organization, Outbox,
    PriceBookItem, RFQItem, RFQItemMatch, RFQMatch, SupplierBrandPartner, SupplierProduct, User,
)
from app.modules.materials.service import normalize_text
from app.modules.rfqs.material_matching import (
    PRODUCT_ALIASES, STOPWORDS, canonical_product_text, technical_conflict,
)

EXACT, FUZZY, SUB, MAIN = 'exact_product', 'fuzzy_product', 'subcategory', 'main_category'
PRODUCT_TYPES = (EXACT, FUZZY)
FALLBACK_TYPES = (SUB, MAIN)
STAGE_OF = {EXACT: 1, FUZZY: 1, SUB: 2, MAIN: 3}
MATCH_LABELS = {
    EXACT: 'Exact Product Match', FUZZY: 'Fuzzy Product Match',
    SUB: 'Subcategory Match', MAIN: 'Main Category Match',
}
FALLBACK_NOTICE = 'Relevant supplier category found. Requested product availability is not confirmed.'
POTENTIAL_STATUS = 'potential'
BUYER_APPROVED_FALLBACK = 'buyer_approved_fallback'
SOURCE_PRIORITY = {
    'supplier_product': 0, 'price_book': 1, 'capability_material': 2, 'capability_keywords': 3, 'imported_product': 4,
    'company_profile': 5,
}
SOURCE_LABELS = {
    'supplier_product': 'supplier catalogue product', 'price_book': 'supplier price list',
    'capability_material': 'supplier product capability', 'capability_keywords': 'supplier capability products',
    'imported_product': 'supplier product list',
    'company_profile': 'supplier company profile', 'capability': 'approved category capability',
}
MAX_RANK = 120
CATEGORY_WIDE_MIN_LINKS = 20
CATEGORY_WIDE_SHARE = 0.8
WRITE_CHUNK = 500

_EXTRA_STOP = {
    'of', 'in', 'to', 'or', 'on', 'at', 'by', 'an', 'as', 'is', 'be', 'no', 'a', 'the', 'll',
    'installation', 'supplying', 'provision', 'including', 'incl', 'etc', 'misc', 'various', 'see', 'technical',
    'specification', 'specifications', 'product', 'products', 'defined', 'approved', 'equivalent', 'similar',
    'testing', 'commissioning', 'required', 'requirement', 'requirements', 'per', 'as', 'from', 'all',
}
# Units and counted features written after a number ("2 inch", "24 port", "3 way", "4 core").
# With the number they form one technical code; alone they never name a product.
_UNITS = frozenset({
    'inch', 'inches', 'in', 'mm', 'cm', 'm', 'mtr', 'mtrs', 'meter', 'meters', 'metre', 'metres', 'ft', 'feet', 'kg', 'kgs',
    'g', 'gram', 'grams', 'ton', 'tons', 'l', 'ltr', 'litre', 'liter', 'litres', 'liters', 'a', 'amp', 'amps', 'ampere',
    'v', 'volt', 'volts', 'kv', 'w', 'watt', 'watts', 'kw', 'kva', 'hp', 'bar', 'psi', 'pn', 'sqmm', 'mm2', 'way', 'ways',
    'gang', 'pole', 'poles', 'core', 'cores', 'port', 'ports', 'pin', 'pins', 'channel', 'channels', 'lm', 'lumen', 'lumens',
})
_PURE_UNITS = frozenset({'inch', 'inches', 'mm', 'cm', 'mtr', 'mtrs', 'kg', 'kgs', 'ltr', 'kva', 'kw', 'kv', 'sqmm'})
_STOP = frozenset(STOPWORDS | _EXTRA_STOP | _PURE_UNITS)
_INFLECTIONS = {'piping': 'pipe', 'wiring': 'wire', 'cabling': 'cable', 'tubing': 'tube', 'pumping': 'pump',
                'lighting': 'light', 'ducting': 'duct', 'racking': 'rack',
                # British and American spellings of the same word.
                'fibre': 'fiber', 'aluminum': 'aluminium', 'colour': 'color', 'galvanised': 'galvanized',
                'armoured': 'armored', 'metre': 'meter', 'centre': 'center', 'grey': 'gray'}
_ALIAS_HEADS = {canonical: variants for canonical, variants in PRODUCT_ALIASES}
_PAREN = re.compile(r'\([^)]*\)|\[[^\]]*\]')
_ALT_SPLIT = re.compile(r'\s+/\s+')
_PRIMARY_SPLIT = re.compile(r'\s+[—–-]\s+|[;\n,]|\.\s|:\s|\s+(?:for|with|to suit|suitable for)\s+', re.I)
_FRAGMENT_SPLIT = re.compile(r'[;\n|]+')
_PROFILE_SPLIT = re.compile(r'[;\n|/,]+')
_SAUDI = {'sa', 'ksa', 'saudi arabia', 'kingdom of saudi arabia', 'المملكة العربية السعودية', 'السعودية'}


# ---------------------------------------------------------------------------------------------
# Text normalisation
# ---------------------------------------------------------------------------------------------

def _singular(token: str) -> str:
    token = _INFLECTIONS.get(token, token)
    if token.endswith('ies') and len(token) > 4:
        return token[:-3] + 'y'
    if token.endswith('s') and not token.endswith('ss') and len(token) > 3:
        return _INFLECTIONS.get(token[:-1], token[:-1])
    return token


# Multi-word alias variants as singular word sets, longest first.
_ALIAS_WORD_SETS = tuple(
    (canonical, sorted({frozenset(_singular(w) for w in v.split()) for v in variants if ' ' in v}, key=len, reverse=True))
    for canonical, variants in PRODUCT_ALIASES
)
# Every word an alias is written with: a product named "Card, Network Interface" has the head "card".
_ALIAS_WORDS = {canonical: {_singular(w) for v in variants for w in v.split()} | {canonical}
                for canonical, variants in PRODUCT_ALIASES}


def code_tokens(text: str | None) -> frozenset[str]:
    """Technical codes: tokens with digits, a number joined to its unit ("3 way" -> "3way")."""
    tokens = canonical_product_text(text).split()
    out = set()
    for i, token in enumerate(tokens):
        if not any(ch.isdigit() for ch in token):
            continue
        if token.isdigit() and i + 1 < len(tokens) and tokens[i + 1] in _UNITS:
            out.add(token + _singular(tokens[i + 1]))
        else:
            out.add(token)
    return frozenset(out)


def ordered_words(text: str | None) -> list[str]:
    """Product words in order: aliases applied, plurals folded, stopwords and codes removed."""
    out = []
    previous = ''
    for token in canonical_product_text(text).split():
        after_number, previous = previous.isdigit(), token
        if len(token) < 2 or token in _STOP or any(ch.isdigit() for ch in token) or (after_number and token in _UNITS):
            continue
        token = _singular(token)
        if token and token not in _STOP and token not in out:
            out.append(token)
    # Word-order variants of approved aliases ("Card, Network Interface").
    present = set(out)
    for canonical, variants in _ALIAS_WORD_SETS:
        if canonical in present:
            continue
        for words in variants:
            if words <= present:
                position = max(out.index(w) for w in words)
                out = [w for w in out[:position + 1] if w not in words] + [canonical] + [w for w in out[position + 1:] if w not in words]
                present = set(out)
                break
    return out


@lru_cache(maxsize=65536)
def literal_words(text: str | None) -> frozenset[str]:
    """Product words as written (plurals folded, no alias substitution): Exact needs these equal."""
    out = set()
    previous = ''
    head = re.split(r'[;\n]', _PAREN.sub(' ', text or ''), maxsplit=1)[0]
    for token in re.sub(r'[^\w]+', ' ', normalize_text(head)).split():
        after_number, previous = previous.isdigit(), token
        if len(token) < 2 or token in _STOP or any(ch.isdigit() for ch in token) or (after_number and token in _UNITS):
            continue
        out.add(_singular(token))
    return frozenset(out)


def primary_phrase(text: str | None) -> str:
    """The product name part of a description: before sizes, applications and remarks."""
    cleaned = _PAREN.sub(' ', text or '')
    first = _ALT_SPLIT.split(cleaned, maxsplit=1)[0]
    return _PRIMARY_SPLIT.split(first, maxsplit=1)[0]


@dataclass(frozen=True)
class Phrase:
    words: tuple[str, ...]

    @property
    def tokens(self) -> frozenset[str]:
        return frozenset(self.words)

    @property
    def head(self) -> str | None:
        return self.words[-1] if self.words else None


def request_phrases(description: str | None) -> list[Phrase]:
    """Primary product phrase plus alternative names given after ' / ' (never sizes or labels)."""
    text = description or ''
    primary = ordered_words(primary_phrase(text)) or ordered_words(_PAREN.sub(' ', text))
    phrases = [Phrase(tuple(primary))] if primary else []
    for segment in _ALT_SPLIT.split(_PAREN.sub(' ', text))[1:]:
        if any(ch.isdigit() for ch in segment) or ':' in segment or re.search(r'\s-\s', segment):
            continue
        words = ordered_words(segment)
        if len(words) >= 2 and Phrase(tuple(words)) not in phrases:
            phrases.append(Phrase(tuple(words)))
    return phrases


def _transposed(a: str, b: str) -> bool:
    """One adjacent letter swap ("panle" / "panel"), a common typing error."""
    diff = [i for i, (x, y) in enumerate(zip(a, b)) if x != y]
    return len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]


def same_word(a: str, b: str, ratio: float) -> bool:
    if a == b:
        return True
    if len(a) == len(b) >= 5 and _transposed(a, b):
        return True
    if len(a) < 5 or len(b) < 5 or 2 * min(len(a), len(b)) / (len(a) + len(b)) < ratio:
        return False
    matcher = SequenceMatcher(None, a, b)
    return matcher.real_quick_ratio() >= ratio and matcher.quick_ratio() >= ratio and matcher.ratio() >= ratio


@lru_cache(maxsize=262144)
def _similar(a: str, b: str, ratio: float) -> bool:
    return len(a) >= 5 and len(b) >= 5 and same_word(a, b, ratio)


def compare(request: Phrase, candidate_tokens: frozenset[str], candidate_head: str | None,
            *, min_coverage: float, ratio: float) -> tuple[str | None, float]:
    """(EXACT | FUZZY | None, coverage of the request's product words)."""
    if not request.words or not candidate_tokens:
        return None, 0.0
    if request.tokens == candidate_tokens:
        return EXACT, 1.0
    head = request.head
    if head not in candidate_tokens and not any(_similar(head, other, ratio) for other in candidate_tokens):
        return None, 0.0
    covered = 0
    head_covered = True
    for word in request.words:
        if word in candidate_tokens or any(_similar(word, other, ratio) for other in candidate_tokens):
            covered += 1
    coverage = covered / len(request.words)
    if coverage < min_coverage or not head_covered:
        return None, coverage
    # A single-word request ("Pipe") only matches products of that kind, not "Pipe Bedding".
    if len(request.words) == 1 and candidate_head and not same_word(candidate_head, request.head, ratio)             and candidate_head not in _ALIAS_WORDS.get(request.head, ()):
        return None, coverage
    return FUZZY, round(coverage, 3)


def search_stems(phrase: Phrase, min_coverage: float) -> set[str]:
    """Substring terms one of which every matching product text must contain (SQL prefilter)."""
    missing_allowed = len(phrase.words) - math.ceil(min_coverage * len(phrase.words) - 1e-9)
    stems: set[str] = set()
    for word in sorted(phrase.words, key=len, reverse=True)[:missing_allowed + 1]:
        if word in _ALIAS_HEADS:
            stems.update(_ALIAS_HEADS[word])
        # A prefix stem lets misspelt endings ("floodlite", "cabel") reach the fuzzy word comparison.
        stems.add(word if len(word) <= 4 else word[:max(4, math.ceil(len(word) * 0.6))])
    return {stem for stem in stems if len(stem) >= 2}


# ---------------------------------------------------------------------------------------------
# Evidence records
# ---------------------------------------------------------------------------------------------

@dataclass
class Fragment:
    org_id: str
    source: str
    source_id: str | None
    text: str
    tokens: frozenset[str]
    head: str | None
    material_id: str | None = None
    category_id: str | None = None
    brands: frozenset[str] = frozenset()
    trade_id: str | None = None
    codes: frozenset[str] = frozenset()


def _fragment(org_id, source, source_id, text, **extra) -> Fragment | None:
    words = ordered_words(text)
    if not words:
        return None
    head_words = ordered_words(primary_phrase(text)) or words
    return Fragment(org_id, source, source_id, text.strip()[:300], frozenset(words), head_words[-1],
                    codes=code_tokens(text), **extra)


def _brand_set(*values) -> frozenset[str]:
    out = set()
    for value in values:
        if isinstance(value, (list, tuple, set, frozenset)):
            out |= _brand_set(*value)
        elif value:
            out.update(normalize_text(v) for v in re.split(r'[,;/|\n]', str(value)) if v.strip())
    return frozenset(out)


@dataclass
class Evidence:
    type: str
    org_id: str
    source: str
    text: str
    coverage: float | None = None
    source_id: str | None = None
    material_ids: set = field(default_factory=set)
    category_ids: set = field(default_factory=set)
    trade_ids: set = field(default_factory=set)
    brands: frozenset = frozenset()
    signals: dict = field(default_factory=dict)
    rank: int = 0


@dataclass
class ItemPlan:
    item: RFQItem
    material: Material | None
    main: str | None
    sub: str | None
    phrases: list[Phrase]
    normalized: str
    stage: int = 0
    matches: dict = field(default_factory=dict)       # org_id -> Evidence (qualified for the stage used)
    excluded: dict = field(default_factory=dict)      # org_id -> (status, reason)
    diagnostics: dict = field(default_factory=dict)
    explanation: str = ''
    description_brand: str | None = None    # registered brand leading the description ("ABB ...")


@dataclass
class Plan:
    rfq: RFQ
    items: list[ItemPlan]
    orgs: dict
    revision: int
    duration_ms: float = 0.0
    query_ms: float = 0.0
    city_issue: str | None = None


def delivery_city_issue(city: str | None, title: str | None, descriptions: list[str]) -> str | None:
    """Why the RFQ delivery city cannot be used as a location signal, or None when it can.

    The city is validated on its own, never against supplier data: a known Saudi city or
    region is always valid; a value that repeats the RFQ title or a line description, or that
    is made of the lines' product words, was entered in the wrong field. Unknown place names
    that share no product words are kept (they may be valid towns not in the alias list).
    """
    from app.modules.matching.service import CITY_ALIASES, NATIONWIDE_KEYWORDS, REGION_CITIES, _product_description
    raw = normalize_text(city)
    if not raw or raw in CITY_ALIASES or raw in REGION_CITIES or raw in NATIONWIDE_KEYWORDS:
        return None
    if raw in {normalize_text(t) for t in (title, *descriptions) if t}:
        return 'The delivery city repeats the RFQ title or a material description.'
    city_words = set(ordered_words(city))
    product_words = {w for d in descriptions for w in ordered_words(_product_description(d))}
    if city_words and len(city_words & product_words) * 2 >= len(city_words):
        return 'The delivery city contains product words from the RFQ materials, not a place name.'
    return None


# ---------------------------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------------------------

def _ilike_any(columns, stems):
    patterns = ['%' + s.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%' for s in sorted(stems)]
    return or_(*[column.ilike(p, escape='\\') for column in columns for p in patterns])


def _patterns(stems) -> list[str]:
    return ['%' + s.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%' for s in sorted(stems)]


_PG_IMPORTED_SQL = text(r"""
WITH hits AS (
    SELECT id, org_id, mapping_status, raw_brands,
           md5(coalesce(raw_trade, '') || chr(10) || coalesce(raw_products, '')) AS list_hash,
           coalesce(raw_trade, '') || ';' || coalesce(raw_products, '') AS list_text
    FROM imported_supplier_trades
    WHERE {filter}
), shared AS (
    SELECT list_hash, count(DISTINCT org_id) AS suppliers FROM hits GROUP BY list_hash
), own AS (
    SELECT h.id, h.org_id, h.mapping_status, h.raw_brands, NULL::text AS list_hash, f.fragment
    FROM hits h JOIN shared s USING (list_hash)
    CROSS JOIN LATERAL (SELECT DISTINCT btrim(x) AS fragment
                        FROM regexp_split_to_table(h.list_text, '[;\n|]+') x) f
    WHERE s.suppliers <= :shared_max AND h.mapping_status <> 'unreviewed' AND f.fragment ILIKE ANY(:patterns)
), template_text AS (
    SELECT DISTINCT ON (h.list_hash) h.list_hash, h.list_text
    FROM hits h JOIN shared s USING (list_hash) WHERE s.suppliers > :shared_max
), template_fragments AS (
    SELECT NULL::varchar AS id, NULL::varchar AS org_id, NULL::varchar AS mapping_status, NULL::text AS raw_brands,
           t.list_hash, f.fragment
    FROM template_text t
    CROSS JOIN LATERAL (SELECT DISTINCT btrim(x) AS fragment
                        FROM regexp_split_to_table(t.list_text, '[;\n|]+') x) f
    WHERE f.fragment ILIKE ANY(:patterns)
)
SELECT * FROM own UNION ALL SELECT * FROM template_fragments
""")


def _imported_fragments(db, stems: set[str], shared_max: int):
    """Imported product list fragments that contain a search stem.

    Returns (own fragments, {list key: template fragments}, members(keys) -> {key: suppliers}).
    Supplier-specific lists become product evidence. A list repeated verbatim for more than
    ``shared_max`` suppliers is a category template: its fragments are returned once and its
    member suppliers are fetched only for templates that actually mention a requested product.
    PostgreSQL splits and filters the lists server-side, so template text is never transferred
    per supplier.
    """
    own: list[Fragment] = []
    templates: dict[str, list[Fragment]] = {}
    condition = _ilike_any([ImportedSupplierTrade.raw_trade, ImportedSupplierTrade.raw_products], stems)
    if db.bind.dialect.name == 'postgresql':
        compiled = str(condition.compile(dialect=db.bind.dialect, compile_kwargs={'literal_binds': True})).replace('%%', '%')
        sql = text(_PG_IMPORTED_SQL.text.replace('{filter}', compiled.replace(':', '\\:')))
        for row in db.execute(sql, {'shared_max': shared_max, 'patterns': _patterns(stems)}).all():
            if row.list_hash is None:
                if f := _fragment(row.org_id, 'imported_product', row.id, row.fragment,
                                  brands=_brand_set(row.raw_brands), trade_id=row.id):
                    own.append(f)
            elif f := _fragment('', 'imported_product', None, row.fragment):
                templates.setdefault(row.list_hash, []).append(f)

        def members(keys) -> dict[str, set[str]]:
            out: dict[str, set[str]] = defaultdict(set)
            if keys:
                list_hash = func.md5(func.coalesce(ImportedSupplierTrade.raw_trade, '') + func.chr(10)
                                     + func.coalesce(ImportedSupplierTrade.raw_products, ''))
                for key, oid in db.execute(select(list_hash, ImportedSupplierTrade.org_id).distinct()
                                           .where(condition, list_hash.in_(sorted(keys)))).all():
                    out[key].add(oid)
            return out
        return own, templates, members
    rows = db.execute(select(
        ImportedSupplierTrade.id, ImportedSupplierTrade.org_id, ImportedSupplierTrade.raw_trade,
        ImportedSupplierTrade.raw_products, ImportedSupplierTrade.raw_brands, ImportedSupplierTrade.mapping_status,
    ).where(condition)).all()
    by_text: dict[str, list] = defaultdict(list)
    for row in rows:
        by_text[f'{row.raw_trade or ""}\n{row.raw_products or ""}'].append(row)
    lowered = [s.casefold() for s in stems]
    template_orgs: dict[str, set[str]] = {}
    for list_text, group in by_text.items():
        orgs = {row.org_id for row in group}
        parts = list(dict.fromkeys(p.strip() for p in _FRAGMENT_SPLIT.split(list_text)
                                   if p.strip() and any(s in p.casefold() for s in lowered)))
        if len(orgs) > shared_max:
            templates[list_text] = [f for p in parts if (f := _fragment('', 'imported_product', None, p))]
            template_orgs[list_text] = orgs
            continue
        for row in group:
            if row.mapping_status == 'unreviewed':
                continue
            for part in parts:
                if f := _fragment(row.org_id, 'imported_product', row.id, part,
                                  brands=_brand_set(row.raw_brands), trade_id=row.id):
                    own.append(f)
    return own, templates, lambda keys: {key: template_orgs[key] for key in keys}


_PG_CONTEXT_SQL = text("""
SELECT c.org_id,
       count(*) AS total,
       count(*) FILTER (WHERE c.confirmed AND c.eligibility_status = 'enabled' AND c.accepts_rfqs) AS approved,
       bool_or(c.eligibility_status = 'rejected') AS rejected,
       array_remove(array_agg(DISTINCT nullif(btrim(c.city), ''))
           FILTER (WHERE c.confirmed AND c.eligibility_status = 'enabled' AND c.accepts_rfqs), NULL) AS cities,
       string_agg(DISTINCT c.brands::text, '|')
           FILTER (WHERE c.confirmed AND c.eligibility_status = 'enabled' AND c.accepts_rfqs
                   AND c.brands::text NOT IN ('[]', 'null')) AS brands,
       string_agg(DISTINCT c.qualifications::text, '|')
           FILTER (WHERE c.confirmed AND c.eligibility_status = 'enabled' AND c.accepts_rfqs
                   AND c.qualifications::text NOT IN ('[]', 'null')) AS qualifications,
       (SELECT string_agg(b.name, '|') FROM supplier_brand_partners p JOIN brands b ON b.id = p.brand_id
        WHERE p.org_id = c.org_id) AS partner_brands
FROM supplier_capabilities c WHERE c.org_id = ANY(:ids) GROUP BY c.org_id
""")


def _json_values(raw: str | None) -> list[str]:
    import json
    out = []
    for part in (raw or '').split('|'):
        try:
            value = json.loads(part)
        except ValueError:
            continue
        out.extend(str(v) for v in (value if isinstance(value, list) else [value]) if v)
    return out


def _capability_context(db, org_ids: list[str]) -> dict:
    """Per supplier: capability approval, served cities, brands and qualifications (one aggregate query)."""
    from types import SimpleNamespace
    out: dict = {}
    if not org_ids:
        return out
    if db.bind.dialect.name == 'postgresql':
        for row in db.execute(_PG_CONTEXT_SQL, {'ids': list(org_ids)}).all():
            out[row.org_id] = SimpleNamespace(
                total=row.total, approved=row.approved, rejected=bool(row.rejected), cities=list(row.cities or []),
                brands=set(_brand_set(_json_values(row.brands), row.partner_brands)),
                qualifications={normalize_text(q) for q in _json_values(row.qualifications)})
        return out
    for start in range(0, len(org_ids), 900):
        for cap in db.execute(select(Capability.org_id, Capability.city, Capability.brands, Capability.qualifications,
                                     Capability.confirmed, Capability.eligibility_status, Capability.accepts_rfqs)
                              .where(Capability.org_id.in_(org_ids[start:start + 900]))).all():
            ctx = out.setdefault(cap.org_id, SimpleNamespace(total=0, approved=0, rejected=False, cities=[],
                                                             brands=set(), qualifications=set()))
            ctx.total += 1
            ctx.rejected = ctx.rejected or cap.eligibility_status == 'rejected'
            if _approved(cap):
                ctx.approved += 1
                if (cap.city or '').strip():
                    ctx.cities.append(cap.city.strip())
                ctx.brands |= _brand_set(cap.brands or [])
                ctx.qualifications |= {normalize_text(q) for q in (cap.qualifications or []) if q}
    for start in range(0, len(org_ids), 900):
        for oid, name in db.execute(select(SupplierBrandPartner.org_id, Brand.name).join(
                Brand, Brand.id == SupplierBrandPartner.brand_id).where(
                SupplierBrandPartner.org_id.in_(org_ids[start:start + 900]))).all():
            ctx = out.setdefault(oid, SimpleNamespace(total=0, approved=0, rejected=False, cities=[],
                                                      brands=set(), qualifications=set()))
            ctx.brands.add(normalize_text(name))
    return out


def _approved(cap) -> bool:
    return bool(cap.confirmed and cap.eligibility_status == 'enabled' and cap.accepts_rfqs)


def _country(value: str | None) -> str:
    key = normalize_text(value)
    return 'sa' if key in _SAUDI else key


def leading_brands(db, descriptions: list[str]) -> set[str]:
    """Registered brands (or approved brand aliases) that lead an RFQ description.

    "ABB Network Card" names the brand ABB and the product Network Card. Only a leading
    brand is recognised, so a brand that happens to equal a product word elsewhere in a
    description ("... Copper Cable") never removes that word.
    """
    from app.modules.supplier_catalog.service import normalize_brand
    candidates = set()
    for description in descriptions:
        words = normalize_brand(primary_phrase(description)).split()
        candidates.update(' '.join(words[:n]) for n in (1, 2, 3) if len(words) > n)
    if not candidates:
        return set()
    wanted = sorted(candidates)
    found = set(db.scalars(select(Brand.normalized_name).where(Brand.active.is_(True), Brand.normalized_name.in_(wanted))))
    found |= set(db.scalars(select(BrandAlias.normalized_alias).where(BrandAlias.normalized_alias.in_(wanted))))
    return found


def split_leading_brand(description: str, phrases: list[Phrase], brands: set[str]) -> tuple[str | None, list[Phrase]]:
    """(brand, phrases without the brand words) when the description starts with a registered brand."""
    from app.modules.supplier_catalog.service import normalize_brand
    if not brands or not phrases:
        return None, phrases
    words = normalize_brand(primary_phrase(description)).split()
    for n in (3, 2, 1):
        brand = ' '.join(words[:n])
        if len(words) > n and brand in brands:
            brand_words = set(ordered_words(brand))
            primary = phrases[0]
            kept = tuple(w for w in primary.words if w not in brand_words)
            if not kept or primary.head in brand_words:
                return None, phrases
            return brand, [Phrase(kept), *phrases[1:]]
    return None, phrases


def _links_any(db, ids):
    """Capabilities linking any of ``ids`` (PostgreSQL: jsonb ?| on the GIN-indexed material_ids)."""
    ids = sorted(ids)
    if db.bind.dialect.name == 'postgresql':
        from sqlalchemy.dialects.postgresql import JSONB, array
        from sqlalchemy import cast
        return cast(Capability.material_ids, JSONB).has_any(array(ids))
    from sqlalchemy import literal
    values = func.json_each(Capability.material_ids).table_valued('value')
    return select(literal(1)).select_from(values).where(values.c.value.in_(ids)).exists()


def _wanted_names(entry) -> set[str] | None:
    from app.modules.matching.service import requested_brand
    wanted = requested_brand(entry.item)
    names = set(wanted[1]) if wanted else set()
    if entry.description_brand:
        names.add(entry.description_brand)
    return {normalize_text(n) for n in names if n} or None


def brand_equivalents(db, names: set[str]) -> dict[str, set[str]]:
    """Each requested brand name -> every registered spelling of the same brand (name and aliases)."""
    from app.modules.supplier_catalog.service import normalize_brand
    if not names:
        return {}
    keys = {normalize_brand(n): normalize_text(n) for n in names}
    brand_of: dict[str, str] = {}
    for bid, key in db.execute(select(Brand.id, Brand.normalized_name).where(Brand.normalized_name.in_(list(keys)))).all():
        brand_of[bid] = keys[key]
    for bid, key in db.execute(select(BrandAlias.brand_id, BrandAlias.normalized_alias)
                               .where(BrandAlias.normalized_alias.in_(list(keys)))).all():
        brand_of[bid] = keys[key]
    out: dict[str, set[str]] = defaultdict(set)
    if brand_of:
        for bid, name in db.execute(select(Brand.id, Brand.name).where(Brand.id.in_(list(brand_of)))).all():
            out[brand_of[bid]].add(normalize_text(name))
        for bid, alias in db.execute(select(BrandAlias.brand_id, BrandAlias.alias).where(BrandAlias.brand_id.in_(list(brand_of)))).all():
            out[brand_of[bid]].add(normalize_text(alias))
    return out


def _gather(db, stems: set[str], material_ids: set[str], shared_max: int, *, with_named: bool = True):
    """Supplier product evidence containing a search stem or linked to a requested material.

    One bounded query per source. Returns (supplier fragments, template lists, template members).
    """
    fragments: list[Fragment] = []
    template_lists: dict[str, list[Fragment]] = {}  # shared category lists: key -> matching fragments
    template_members = lambda keys: {}  # noqa: E731
    if stems:
        own, template_lists, template_members = _imported_fragments(db, stems, shared_max)
        fragments.extend(own)
        for oid, description in db.execute(select(Organization.id, Organization.description).where(
                Organization.is_supplier.is_(True), _ilike_any([Organization.description], stems))).all():
            for part in _PROFILE_SPLIT.split(re.sub(r'\btype\s*:[^;/\n]*', ' ', description or '', flags=re.I)):
                if f := _fragment(oid, 'company_profile', oid, part):
                    fragments.append(f)
        named = {mid for (mid,) in db.execute(select(Material.id).where(
            Material.active.is_(True), _ilike_any([Material.name_en], stems))).all()} if with_named else set()
    else:
        named = set()
    link_ids = material_ids | named
    product_filter = [_ilike_any([SupplierProduct.keywords, SupplierProduct.model], stems)] if stems else []
    if link_ids:
        product_filter.append(SupplierProduct.material_id.in_(link_ids))
    if product_filter:
        for row in db.execute(select(
            SupplierProduct.id, SupplierProduct.org_id, SupplierProduct.material_id, SupplierProduct.category_id,
            SupplierProduct.model, SupplierProduct.specification, Material.name_en, Brand.name.label('brand'),
        ).join(Material, Material.id == SupplierProduct.material_id).outerjoin(Brand, Brand.id == SupplierProduct.brand_id)
                .where(SupplierProduct.status == 'active', or_(*product_filter))).all():
            text = ' '.join(filter(None, (row.name_en, row.model)))
            if f := _fragment(row.org_id, 'supplier_product', row.id, text, material_id=row.material_id,
                              category_id=row.category_id, brands=_brand_set(row.brand)):
                fragments.append(f)
    price_filter = [_ilike_any([PriceBookItem.supplier_description, PriceBookItem.offered_description], stems)] if stems else []
    if link_ids:
        price_filter.append(PriceBookItem.material_id.in_(link_ids))
    if price_filter:
        names = {}
        rates = db.execute(select(
            PriceBookItem.id, PriceBookItem.org_id, PriceBookItem.material_id, PriceBookItem.subcategory_id,
            PriceBookItem.main_category_id, PriceBookItem.supplier_description, PriceBookItem.offered_description,
            PriceBookItem.brand,
        ).where(PriceBookItem.active.is_(True), or_(*price_filter))).all()
        rate_mids = {r.material_id for r in rates if r.material_id}
        if rate_mids:
            names = dict(db.execute(select(Material.id, Material.name_en).where(Material.id.in_(rate_mids))).all())
        for row in rates:
            for text in {row.supplier_description, row.offered_description, names.get(row.material_id)} - {None, ''}:
                if f := _fragment(row.org_id, 'price_book', row.id, text, material_id=row.material_id,
                                  category_id=row.subcategory_id or row.main_category_id, brands=_brand_set(row.brand)):
                    fragments.append(f)
    # Capability product wording: trade keywords entered for the supplier and keywords derived
    # from its own catalogue products. (Imported category templates live in imported product
    # lists and are handled above; imported capabilities carry no trade keywords.)
    if stems:
        for cap in db.execute(select(Capability.id, Capability.org_id, Capability.category_id, Capability.trade_keywords,
                                     Capability.auto_keywords, Capability.mapping_source, Capability.brands,
                                     Capability.confirmed, Capability.eligibility_status, Capability.accepts_rfqs)
                              .where(_ilike_any([Capability.trade_keywords, Capability.auto_keywords], stems))).all():
            # Unapproved capabilities still yield evidence so the supplier is reported as
            # pending approval (exclusion step) instead of silently disappearing.
            texts = [cap.auto_keywords or '', cap.trade_keywords or '']
            for part in {p.strip() for t in texts for p in _FRAGMENT_SPLIT.split(t) if p.strip()}:
                if f := _fragment(cap.org_id, 'capability_keywords', cap.id, part, category_id=cap.category_id,
                                  brands=_brand_set(cap.brands or [])):
                    fragments.append(f)
    # Capability material links: the supplier's own linked Material Master products. Selected in
    # SQL (GIN index on material_ids). Imported links are product evidence unless they are a
    # template: an identical multi-product link list copied to many suppliers, or a material
    # linked for nearly every imported holder of the category (blanket import).
    if link_ids:
        linked = db.execute(select(Capability.id, Capability.org_id, Capability.category_id, Capability.material_ids,
                                   Capability.brands, Capability.mapping_source)
                            .where(_links_any(db, link_ids))).all()
        wide = {c.category_id for c in linked if len(c.material_ids or []) >= CATEGORY_WIDE_MIN_LINKS}
        per_category = Counter()
        if wide:
            for cid, count in db.execute(select(Material.subcategory_id, func.count()).where(
                    Material.active.is_(True), Material.subcategory_id.in_(wide)).group_by(Material.subcategory_id)).all():
                per_category[cid] = count
        imported = [c for c in linked if c.mapping_source == 'admin_import']
        template_sets: set[tuple] = set()
        blanket: set[tuple[str, str]] = set()
        if imported:
            by_set: dict[tuple, set[str]] = defaultdict(set)
            by_material_: dict[tuple[str, str], set[str]] = defaultdict(set)
            for c in imported:
                by_set[(c.category_id, tuple(sorted(set(c.material_ids or []))))].add(c.org_id)
                for mid in set(c.material_ids or []) & link_ids:
                    by_material_[(c.category_id, mid)].add(c.org_id)
            template_sets = {key for key, orgs in by_set.items() if len(key[1]) >= 2 and len(orgs) > shared_max}
            crowded = {key[0] for key, orgs in by_material_.items() if len(orgs) > shared_max}
            if crowded:
                holders = dict(db.execute(select(Capability.category_id, func.count(func.distinct(Capability.org_id))).where(
                    Capability.category_id.in_(crowded), Capability.mapping_source == 'admin_import')
                    .group_by(Capability.category_id)).all())
                blanket = {key for key, orgs in by_material_.items()
                           if key[0] in crowded and len(orgs) >= CATEGORY_WIDE_SHARE * holders.get(key[0], 0)}
        link_rows = db.execute(select(Material.id, Material.name_en, Material.specs_template).where(Material.id.in_(link_ids))).all()
        link_names = {row.id: row.name_en for row in link_rows}
        # Brand stated in the linked Material Master product's specification template.
        link_brands = {row.id: _brand_set((row.specs_template or {}).get('Brand') or (row.specs_template or {}).get('brand'))
                       for row in link_rows if isinstance(row.specs_template, dict)}
        for cap in linked:
            if per_category[cap.category_id] and len(cap.material_ids) >= CATEGORY_WIDE_SHARE * per_category[cap.category_id]:
                continue  # every product of the category: a category capability, not product evidence
            if cap.mapping_source == 'admin_import' and (cap.category_id, tuple(sorted(set(cap.material_ids or [])))) in template_sets:
                continue  # identical imported list held by many suppliers: a category template
            for mid in set(cap.material_ids or []) & link_ids:
                if cap.mapping_source == 'admin_import' and (cap.category_id, mid) in blanket:
                    continue
                if f := _fragment(cap.org_id, 'capability_material', cap.id, link_names.get(mid, ''), material_id=mid,
                                  category_id=cap.category_id,
                                  brands=_brand_set(cap.brands or []) | link_brands.get(mid, frozenset())):
                    fragments.append(f)
    return fragments, template_lists, template_members


def evaluate(db, rfq: RFQ, *, diagnostics: bool = False) -> Plan:
    """Evaluate every active RFQ line. Read-only: nothing is written."""
    from app.modules.imports.bulk import normalize_discipline
    from app.modules.matching.service import _product_description, active_categories, city_covered_by, normalize_city, requested_brand

    started = time.perf_counter()
    settings = get_settings()
    min_cov, ratio = settings.matching_fuzzy_min_coverage, settings.matching_fuzzy_word_ratio
    shared_max = settings.matching_shared_list_max_suppliers
    categories = active_categories(db)
    children: dict[str, set[str]] = defaultdict(set)
    for cid, category in categories.items():
        if category.parent_id:
            children[category.parent_id].add(cid)

    rows = db.execute(
        select(RFQItem, Material).outerjoin(Material, Material.id == RFQItem.material_id)
        .where(RFQItem.rfq_id == rfq.id, RFQItem.is_active.is_(True))
        .order_by(RFQItem.line_number, RFQItem.created_at, RFQItem.id)
    ).all()
    items: list[ItemPlan] = []
    for item, material in rows:
        sub = item.subcategory_id or (material.subcategory_id if material else None)
        main = item.main_category_id or (material.main_category_id if material else None)
        if sub and not main and sub in categories:
            main = categories[sub].parent_id
        if material and not main and material.category_id in categories:
            leaf = categories[material.category_id]
            main, sub = (leaf.parent_id, leaf.id) if leaf.parent_id else (leaf.id, sub)
        clean = _product_description(item.description)
        discipline_values = [v for v in ((material.discipline if material else None), getattr(item, 'discipline', '')) if v]
        if any(not normalize_discipline(v) for v in discipline_values):
            # Unsupported discipline (category review pending): the line is not matched.
            entry = ItemPlan(item, material, None, None, [], '')
            entry.explanation = 'The line uses a discipline that is not supported yet (category review pending); it was not matched.'
            entry.diagnostics = {'blocked_discipline': True}
            items.append(entry)
            continue
        items.append(ItemPlan(item, material, main if main in categories else None, sub if sub in categories else None,
                              request_phrases(clean), ' '.join(ordered_words(clean))))
    plan = Plan(rfq, items, {}, int(rfq.revision or 0))
    plan.city_issue = delivery_city_issue(rfq.city, rfq.title, [e.item.description for e in items])
    if not items:
        return plan
    brands_found = leading_brands(db, [_product_description(e.item.description) for e in items if e.phrases])
    for entry in items:
        entry.description_brand, entry.phrases = split_leading_brand(
            _product_description(entry.item.description), entry.phrases, brands_found)

    stems = set()
    for entry in items:
        for phrase in entry.phrases:
            stems |= search_stems(phrase, min_cov)
    material_ids = {e.material.id for e in items if e.material}

    # --- Stage 1 evidence: one bounded query per source -------------------------------------
    q0 = time.perf_counter()
    fragments, template_lists, template_members = _gather(db, stems, material_ids, shared_max)
    plan.query_ms = (time.perf_counter() - q0) * 1000.0

    index: dict[str, list[Fragment]] = defaultdict(list)
    by_material: dict[str, list[Fragment]] = defaultdict(list)
    for f in fragments:
        for token in f.tokens:
            index[token].append(f)
        if f.material_id:
            by_material[f.material_id].append(f)
    vocabulary = list(index)
    near_cache: dict[str, list[str]] = {}

    def neighbours(word: str) -> list[str]:
        if word not in near_cache:
            near_cache[word] = [w for w in vocabulary if same_word(word, w, ratio)] if len(word) >= 5 else [word]
        return near_cache[word]

    def candidates(phrase: Phrase) -> list[Fragment]:
        seen, out = set(), []
        for word in neighbours(phrase.head):
            for f in index.get(word, ()):
                if id(f) not in seen:
                    seen.add(id(f))
                    out.append(f)
        return out

    # --- Head-noun pools for lines whose full wording no supplier uses ------------------------
    # A qualifier no supplier product of that kind contains ("ANC" in "ABB ANC Network Card")
    # can never be confirmed by supplier data. For such lines the products of the same kind are
    # loaded once (one bounded query per source) so the line can still find suppliers of the
    # product, labelled Fuzzy with the unconfirmed words recorded.
    def raw_hit(entry: ItemPlan) -> bool:
        if entry.material and by_material.get(entry.material.id):
            return True
        return any(compare(p, f.tokens, f.head, min_coverage=min_cov, ratio=ratio)[0]
                   for p in entry.phrases for f in candidates(p))

    relax_heads = {p.head for e in items if e.phrases and not e.diagnostics.get('blocked_discipline') and not raw_hit(e)
                   for p in e.phrases if len(p.words) > 1}
    head_pool: dict[str, list[Fragment]] = {}
    if relax_heads:
        q1 = time.perf_counter()
        head_stems = set().union(*(search_stems(Phrase((h,)), 1.0) for h in relax_heads))
        extra, _, _ = _gather(db, head_stems, set(), shared_max, with_named=False)
        seen_pool: set = set()
        for f in [*fragments, *extra]:
            key = (f.org_id, f.source, f.source_id, f.text)
            if key in seen_pool:
                continue
            seen_pool.add(key)
            for h in relax_heads:
                # Products naming the head word; compare() applies the single-word rule later
                # when nothing but the head remains of the relaxed request.
                if h in f.tokens or any(_similar(h, t, ratio) for t in f.tokens):
                    head_pool.setdefault(h, []).append(f)
        plan.query_ms += (time.perf_counter() - q1) * 1000.0

    # --- Supplier context for every organisation that can appear ---------------------------
    # Category templates that mention each requested product (computed once per line).
    template_text: dict[int, dict[str, str]] = {}
    by_line: dict[tuple, dict[str, str]] = {}
    shared_fragments: dict[str, tuple[Fragment, list[str]]] = {}  # fragment text -> (fragment, template lists)
    for key, frags in template_lists.items():
        for f in frags:
            shared_fragments.setdefault(f.text.casefold(), (f, []))[1].append(key)
    template_index: dict[str, list[str]] = defaultdict(list)
    for text_, (f, _) in shared_fragments.items():
        for token in f.tokens:
            template_index[token].append(text_)
    template_vocabulary = list(template_index)
    for position, entry in enumerate(items):
        if (key := _line_key(entry)) in by_line:
            template_text[position] = by_line[key]
            continue
        request_text = _product_description(entry.item.description)
        specs = _product_description(entry.item.specifications)
        found_lists: dict[str, str] = {}
        texts = {t for p in entry.phrases
                 for word in ([w for w in template_vocabulary if same_word(p.head, w, ratio)] if len(p.head) >= 5 else [p.head])
                 for t in template_index.get(word, ())}
        for text_ in texts:
            f, keys = shared_fragments[text_]
            if any(compare(p, f.tokens, f.head, min_coverage=min_cov, ratio=ratio)[0] for p in entry.phrases)                     and not technical_conflict(request_text, f.text, specs):
                for list_key in keys:
                    found_lists.setdefault(list_key, f.text)
        template_text[position] = by_line[key] = found_lists
    members = template_members({key for lists in template_text.values() for key in lists})
    candidate_orgs = {f.org_id for f in fragments} | {oid for orgs in members.values() for oid in orgs}
    candidate_orgs |= {f.org_id for pool in head_pool.values() for f in pool}
    sub_scope = {e.sub for e in items if e.sub}
    main_scope = {e.main for e in items if e.main}
    fallback_cats = sub_scope | main_scope | {c for m in main_scope for c in children.get(m, ())}
    cap_holders: dict[str, set[str]] = defaultdict(set)    # category -> orgs with an approved capability
    if fallback_cats:
        for cap in db.execute(select(Capability.org_id, Capability.category_id, Capability.confirmed,
                                     Capability.eligibility_status, Capability.accepts_rfqs)
                              .where(Capability.category_id.in_(fallback_cats))).all():
            if _approved(cap):
                cap_holders[cap.category_id].add(cap.org_id)
        for oid, cid in db.execute(select(SupplierProduct.org_id, SupplierProduct.category_id).where(
                SupplierProduct.status == 'active', SupplierProduct.category_id.in_(fallback_cats))).all():
            cap_holders[cid].add(oid)
        for oid, sub, main in db.execute(select(PriceBookItem.org_id, PriceBookItem.subcategory_id, PriceBookItem.main_category_id)
                                         .where(PriceBookItem.active.is_(True), or_(
                                             PriceBookItem.subcategory_id.in_(fallback_cats),
                                             PriceBookItem.main_category_id.in_(fallback_cats)))).all():
            for cid in (sub, main):
                if cid in fallback_cats:
                    cap_holders[cid].add(oid)
    for holders in cap_holders.values():
        candidate_orgs |= holders
    candidate_orgs.discard(rfq.buyer_org_id)
    org_rows: dict = {}
    ids = sorted(candidate_orgs)
    columns = (Organization.id, Organization.name, Organization.city, Organization.country, Organization.is_active,
               Organization.is_supplier, Organization.verified_status, Organization.profile_status, Organization.description)
    if db.bind.dialect.name == 'postgresql' and ids:
        from sqlalchemy.dialects.postgresql import ARRAY, VARCHAR
        from sqlalchemy import any_, bindparam
        id_array = bindparam('org_ids', ids, type_=ARRAY(VARCHAR))
        org_rows = {row.id: row for row in db.execute(select(*columns).where(Organization.id == any_(id_array))).all()}
    else:
        for start in range(0, len(ids), 900):
            for row in db.execute(select(*columns).where(Organization.id.in_(ids[start:start + 900]))).all():
                org_rows[row.id] = row
    context = _capability_context(db, ids)
    plan.orgs = org_rows
    # Approved service areas per supplier and category: coverage of one product line is never
    # borrowed from a capability for an unrelated category.
    cap_areas: dict[str, list[tuple[str, str]]] = defaultdict(list)
    # Brands per supplier and category: approved capability brands and brand partners associated
    # with that category. A partner brand without categories is not evidence for any product.
    cat_brands: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for start in range(0, len(ids), 900):
        chunk = ids[start:start + 900]
        for oid, cid, city, brands in db.execute(select(Capability.org_id, Capability.category_id, Capability.city,
                                                        Capability.brands).where(
                Capability.org_id.in_(chunk), Capability.confirmed.is_(True),
                Capability.eligibility_status == 'enabled', Capability.accepts_rfqs.is_(True))).all():
            cap_areas[oid].append((cid, (city or '').strip()))
            cat_brands[oid][cid] |= _brand_set(brands or [])
        for oid, cid, name in db.execute(select(SupplierBrandPartner.org_id, SupplierBrandCategory.category_id, Brand.name)
                                         .join(Brand, Brand.id == SupplierBrandPartner.brand_id)
                                         .join(SupplierBrandCategory, SupplierBrandCategory.partner_id == SupplierBrandPartner.id)
                                         .where(SupplierBrandPartner.org_id.in_(chunk))).all():
            cat_brands[oid][cid] |= _brand_set(name)
    equivalents = brand_equivalents(db, {n for e in items for n in (_wanted_names(e) or ())})

    # An invalid delivery city is flagged for correction and skipped as a signal; it never rejects.
    rfq_city = '' if plan.city_issue else normalize_city(rfq.city)
    rfq_country = _country(getattr(rfq, 'delivery_country', ''))
    required_quals = {normalize_text(q) for q in (rfq.required_qualifications or []) if q and q.strip()}

    def exclusion(oid: str) -> tuple[str, str] | None:
        org = org_rows.get(oid)
        if not org or not org.is_active or not org.is_supplier:
            return 'inactive', 'Supplier organization is inactive or not marked as supplier.'
        if org.profile_status == 'draft':
            return 'inactive', 'Supplier profile is still a draft and is not yet used for RFQ matching.'
        if org.verified_status in {'rejected', 'suspended'}:
            return org.verified_status, f'Supplier organization is {org.verified_status} and excluded from RFQ matching.'
        ctx = context.get(oid)
        if ctx and ctx.total and not ctx.approved:
            if ctx.rejected:
                return 'ineligible', 'Capability was rejected by administration.'
            return 'pending_approval', 'Capability pending administrative review/approval.'
        if required_quals and not required_quals <= (ctx.qualifications if ctx else set()):
            return 'ineligible', 'Missing required project qualifications.'
        return None

    exclusion_cache: dict[str, tuple[str, str] | None] = {}

    def excluded(oid: str):
        if oid not in exclusion_cache:
            exclusion_cache[oid] = exclusion(oid)
        return exclusion_cache[oid]

    location_cache: dict[tuple, str] = {}
    profile_cache: dict[str, set[str]] = {}

    def location(oid: str, categories: frozenset) -> str:
        key = (oid, categories)
        if key not in location_cache:
            location_cache[key] = _location(oid, categories)
        return location_cache[key]

    def profile_words(oid: str) -> set[str]:
        if oid not in profile_cache:
            org = org_rows.get(oid)
            profile_cache[oid] = set(ordered_words(org.description if org else ''))
        return profile_cache[oid]

    def _location(oid: str, categories: frozenset) -> str:
        org = org_rows.get(oid)
        if org and rfq_country == 'sa' and org.country and _country(org.country) not in {'sa', ''}:
            return 'country_conflict'
        if not rfq_city:
            return 'invalid_city' if plan.city_issue else 'not_specified'
        areas = cap_areas.get(oid, [])
        relevant = [city for cid, city in areas if cid in categories]
        # Capabilities for this line's categories decide; other capabilities only when none exists.
        cities = [c for c in relevant if c] if any(cid in categories for cid, _ in areas) else [c for _, c in areas if c]
        if any(city_covered_by(rfq_city, city)[0] for city in cities):
            return 'covered'
        if cities:
            return 'not_covered'
        # No service area declared: the supplier's own office in the delivery city counts.
        return 'covered' if org and normalize_city(org.city) == rfq_city else 'unknown'

    def brand_status(entry: ItemPlan, oid: str, ev: Evidence) -> tuple[str, str | None, bool]:
        wanted = requested_brand(entry.item)
        if not wanted and entry.description_brand:
            # Brand named in the description itself: a preference, never mandatory.
            wanted = (entry.description_brand, {entry.description_brand}, False)
        if not wanted:
            return 'not_requested', None, False
        text, names, mandatory = wanted
        names = {normalize_text(n) for n in names}
        names |= {alt for n in names for alt in equivalents.get(n, ())}   # approved brand aliases
        categories = {c for c in (*ev.category_ids, entry.sub, entry.main) if c}
        held = set(ev.brands) | {b for c in categories for b in cat_brands.get(oid, {}).get(c, ())}
        # Brand named in the supplier's own wording; Material Master names are not supplier data.
        own_text = ev.text if ev.source not in {'capability_material', 'supplier_product', 'capability'} else ''
        if names & held or any(set(ordered_words(n)) <= set(ordered_words(own_text)) for n in names if ordered_words(n)):
            return 'confirmed', text, mandatory
        return ('conflict' if held else 'unconfirmed'), text, mandatory

    def supporting(entry: ItemPlan, oid: str, ev: Evidence) -> None:
        loc = location(oid, frozenset({c for c in (*ev.category_ids, entry.sub, entry.main) if c}))
        brand, brand_text, mandatory = brand_status(entry, oid, ev)
        signals = ev.signals
        signals.update(location=loc, brand=brand)
        if brand_text:
            signals.update(brand_requested=brand_text, brand_mandatory=mandatory)
        if entry.sub and oid in cap_holders.get(entry.sub, ()):
            signals['subcategory'] = 'held'
            ev.rank += 5
        elif entry.main and any(oid in cap_holders.get(c, ()) for c in {entry.main} | children.get(entry.main, set())):
            signals['main_category'] = 'held'
            ev.rank += 3
        ev.rank += {'covered': 5, 'not_covered': -10, 'country_conflict': -15}.get(loc, 0)
        ev.rank += {'confirmed': 5, 'conflict': -5}.get(brand, 0)

    near_miss: dict[int, dict[str, str]] = {}

    first_of: dict[tuple, ItemPlan] = {}
    for position, entry in enumerate(items):
        # Identical lines (same wording, specification, category, material and brand) are
        # evaluated once; every line still gets its own saved result.
        if (line := _line_key(entry)) in first_of:
            continue
        first_of[line] = entry
        if entry.diagnostics.get('blocked_discipline'):
            continue
        item = entry.item
        request_text = _product_description(item.description)
        specs = _product_description(item.specifications)
        found: dict[str, Evidence] = {}
        conflicts: dict[str, str] = {}
        misses: dict[str, str] = {}
        request_codes = code_tokens(request_text)
        code_hits: dict[int, int] = {}

        def consider(f: Fragment, kind: str, coverage: float, target: dict | None = None):
            target = found if target is None else target
            current = target.get(f.org_id)
            # Same wording first, then coverage, then agreeing technical codes, then source.
            key = (0 if kind == EXACT else 1, -coverage, -len(request_codes & f.codes), SOURCE_PRIORITY[f.source])
            if current and (0 if current.type == EXACT else 1, -(current.coverage or 0), -code_hits.get(id(current), 0),
                            SOURCE_PRIORITY[current.source]) <= key:
                if current.type == kind and current.source == f.source:
                    _collect(current, f)
                return
            ev = Evidence(kind, f.org_id, f.source, f.text, coverage, f.source_id, brands=f.brands)
            code_hits[id(ev)] = len(request_codes & f.codes)
            _collect(ev, f)
            target[f.org_id] = ev

        if entry.material:
            for f in by_material.get(entry.material.id, ()):
                if not technical_conflict(request_text, f.text, specs):
                    consider(f, EXACT, 1.0)
        for phrase in entry.phrases:
            for f in candidates(phrase):
                kind, coverage = compare(phrase, f.tokens, f.head, min_coverage=min_cov, ratio=ratio)
                if kind == EXACT and (not request_codes <= f.codes or literal_words(request_text) != literal_words(f.text)):
                    # Same product only through an approved alias, or the requested size/rating/code
                    # is not stated: a fuzzy product match, never "exact".
                    kind = FUZZY
                if not kind:
                    if coverage >= 0.5 and f.org_id not in misses:
                        misses[f.org_id] = f.text
                    continue
                if conflict := technical_conflict(request_text, f.text, specs):
                    conflicts.setdefault(f.org_id, f'{f.text} ({conflict})')
                    continue
                consider(f, kind, coverage)
        hits = {oid: text_ for key, text_ in template_text[position].items() for oid in members.get(key, ())}
        near_miss[position] = misses

        def qualify(evidence: dict[str, Evidence]) -> dict[str, Evidence]:
            out: dict[str, Evidence] = {}
            for oid, ev in evidence.items():
                if oid == rfq.buyer_org_id:
                    continue
                if reason := excluded(oid):
                    entry.excluded[oid] = reason
                    continue
                ev.rank = 100 if ev.type == EXACT else 60 + int(30 * (ev.coverage or 0))
                ev.rank += 5 if ev.source in {'supplier_product', 'price_book', 'capability_material', 'capability_keywords'} else 0
                supporting(entry, oid, ev)
                if ev.signals.get('brand') == 'conflict' and ev.signals.get('brand_mandatory'):
                    entry.excluded[oid] = ('brand_mismatch', 'Mandatory brand not confirmed in supplier product data for: '
                                           f"{entry.item.description} (mandatory brand: {ev.signals.get('brand_requested')}); the supplier lists other brands.")
                    continue
                out[oid] = ev
            return out

        qualified = qualify(found)
        unconfirmed: set[str] = set()
        if not qualified:
            # Words no supplier product of this kind contains are not required (see head_pool).
            relaxed_found: dict[str, Evidence] = {}
            for phrase in entry.phrases:
                pool = head_pool.get(phrase.head, ())
                if len(phrase.words) < 2 or not pool:
                    continue
                vocabulary_ = {t for f in pool for t in f.tokens}
                keep = [w for w in phrase.words[:-1]
                        if w in vocabulary_ or any(_similar(w, v, ratio) for v in vocabulary_)]
                dropped = [w for w in phrase.words[:-1] if w not in keep]
                # A lone generic noun ("Cable") is too broad; a specific product identity
                # (an approved alias such as NIC) or a remaining qualifier is required.
                if not dropped or (not keep and phrase.head not in _ALIAS_HEADS):
                    continue
                relaxed = Phrase(tuple(keep + [phrase.head]))
                for f in pool:
                    kind, coverage = compare(relaxed, f.tokens, f.head, min_coverage=min_cov, ratio=ratio)
                    if not kind:
                        continue
                    if conflict := technical_conflict(request_text, f.text, specs):
                        conflicts.setdefault(f.org_id, f'{f.text} ({conflict})')
                        continue
                    consider(f, FUZZY, round(coverage * len(relaxed.words) / len(phrase.words), 3), relaxed_found)
                unconfirmed |= set(dropped)
            if relaxed_found:
                terms = ', '.join(sorted(unconfirmed))
                for ev in relaxed_found.values():
                    ev.signals['unconfirmed_terms'] = terms
                qualified = qualify(relaxed_found)
        entry.diagnostics = {
            'exact_product_matches': sum(1 for e in qualified.values() if e.type == EXACT),
            'fuzzy_product_matches': sum(1 for e in qualified.values() if e.type == FUZZY),
            'technical_conflicts': len(conflicts),
            'category_template_mentions': len(hits),
            'excluded': dict(Counter(status for status, _ in entry.excluded.values())),
        }
        if entry.description_brand:
            entry.diagnostics['description_brand'] = entry.description_brand
        if unconfirmed:
            entry.diagnostics['unconfirmed_terms'] = sorted(unconfirmed)
        if conflicts:
            entry.diagnostics['technical_conflict_examples'] = list(conflicts.values())[:5]
        if qualified:
            entry.stage, entry.matches = 1, qualified
            entry.explanation = (f'{len(qualified)} supplier(s) list this product. '
                                 'Category fallback was not used for this line.')
            if unconfirmed and any(ev.signals.get('unconfirmed_terms') for ev in qualified.values()):
                entry.explanation = (f'{len(qualified)} supplier(s) list this kind of product. No supplier product data '
                                     f'contains "{", ".join(sorted(unconfirmed))}"; confirm it in the quotation. '
                                     'Category fallback was not used for this line.')
            continue

        # --- Stages 2 and 3: category fallback, only when no product match exists -------------
        for stage, kind, scope in ((2, SUB, {entry.sub} if entry.sub else set()),
                                   (3, MAIN, ({entry.main} | children.get(entry.main, set())) if entry.main else set())):
            holders = {oid for cid in scope for oid in cap_holders.get(cid, ())} - {rfq.buyer_org_id}
            entry.diagnostics[f'{kind}_candidates'] = len(holders)
            fallback = {}
            for oid in holders:
                if reason := excluded(oid):
                    entry.excluded.setdefault(oid, reason)
                    continue
                cid = next((c for c in sorted(scope) if oid in cap_holders.get(c, ())), None)
                label = categories[cid].name_en if cid in categories else ''
                ev = Evidence(kind, oid, 'capability', label, None, cid, category_ids={cid} if cid else set())
                ev.rank = 40 if kind == SUB else 20
                if oid in near_miss[position]:
                    ev.signals['related_product'] = near_miss[position][oid]
                    ev.rank += 15
                if oid in hits:
                    ev.signals['category_list_mentions'] = hits[oid]
                    ev.rank += 8
                common = sorted(profile_words(oid) & {w for p in entry.phrases for w in p.words})
                if common:
                    ev.signals['profile_mentions'] = ', '.join(common)
                    ev.rank += 6
                supporting(entry, oid, ev)
                if ev.signals.get('brand') == 'conflict' and ev.signals.get('brand_mandatory'):
                    entry.excluded[oid] = ('brand_mismatch', 'Mandatory brand not confirmed in supplier product data for: '
                                           f"{entry.item.description} (mandatory brand: {ev.signals.get('brand_requested')}); the supplier lists other brands.")
                    continue
                fallback[oid] = ev
            if fallback:
                entry.stage, entry.matches = stage, fallback
                where = taxonomy_name(categories, entry.sub if kind == SUB else entry.main)
                entry.explanation = (f'No supplier lists this product. {len(fallback)} supplier(s) hold the '
                                     f'{"subcategory" if kind == SUB else "main category"} {where}. {FALLBACK_NOTICE}')
                break
        if not entry.matches:
            entry.explanation = no_match_explanation(entry, categories)
        if diagnostics:
            for kind, scope in ((SUB, {entry.sub} if entry.sub else set()),
                                (MAIN, ({entry.main} | children.get(entry.main, set())) if entry.main else set())):
                entry.diagnostics.setdefault(f'{kind}_candidates',
                                             len({o for c in scope for o in cap_holders.get(c, ())} - {rfq.buyer_org_id}))
    for entry in items:
        source = first_of[_line_key(entry)]
        if source is not entry:
            entry.stage, entry.matches, entry.excluded = source.stage, source.matches, source.excluded
            entry.diagnostics, entry.explanation = dict(source.diagnostics), source.explanation
    if diagnostics:
        for entry in items:
            if entry.stage == 1:
                for kind, scope in ((SUB, {entry.sub} if entry.sub else set()),
                                    (MAIN, ({entry.main} | children.get(entry.main, set())) if entry.main else set())):
                    entry.diagnostics[f'{kind}_candidates'] = len(
                        {o for c in scope for o in cap_holders.get(c, ())} - {rfq.buyer_org_id})
    plan.duration_ms = (time.perf_counter() - started) * 1000.0
    return plan


def _line_key(entry: ItemPlan) -> tuple:
    item = entry.item
    return (normalize_text(item.description), normalize_text(item.specifications), entry.main, entry.sub,
            item.material_id, normalize_text(getattr(item, 'required_brand', '') or ''))


def _collect(ev: Evidence, f: Fragment) -> None:
    if f.material_id:
        ev.material_ids.add(f.material_id)
    if f.category_id:
        ev.category_ids.add(f.category_id)
    if f.trade_id:
        ev.trade_ids.add(f.trade_id)


def taxonomy_name(categories: dict, cid: str | None) -> str:
    if not cid or cid not in categories:
        return 'not specified'
    category = categories[cid]
    name = ' '.join((category.name_en or '').split())
    parent = categories.get(category.parent_id) if category.parent_id else None
    return f"{' '.join((parent.name_en or '').split())} / {name}" if parent else name


def no_match_explanation(entry: ItemPlan, categories: dict) -> str:
    parts = [f'No supplier lists "{entry.item.description[:120]}" in its own product data']
    if entry.sub:
        parts.append(f'no eligible supplier holds the subcategory {taxonomy_name(categories, entry.sub)}')
    if entry.main:
        parts.append(f'or the main category {taxonomy_name(categories, entry.main)}')
    if not entry.sub and not entry.main:
        parts.append('and the line has no category, so no category fallback was possible')
    excluded = Counter(status for status, _ in entry.excluded.values())
    text = '; '.join(parts[:2]) + (' ' + parts[2] if len(parts) > 2 else '') + '.'
    if excluded:
        text += ' Excluded suppliers: ' + ', '.join(f'{n} {s.replace("_", " ")}' for s, n in sorted(excluded.items())) + '.'
    return text


# ---------------------------------------------------------------------------------------------
# Supplier aggregation
# ---------------------------------------------------------------------------------------------

def supplier_results(plan: Plan) -> dict[str, dict]:
    """One entry per supplier organisation, deduplicated, with every RFQ line it covers."""
    out: dict[str, dict] = {}
    total = len(plan.items)
    for entry in plan.items:
        for oid, ev in entry.matches.items():
            row = out.setdefault(oid, {'product': {}, 'fallback': {}, 'excluded': {}})
            (row['product'] if ev.type in PRODUCT_TYPES else row['fallback'])[entry.item.id] = ev
        for oid, reason in entry.excluded.items():
            out.setdefault(oid, {'product': {}, 'fallback': {}, 'excluded': {}})['excluded'][entry.item.id] = reason
    for oid, row in out.items():
        if row['product']:
            row['status'] = 'eligible' if len(row['product']) == total else 'partial'
        elif row['fallback']:
            row['status'] = POTENTIAL_STATUS
        else:
            statuses = Counter(status for status, _ in row['excluded'].values())
            row['status'] = statuses.most_common(1)[0][0]
        evidences = list(row['product'].values()) or list(row['fallback'].values())
        # 0-100 display score; ranks reach MAX_RANK (exact product, own data, category held,
        # city covered, brand confirmed), so scaling keeps supporting signals distinguishable.
        row['score'] = max(0, min(100, round(100 * sum(e.rank for e in evidences) / len(evidences) / MAX_RANK))) if evidences else 0
    return out


def plan_summary(plan: Plan) -> dict:
    results = supplier_results(plan)
    statuses = Counter(row['status'] for row in results.values())
    return {
        'items': len(plan.items),
        'product_match_suppliers': statuses.get('eligible', 0) + statuses.get('partial', 0),
        'potential_suppliers': statuses.get(POTENTIAL_STATUS, 0),
        'excluded_suppliers': sum(n for s, n in statuses.items() if s not in {'eligible', 'partial', POTENTIAL_STATUS}),
        'excluded_by_status': {s: n for s, n in statuses.items() if s not in {'eligible', 'partial', POTENTIAL_STATUS}},
        'delivery_city_issue': plan.city_issue,
        'items_by_stage': dict(Counter({1: 'product', 2: 'subcategory', 3: 'main_category', 0: 'no_match'}[e.stage] for e in plan.items)),
        'matching_ms': round(plan.duration_ms, 1),
        'evidence_query_ms': round(plan.query_ms, 1),
    }


def item_report(plan: Plan) -> list[dict]:
    """Per-line diagnostics (admin and repair tooling)."""
    return [{
        'item_id': e.item.id,
        'line_number': e.item.line_number,
        'description': e.item.description,
        'normalized_search_description': e.normalized,
        'search_phrases': [' '.join(p.words) for p in e.phrases],
        'material_id': e.item.material_id,
        'material_name': e.material.name_en if e.material else None,
        'discipline': e.item.discipline or None,
        'main_category_id': e.main,
        'subcategory_id': e.sub,
        'stage': e.stage,
        'stage_label': {1: 'product', 2: 'subcategory fallback', 3: 'main category fallback', 0: 'no match'}[e.stage],
        'final_results': len(e.matches),
        'explanation': e.explanation,
        **e.diagnostics,
    } for e in plan.items]


# ---------------------------------------------------------------------------------------------
# Persistence, invitations and notifications
# ---------------------------------------------------------------------------------------------

def _reasons(plan: Plan, row: dict, categories: dict, previous: list | None) -> list[str]:
    from app.modules.matching.service import LEVEL_ALIAS, LEVEL_EXACT, LEVEL_FAMILY, LEVEL_MAIN, LEVEL_MARKER, LEVEL_SUB
    by_id = {e.item.id: e for e in plan.items}
    marker = {EXACT: LEVEL_MARKER[LEVEL_EXACT], FUZZY: LEVEL_MARKER[LEVEL_FAMILY],
              SUB: LEVEL_MARKER[LEVEL_SUB], MAIN: LEVEL_MARKER[LEVEL_MAIN]}
    del LEVEL_ALIAS
    status = row['status']
    if status in {'eligible', 'partial', POTENTIAL_STATUS}:
        covered = row['product'] or row['fallback']
        reasons = ['active supplier company',
                   'Product match on supplier product data' if row['product'] else FALLBACK_NOTICE,
                   f'coverage:{len(row["product"])}/{len(plan.items)}']
        for iid, ev in sorted(covered.items(), key=lambda kv: by_id[kv[0]].item.line_number or 0):
            entry = by_id[iid]
            reasons += [f'item:{iid}', f'{marker[ev.type]}{iid}',
                        f'taxonomy:{iid}={entry.main or ""}/{entry.sub or ""}']
            detail = f' — {SOURCE_LABELS.get(ev.source, ev.source)}: {ev.text}' if ev.text else ''
            reasons.append(f'{MATCH_LABELS[ev.type]}: {entry.item.description}{detail}.')
            if ev.signals.get('unconfirmed_terms'):
                reasons.append(f'Not found in any supplier product data: {ev.signals["unconfirmed_terms"]} '
                               f'({entry.item.description}); confirm in the quotation.')
        brands = [(ev.signals.get('brand_requested'), ev.signals.get('brand')) for ev in covered.values()
                  if ev.signals.get('brand_requested')]
        if brands and all(status == 'confirmed' for _, status in brands):
            reasons.append('Brand requirement matches approved saved product data: '
                           + ', '.join(sorted({b for b, _ in brands})) + '. Availability and brand authorization require quotation confirmation.')
        elif brands:
            reasons.append('Brand compliance is unverified: ' + ', '.join(sorted({b for b, _ in brands}))
                           + '; requested brands must be confirmed in the supplier quotation.')
        if row['product']:
            reasons.append('Product evidence does not confirm technical compliance; confirm in the quotation')
    else:
        first = next(iter(row['excluded'].values()))
        reasons = [first[1]]
    if previous and BUYER_APPROVED_FALLBACK in previous:
        reasons.append(BUYER_APPROVED_FALLBACK)
    return reasons


def apply(db, plan: Plan, actor: User | None = None, *, invite: bool = True) -> dict:
    """Persist the plan once for this RFQ revision; queue invitations for product matches only.

    ``invite=False`` (administrative repair) records results without creating, cancelling
    or notifying any invitation.
    """
    from app.modules.matching.service import _dialect_insert, active_categories, supersede_invitations
    from app.security import audit

    write_started = time.perf_counter()
    rfq = plan.rfq
    categories = active_categories(db)
    results = supplier_results(plan)
    now = datetime.now(timezone.utc)
    existing = {m.supplier_org_id: m for m in db.scalars(select(RFQMatch).where(RFQMatch.rfq_id == rfq.id))}
    invited_orgs = set(db.scalars(select(Invitation.supplier_org_id).where(Invitation.rfq_id == rfq.id)))

    # Per-line evidence: rewritten for this revision.
    db.execute(delete(RFQItemMatch).where(RFQItemMatch.rfq_id == rfq.id))
    item_rows = []
    for entry in plan.items:
        for oid, ev in entry.matches.items():
            item_rows.append({
                'id': str(uuid4()), 'created_at': now, 'rfq_id': rfq.id, 'rfq_item_id': entry.item.id,
                'supplier_org_id': oid, 'rfq_revision': plan.revision, 'stage': STAGE_OF[ev.type],
                'match_type': ev.type, 'evidence_source': ev.source, 'evidence_id': ev.source_id,
                'evidence_text': ev.text[:1000], 'coverage': ev.coverage, 'rank_score': ev.rank,
                'category_id': next(iter(ev.category_ids), None) if ev.category_ids else None,
                'signals': {**ev.signals, 'material_ids': sorted(ev.material_ids), 'trade_ids': sorted(ev.trade_ids)},
            })
    for start in range(0, len(item_rows), WRITE_CHUNK):
        db.execute(RFQItemMatch.__table__.insert(), item_rows[start:start + WRITE_CHUNK])

    # Supplier rows (deduplicated by organisation).
    match_rows = []
    for oid, row in results.items():
        prev = existing.get(oid)
        if prev and prev.status in {'eligible', 'partial'} and row['status'] not in {'eligible', 'partial'}:
            audit(db, actor, 'rfq.match_eligibility_corrected', rfq.buyer_org_id, prev.id,
                  previous_status=prev.status, status=row['status'], supplier_org_id=oid,
                  historical_invitation_preserved=True)
        match_rows.append({
            'id': prev.id if prev else str(uuid4()), 'created_at': prev.created_at if prev else now,
            'rfq_id': rfq.id, 'supplier_org_id': oid, 'score': row['score'],
            'reasons': _reasons(plan, row, categories, prev.reasons if prev else None),
            'status': row['status'], 'rfq_revision': plan.revision,
        })
    for start in range(0, len(match_rows), WRITE_CHUNK):
        chunk = match_rows[start:start + WRITE_CHUNK]
        stmt = _dialect_insert(db, RFQMatch).values(chunk)
        db.execute(stmt.on_conflict_do_update(
            index_elements=['rfq_id', 'supplier_org_id'],
            set_={'score': stmt.excluded.score, 'reasons': stmt.excluded.reasons,
                  'status': stmt.excluded.status, 'rfq_revision': stmt.excluded.rfq_revision}))
    # Earlier candidates no longer supported by any evidence: kept only where an invitation exists.
    stale = [m for oid, m in existing.items() if oid not in results]
    removed = 0
    for match in stale:
        if match.status in {'eligible', 'partial'}:
            audit(db, actor, 'rfq.match_eligibility_corrected', rfq.buyer_org_id, match.id,
                  previous_status=match.status, status='not_matched', supplier_org_id=match.supplier_org_id,
                  historical_invitation_preserved=match.supplier_org_id in invited_orgs)
        if match.supplier_org_id in invited_orgs:
            match.status, match.rfq_revision = 'not_matched', plan.revision
            match.reasons = ['No product or category evidence after re-evaluation.']
        else:
            db.delete(match)
            removed += 1
    db.flush()
    for obj in list(db.identity_map.values()):
        if isinstance(obj, RFQMatch) and obj.rfq_id == rfq.id:
            db.expire(obj)

    summary = {
        **plan_summary(plan), 'eligible_suppliers': sum(1 for r in results.values() if r['status'] in {'eligible', 'partial'}),
        'evaluated_suppliers': len(results), 'ineligible_suppliers': sum(
            1 for r in results.values() if r['status'] not in {'eligible', 'partial', POTENTIAL_STATUS}),
        'stale_candidates_removed': removed, 'new_invitations': 0, 'invitations': [],
        'quotation_jobs_queued': 0, 'notification_jobs_queued': 0, 'superseded_invitations': 0,
        'rejection_counts': {}, 'candidate_query_ms': round(plan.query_ms, 2),
    }
    summary['rejection_counts'] = dict(summary['excluded_by_status'])
    if invite:
        summary.update(_invite(db, plan, results, actor, now, supersede_invitations))
    summary['db_write_ms'] = round((time.perf_counter() - write_started) * 1000.0, 2)
    return summary


def invitation_evidence(plan: Plan, row: dict, kinds=PRODUCT_TYPES) -> dict:
    """Per line evidence in the shape used by product-specific contact routing."""
    out = {}
    for iid, ev in {**row['fallback'], **row['product']}.items():
        if ev.type not in kinds:
            continue
        out[iid] = {'material_ids': sorted(ev.material_ids), 'category_ids': sorted(ev.category_ids),
                    'match_type': ev.type, 'evidence': ev.text[:200]}
        if ev.trade_ids:
            out[iid]['trade_ids'] = sorted(ev.trade_ids)
    return out


def _invite(db, plan: Plan, results: dict, actor, now, supersede_invitations) -> dict:
    """Idempotent invitations for product matches; category fallback suppliers are never invited here."""
    from app.modules.matching.service import _dialect_insert
    rfq = plan.rfq
    invitable = {oid: row for oid, row in results.items() if row['status'] in {'eligible', 'partial'}}
    existing = {inv.supplier_org_id: inv for inv in db.scalars(select(Invitation).where(Invitation.rfq_id == rfq.id))}
    approved_fallback = {m.supplier_org_id for m in db.scalars(select(RFQMatch).where(
        RFQMatch.rfq_id == rfq.id, RFQMatch.status == POTENTIAL_STATUS)) if BUYER_APPROVED_FALLBACK in (m.reasons or [])}
    no_longer = {
        oid: (results.get(oid, {}).get('status') or 'not_matched') + ': supplier no longer has product evidence for the RFQ'
        for oid, inv in existing.items()
        if oid not in invitable and oid not in approved_fallback and inv.status in {'invited', 'accepted'}
    }
    superseded = supersede_invitations(db, rfq, no_longer) if no_longer else 0
    reinstated = []
    for oid, row in invitable.items():
        inv = existing.get(oid)
        if not inv:
            continue
        items = sorted(row['product'])
        if inv.status in {'invited', 'accepted'}:
            inv.matched_item_ids, inv.match_evidence, inv.rfq_revision = items, invitation_evidence(plan, row), plan.revision
        elif inv.status == 'cancelled':
            inv.status, inv.cancelled_at, inv.cancellation_reason = 'invited', None, None
            inv.matched_item_ids, inv.match_evidence, inv.rfq_revision = items, invitation_evidence(plan, row), plan.revision
            reinstated.append(inv)
    new_rows = [{
        'id': str(uuid4()), 'created_at': now, 'invited_at': now, 'rfq_id': rfq.id, 'supplier_org_id': oid,
        'status': 'invited', 'rfq_revision': plan.revision, 'matched_item_ids': sorted(row['product']),
        'match_evidence': invitation_evidence(plan, row), 'reminder_count': 0,
    } for oid, row in invitable.items() if oid not in existing]
    for start in range(0, len(new_rows), WRITE_CHUNK):
        db.execute(_dialect_insert(db, Invitation).values(new_rows[start:start + WRITE_CHUNK])
                   .on_conflict_do_nothing(index_elements=['rfq_id', 'supplier_org_id']))
    invitations = list(db.scalars(select(Invitation).where(
        Invitation.rfq_id == rfq.id, Invitation.supplier_org_id.in_([r['supplier_org_id'] for r in new_rows])))) if new_rows else []
    outbox, outbox_by_inv = [], {}
    for inv in invitations:
        outbox_by_inv[inv.id] = str(uuid4())
        outbox.append(_event(outbox_by_inv[inv.id], now, 'rfq.invitation', f'rfq-invitation:{inv.id}', rfq, plan, inv))
    for inv in reinstated:
        outbox.append(_event(str(uuid4()), now, 'rfq.invitation',
                             f'rfq-invitation:{inv.id}:reinstated:{plan.revision}:{uuid4().hex[:8]}', rfq, plan, inv))
    notifications = len(outbox)
    for inv in [*invitations, *reinstated]:
        outbox.append(_event(str(uuid4()), now, 'quotation.auto_prepare', f'quotation-auto-prepare:{inv.id}', rfq, plan, inv))
    for start in range(0, len(outbox), WRITE_CHUNK):
        db.execute(_dialect_insert(db, Outbox).values(outbox[start:start + WRITE_CHUNK])
                   .on_conflict_do_nothing(index_elements=['dedupe_key']))
    if invitations:
        from app.modules.notifications.recipients import queue_invitations_in_app_batch
        queue_invitations_in_app_batch(db, invitations, rfq, outbox_by_inv)
    if any(inv.status != 'cancelled' for inv in [*invitations, *existing.values()]):
        rfq.status = 'collecting_quotes'
    db.flush()
    return {'new_invitations': len(invitations), 'invitations': invitations, 'superseded_invitations': superseded,
            'notification_jobs_queued': notifications, 'quotation_jobs_queued': len(invitations) + len(reinstated)}


def _event(event_id, now, name, dedupe, rfq, plan, inv) -> dict:
    payload = {'rfq_id': rfq.id, 'rfq_revision': plan.revision, 'supplier_org_id': inv.supplier_org_id,
               'invitation_id': inv.id}
    return {'id': event_id, 'created_at': now, 'event': name, 'dedupe_key': dedupe, 'status': 'pending',
            'attempts': 0, 'status_checks': 0, 'payload': payload}


def invite_fallback_suppliers(db, rfq: RFQ, supplier_ids: list[str], actor: User) -> dict:
    """Buyer-approved invitations for category fallback suppliers.

    Only RFQ lines where the supplier is a fallback candidate are included. The supplier
    is told product availability must be confirmed; no automatic quotation is prepared.
    """
    from app.modules.matching.service import _dialect_insert
    from app.security import audit
    now = datetime.now(timezone.utc)
    rows = db.execute(select(RFQItemMatch).where(
        RFQItemMatch.rfq_id == rfq.id, RFQItemMatch.supplier_org_id.in_(supplier_ids),
        RFQItemMatch.match_type.in_(FALLBACK_TYPES))).scalars().all()
    lines: dict[str, list] = defaultdict(list)
    for row in rows:
        lines[row.supplier_org_id].append(row)
    matches = {m.supplier_org_id: m for m in db.scalars(select(RFQMatch).where(
        RFQMatch.rfq_id == rfq.id, RFQMatch.supplier_org_id.in_(list(lines)), RFQMatch.status == POTENTIAL_STATUS))}
    existing = {inv.supplier_org_id: inv for inv in db.scalars(select(Invitation).where(
        Invitation.rfq_id == rfq.id, Invitation.supplier_org_id.in_(list(matches))))}
    created, skipped = [], [oid for oid in supplier_ids if oid not in matches]
    for oid, match in matches.items():
        if BUYER_APPROVED_FALLBACK not in (match.reasons or []):
            match.reasons = [*(match.reasons or []), BUYER_APPROVED_FALLBACK]
        if oid in existing:
            skipped.append(oid)
            continue
        evidence = {r.rfq_item_id: {'material_ids': [], 'category_ids': [r.category_id] if r.category_id else [],
                                    'match_type': r.match_type, 'evidence': r.evidence_text[:200],
                                    'availability_confirmation_required': True} for r in lines[oid]}
        db.execute(_dialect_insert(db, Invitation).values({
            'id': str(uuid4()), 'created_at': now, 'invited_at': now, 'rfq_id': rfq.id, 'supplier_org_id': oid,
            'status': 'invited', 'rfq_revision': int(rfq.revision or 0), 'reminder_count': 0,
            'matched_item_ids': sorted(evidence), 'match_evidence': evidence,
        }).on_conflict_do_nothing(index_elements=['rfq_id', 'supplier_org_id']))
        created.append(oid)
    invitations = list(db.scalars(select(Invitation).where(
        Invitation.rfq_id == rfq.id, Invitation.supplier_org_id.in_(created)))) if created else []
    outbox_by_inv = {}
    for inv in invitations:
        outbox_by_inv[inv.id] = str(uuid4())
        db.execute(_dialect_insert(db, Outbox).values({
            'id': outbox_by_inv[inv.id], 'created_at': now, 'event': 'rfq.invitation', 'status': 'pending',
            'dedupe_key': f'rfq-invitation:{inv.id}', 'attempts': 0, 'status_checks': 0,
            'payload': {'rfq_id': rfq.id, 'rfq_revision': int(rfq.revision or 0), 'supplier_org_id': inv.supplier_org_id,
                        'invitation_id': inv.id, 'fallback': True},
        }).on_conflict_do_nothing(index_elements=['dedupe_key']))
    if invitations:
        from app.modules.notifications.recipients import queue_invitations_in_app_batch
        queue_invitations_in_app_batch(db, invitations, rfq, outbox_by_inv)
        rfq.status = 'collecting_quotes'
    audit(db, actor, 'rfq.fallback_suppliers_invited', rfq.buyer_org_id, rfq.id,
          supplier_org_ids=created, skipped=skipped)
    db.flush()
    return {'invited': len(invitations), 'skipped': skipped, 'invitations': invitations}


def is_product_match(db, rfq_id: str, supplier_org_id: str) -> bool:
    """True only for suppliers with stage 1 product evidence (automatic quotation gate)."""
    from app.modules.matching.service import MATCHED_STATUSES
    status = db.scalar(select(RFQMatch.status).where(RFQMatch.rfq_id == rfq_id, RFQMatch.supplier_org_id == supplier_org_id))
    return status in MATCHED_STATUSES


# ---------------------------------------------------------------------------------------------
# Repair preview
# ---------------------------------------------------------------------------------------------

def preview(db, rfq: RFQ) -> dict:
    """Dry run: compare the persisted result of an RFQ with the new matching. Writes nothing."""
    plan = evaluate(db, rfq, diagnostics=True)
    results = supplier_results(plan)
    before = dict(db.execute(select(RFQMatch.supplier_org_id, RFQMatch.status).where(RFQMatch.rfq_id == rfq.id)).all())
    before_reasons = {oid: reasons for oid, reasons in db.execute(select(RFQMatch.supplier_org_id, RFQMatch.reasons)
                                                                   .where(RFQMatch.rfq_id == rfq.id)).all()}
    invited = dict(db.execute(select(Invitation.supplier_org_id, Invitation.status).where(Invitation.rfq_id == rfq.id)).all())

    def category_only(reasons):
        text = ' '.join(r for r in (reasons or []) if isinstance(r, str))
        return 'exact_subcategory_item:' in text or 'main_category_item:' in text
    prev_matched = {oid for oid, status in before.items() if status in {'eligible', 'partial'}}
    new_product = {oid for oid, row in results.items() if row['status'] in {'eligible', 'partial'}}
    new_potential = {oid for oid, row in results.items() if row['status'] == POTENTIAL_STATUS}
    removed = prev_matched - new_product
    names = {oid: (plan.orgs[oid].name if oid in plan.orgs else oid) for oid in removed | (new_product - prev_matched)}
    return {
        'rfq_id': rfq.id, 'rfq_reference': rfq.reference, 'rfq_revision': plan.revision,
        'previous': {
            'matched_suppliers': len(prev_matched),
            'category_fallback_matches': sum(1 for oid in prev_matched if category_only(before_reasons.get(oid))),
            'candidate_rows': len(before),
            'by_status': dict(Counter(before.values())),
            'invitations': len(invited),
        },
        'proposed': {
            'product_match_suppliers': len(new_product),
            'fallback_suppliers': len(new_potential),
            'excluded_suppliers': len(results) - len(new_product) - len(new_potential),
            **plan_summary(plan),
        },
        'irrelevant_previous_matches': len(removed),
        'irrelevant_previous_matches_invited': sum(1 for oid in removed if oid in invited),
        'newly_identified_product_suppliers': len(new_product - prev_matched),
        'examples_removed': sorted(names[oid] for oid in removed)[:15],
        'examples_new': sorted(names[oid] for oid in new_product - prev_matched)[:15],
        'items': item_report(plan),
        'product_evidence_examples': [
            {'item': e.item.description[:120], 'supplier': plan.orgs[oid].name if oid in plan.orgs else oid,
             'match_type': MATCH_LABELS[ev.type], 'source': SOURCE_LABELS.get(ev.source, ev.source), 'evidence': ev.text}
            for e in plan.items if e.stage == 1
            for oid, ev in sorted(e.matches.items(), key=lambda kv: -kv[1].rank)[:5]
        ][:40],
    }
