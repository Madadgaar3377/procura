"""Conservative organization identity matching.

Only deterministic identifiers (CR/VAT) are treated as proof.  Names and domains
are evidence used to present a review choice, never an automatic merge.
"""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlsplit

_LEGAL = re.compile(r"\b(?:llc|ltd|limited|est|establishment|company|co|inc|corp|corporation|مؤسسة|شركة|ذ\.م\.م|ش\.ذ\.م\.م)\b", re.I)

def normalize_company_name(value: str | None) -> str:
    if not value:
        return ''
    value = unicodedata.normalize('NFKC', value).casefold()
    value = _LEGAL.sub(' ', value)
    value = re.sub(r"[\W_]+", ' ', value, flags=re.UNICODE)
    return ' '.join(value.split())

def normalize_identifier(value: str | None) -> str:
    return re.sub(r'[^0-9a-zA-Z\u0600-\u06ff]', '', value or '').casefold()

def normalize_domain(value: str | None) -> str:
    if not value:
        return ''
    raw = value.strip()
    if '://' not in raw:
        raw = 'https://' + raw
    host = (urlsplit(raw).hostname or '').casefold().removeprefix('www.')
    return host

def match_organization(org, payload) -> tuple[int, list[str]]:
    score = 0
    signals: list[str] = []
    if normalize_company_name(org.name) and normalize_company_name(org.name) == normalize_company_name(payload.name):
        score += 40; signals.append('name')
    cr = normalize_identifier(payload.cr_number)
    if cr and cr == normalize_identifier(org.cr_number):
        score += 100; signals.append('cr_number')
    vat = normalize_identifier(payload.vat_number)
    if vat and vat == normalize_identifier(org.vat_number):
        score += 90; signals.append('vat_number')
    country = normalize_company_name(payload.country)
    if country and country == normalize_company_name(org.country):
        score += 10; signals.append('country')
    domain = normalize_domain(payload.website)
    if domain and domain == normalize_domain(org.website):
        score += 25; signals.append('website_domain')
    return score, signals

def is_candidate(score: int, signals: list[str]) -> bool:
    return bool({'cr_number', 'vat_number'} & set(signals)) or score >= 40
