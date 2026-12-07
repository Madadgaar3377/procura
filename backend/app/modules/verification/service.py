"""Issuance, revisions, fingerprints and lookup of document verification records.

Design notes
------------
* A verification record is one officially issued *revision* of a document. Its public code
  is 160 random bits from ``secrets`` (never a database ID) encoded as 32 base32 characters.
* Whether a PDF download belongs to the current revision is decided by a SHA-256 digest of
  the document's canonical commercial content, not by status. Closing an RFQ or expiring a
  quotation therefore never changes the revision or revokes it: authenticity and commercial
  validity are separate concepts.
* Records and fingerprints are append-only. A changed document gets a new revision with a
  new code; the previous valid revision is marked ``superseded`` and kept for history.
* Drafts are never issued. Only published RFQs and submitted quotations get a record, and
  only through the existing authorized PDF endpoints, after their own access checks.
* Supported types live in ``DOCUMENT_TYPES``; adding a type means adding one adapter.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Callable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    RFQ, DocumentFingerprint, DocumentVerification, DocumentVerificationEvent, Quotation, QuoteLine, RFQItem, User,
)

CODE_BYTES = 20  # 160 bits of entropy (requirement: at least 128)
CODE_LENGTH = 32  # base32 characters for CODE_BYTES
CODE_PATTERN = re.compile(r'^[A-Z2-7]{32}$')
ISSUING_PLATFORM = 'Procumaterial'
# Quotation statuses that mean the supplier officially submitted it (automatic or manual).
QUOTATION_ISSUED_STATUSES = frozenset({'submitted', 'shortlisted', 'awarded', 'rejected'})
RFQ_ISSUED_STATUSES = frozenset({'published', 'collecting_quotes', 'review', 'closed', 'awarded'})


def utcnow() -> datetime:
    return datetime.now(UTC)


def aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


# ------------------------------------------------------------------ public codes

def generate_code() -> str:
    """32 base32 characters from 160 bits of a CSPRNG; unpredictable and non-sequential."""
    return base64.b32encode(secrets.token_bytes(CODE_BYTES)).decode('ascii')


_LOOKALIKES = str.maketrans({'0': 'O', '1': 'I', '8': 'B'})


def normalize_code(raw: str | None) -> str | None:
    """Canonical form of a typed or scanned code, or None when it cannot be a code.

    Accepts lowercase, spaces, dashes and the digits people type for look-alike letters.
    Anything else is rejected without touching the database.
    """
    if not raw or len(raw) > 64:
        return None
    value = re.sub(r'[\s\-_.]', '', raw).upper().translate(_LOOKALIKES)
    return value if CODE_PATTERN.fullmatch(value) else None


def display_code(code: str) -> str:
    return '-'.join(code[index:index + 4] for index in range(0, len(code), 4))


def verification_url(code: str) -> str:
    return f"{get_settings().frontend_url.rstrip('/')}/verify/{code}"


# ------------------------------------------------------------- canonical content

def _number(value) -> str:
    if value is None:
        return ''
    return format(Decimal(str(value)).normalize(), 'f')


def _stamp(value) -> str:
    return aware(value).isoformat() if isinstance(value, datetime) else (value.isoformat() if hasattr(value, 'isoformat') else str(value or ''))


def digest(content: dict) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(',', ':'), default=str).encode('utf-8')).hexdigest()


def rfq_content(db: Session, rfq: RFQ) -> dict:
    """Commercial content of an RFQ revision. Status and deadline-driven state are excluded."""
    items = db.scalars(select(RFQItem).where(RFQItem.rfq_id == rfq.id, RFQItem.is_active.is_(True))
                       .order_by(RFQItem.line_number, RFQItem.created_at, RFQItem.id)).all()
    return {
        'reference': rfq.reference, 'revision': rfq.revision or 0, 'buyer': rfq.buyer_org_id, 'title': rfq.title,
        'project': rfq.project_name, 'city': rfq.city, 'address': rfq.delivery_address, 'country': rfq.delivery_country,
        'required_delivery_date': _stamp(rfq.required_delivery_date), 'deadline': _stamp(rfq.response_deadline),
        'instructions': rfq.additional_instructions,
        'attachments': sorted(str(entry.get('filename', '')) for entry in (rfq.attachment_records or [])),
        'items': [[item.line_number, item.description, item.specifications, item.unit, _number(item.quantity),
                   item.required_brand, item.material_id] for item in items],
    }


def quotation_content(db: Session, quote: Quotation) -> dict:
    lines = db.scalars(select(QuoteLine).where(QuoteLine.quotation_id == quote.id)
                       .order_by(QuoteLine.rfq_item_id, QuoteLine.id)).all()
    return {
        'rfq': quote.rfq_id, 'supplier': quote.supplier_org_id, 'revision': quote.revision or 0,
        'rfq_revision': quote.rfq_revision or 0, 'currency': quote.currency, 'vat_rate': _number(quote.vat_rate),
        'price_basis': quote.price_basis, 'terms': quote.commercial_terms or {}, 'submitted_at': _stamp(quote.submitted_at),
        'lines': [[line.rfq_item_id, line.brand, line.model, line.offered_description, line.offered_specs, line.compliance,
                   _number(line.quantity), _number(line.unit_price), _number(line.discount_percent),
                   _number(line.vat_rate), line.lead_days, line.warranty_months, line.availability, line.note] for line in lines],
    }


def quotation_reference(quote: Quotation) -> str:
    return (quote.commercial_terms or {}).get('quotation_reference') or f'QT-{quote.id[:8].upper()}'


@dataclass(frozen=True)
class DocumentAdapter:
    """How one document type is issued. Add an entry to DOCUMENT_TYPES to support a new type."""
    model: type
    is_issued: Callable[[object], bool]
    content: Callable[[Session, object], dict]
    reference: Callable[[object], str]
    source_revision: Callable[[object], int]
    issuer_org_id: Callable[[object], str | None]
    issued_at: Callable[[object], datetime | None]


def _rfq_is_issued(rfq: RFQ) -> bool:
    return rfq.status != 'draft' and (rfq.published_at is not None or rfq.status in RFQ_ISSUED_STATUSES)


DOCUMENT_TYPES: dict[str, DocumentAdapter] = {
    'rfq': DocumentAdapter(RFQ, _rfq_is_issued, rfq_content, lambda rfq: rfq.reference, lambda rfq: rfq.revision or 0,
                           lambda rfq: rfq.buyer_org_id, lambda rfq: rfq.published_at or rfq.created_at),
    'quotation': DocumentAdapter(Quotation, lambda quote: quote.status in QUOTATION_ISSUED_STATUSES, quotation_content,
                                 quotation_reference, lambda quote: quote.revision or 0, lambda quote: quote.supplier_org_id,
                                 lambda quote: quote.submitted_at or quote.created_at),
}


# ---------------------------------------------------------------------- issuance

@dataclass(frozen=True)
class Stamp:
    """What a PDF prints about its verification record."""
    code: str
    display: str
    url: str
    revision: int
    issued_at: datetime
    reference: str


def stamp(record: DocumentVerification) -> Stamp:
    return Stamp(code=record.verification_code, display=display_code(record.verification_code),
                 url=verification_url(record.verification_code), revision=record.revision,
                 issued_at=aware(record.issued_at), reference=record.public_reference)


def _event(db: Session, record: DocumentVerification, event: str, actor: User | None = None, **detail) -> None:
    db.add(DocumentVerificationEvent(verification_id=record.id, event=event, actor_user_id=actor.id if actor else None, detail=detail))


def _latest(db: Session, kind: str, document_id: str, *, refresh: bool = False) -> DocumentVerification | None:
    query = (select(DocumentVerification).where(DocumentVerification.document_type == kind,
                                                DocumentVerification.document_id == document_id)
             .order_by(DocumentVerification.revision.desc()).limit(1))
    if refresh:
        query = query.execution_options(populate_existing=True)
    return db.scalar(query)


def issue(db: Session, kind: str, document, *, actor: User | None = None, backfill: bool = False) -> DocumentVerification | None:
    """Return the verification record for the document's current content, issuing one if needed.

    Returns None for documents that are not officially issued (drafts). Safe under concurrent
    downloads: unique constraints decide the winner and the loser re-reads the stored record.
    """
    adapter = DOCUMENT_TYPES[kind]
    if not adapter.is_issued(document):
        return None
    content_digest = digest(adapter.content(db, document))
    latest = _latest(db, kind, document.id)
    for _ in range(3):
        # Same content: reuse the current revision (valid, or revoked by an administrator).
        if latest is not None and latest.content_digest == content_digest and latest.status in {'valid', 'revoked'}:
            return latest
        now = utcnow()
        revision = (latest.revision if latest else 0) + 1
        original = aware(adapter.issued_at(document))
        record = DocumentVerification(
            verification_code=generate_code(), document_type=kind, document_id=document.id,
            public_reference=adapter.reference(document)[:80], revision=revision,
            source_revision=adapter.source_revision(document), content_digest=content_digest,
            issuer_org_id=adapter.issuer_org_id(document), status='valid', backfilled=backfill,
            # The first revision was issued when the document was published/submitted.
            issued_at=original if revision == 1 and original else now,
        )
        previous = latest if latest is not None and latest.status == 'valid' else None
        try:
            with db.begin_nested():
                if previous is not None:
                    previous.status, previous.superseded_at = 'superseded', now
                    db.flush()
                db.add(record)
                db.flush()
                if previous is not None:
                    previous.superseded_by_id = record.id
                    _event(db, previous, 'superseded', actor, by_revision=revision)
                _event(db, record, 'backfilled' if backfill else 'issued', actor, revision=revision)
                db.flush()
            return record
        except IntegrityError:
            # Another request issued this revision first (or a code collision): re-read and retry.
            latest = _latest(db, kind, document.id, refresh=True)
    raise RuntimeError('Could not issue a document verification record')


def register_fingerprint(db: Session, record: DocumentVerification, pdf: bytes, variant: str) -> str:
    """Store the SHA-256 of an exact issued PDF. Existing fingerprints are never overwritten."""
    value = hashlib.sha256(pdf).hexdigest()
    known = db.scalar(select(DocumentFingerprint.id).where(DocumentFingerprint.verification_id == record.id,
                                                           DocumentFingerprint.sha256 == value))
    if known:
        return value
    try:
        with db.begin_nested():
            db.add(DocumentFingerprint(verification_id=record.id, sha256=value, variant=variant[:60], size_bytes=len(pdf)))
            if record.document_sha256 is None:
                record.document_sha256 = value
            _event(db, record, 'fingerprint_registered', variant=variant[:60], sha256_prefix=value[:12])
            db.flush()
    except IntegrityError:
        pass  # A concurrent identical download registered it.
    return value


def issue_pdf(db: Session, kind: str, document, render: Callable[[Stamp | None], bytes], variant: str,
              *, actor: User | None = None) -> bytes:
    """Render a PDF with its verification stamp (issued documents only) and register its fingerprint.

    The fingerprint is taken from the final bytes, after the code, link and QR are embedded.
    """
    record = issue(db, kind, document, actor=actor)
    if record is None:
        return render(None)
    pdf = render(stamp(record))
    register_fingerprint(db, record, pdf, variant)
    db.commit()
    return pdf


# ------------------------------------------------------------------ public lookup

def find(db: Session, code: str) -> DocumentVerification | None:
    return db.scalar(select(DocumentVerification).where(DocumentVerification.verification_code == code))


def public_view(record: DocumentVerification) -> dict:
    """The only fields ever returned publicly. No commercial, party or internal data."""
    return {
        'status': record.status,
        'document_type': record.document_type,
        'public_reference': record.public_reference,
        'verification_code': display_code(record.verification_code),
        'issued_at': aware(record.issued_at),
        'revision': record.revision,
        'issuing_platform': ISSUING_PLATFORM,
        'revoked_at': aware(record.revoked_at) if record.status == 'revoked' else None,
        'superseded_at': aware(record.superseded_at) if record.status == 'superseded' else None,
        'integrity_check_available': record.document_sha256 is not None,
    }


def note_lookup(db: Session, record: DocumentVerification) -> None:
    record.verification_count = (record.verification_count or 0) + 1
    record.last_verified_at = utcnow()


def check_integrity(db: Session, record: DocumentVerification, sha256_hex: str) -> str:
    """'match' when the hash equals a registered exact PDF of this record, 'no_match' when the
    record has fingerprints but none equals it, 'unavailable' when no original bytes exist."""
    record.integrity_check_count = (record.integrity_check_count or 0) + 1
    record.last_integrity_check_at = utcnow()
    if record.document_sha256 is None:
        return 'unavailable'
    hit = db.scalar(select(DocumentFingerprint.id).where(DocumentFingerprint.verification_id == record.id,
                                                         DocumentFingerprint.sha256 == sha256_hex))
    return 'match' if hit else 'no_match'


# ---------------------------------------------------------------- administration

def revoke(db: Session, record: DocumentVerification, actor: User, reason: str) -> DocumentVerification:
    from app.security import audit
    if record.status == 'revoked':
        return record
    previous = record.status
    record.status, record.revoked_at, record.revoked_by_user_id = 'revoked', utcnow(), actor.id
    record.revocation_reason = reason[:500]
    _event(db, record, 'revoked', actor, previous_status=previous, reason=reason[:500])
    audit(db, actor, 'document_verification.revoked', record.issuer_org_id, record.id,
          document_type=record.document_type, public_reference=record.public_reference, revision=record.revision,
          previous_status=previous, reason=reason[:500])
    return record


def backfill(db: Session, *, batch_size: int = 200) -> dict:
    """Register historical published RFQs and submitted quotations. Idempotent.

    Only documents with no record at all are registered. No fingerprint is stored because the
    exact original PDF bytes were never kept; their integrity check reports 'unavailable'.
    The next authorized download issues a verifiable PDF under the same code. Commercial
    data is only read, never modified.
    """
    counts = {'rfq': 0, 'quotation': 0, 'skipped': 0}
    for kind, adapter in DOCUMENT_TYPES.items():
        registered = select(DocumentVerification.document_id).where(DocumentVerification.document_type == kind)
        query = select(adapter.model).where(adapter.model.id.not_in(registered)).order_by(adapter.model.created_at, adapter.model.id)
        for document in db.scalars(query.execution_options(yield_per=batch_size)).all():
            if not adapter.is_issued(document):
                counts['skipped'] += 1
                continue
            if issue(db, kind, document, backfill=True) is not None:
                counts[kind] += 1
        db.commit()
    return counts
