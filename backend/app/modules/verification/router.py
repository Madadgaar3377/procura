"""Public document verification endpoints and admin-only verification management.

Public responses use dedicated schemas listing every allowed field; RFQ and quotation
models are never serialized. Unknown and malformed codes produce the same response, all
public endpoints are rate limited per client and marked noindex, and codes are never
written to application logs.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import DocumentFingerprint, DocumentVerification, DocumentVerificationEvent, Organization, User
from app.modules.verification import service
from app.rate_limit import enforce_rate_limit
from app.security import admin_user

router = APIRouter(tags=['Document Verification'])

NOT_FOUND = 'No officially issued document matches this verification code.'
PUBLIC_HEADERS = {'Cache-Control': 'no-store', 'X-Robots-Tag': 'noindex, nofollow, noarchive', 'Referrer-Policy': 'no-referrer'}


class PublicVerificationOut(BaseModel):
    """Everything the public may learn about an issued document. Nothing commercial."""
    model_config = ConfigDict(extra='forbid')
    status: Literal['valid', 'superseded', 'revoked']
    document_type: Literal['rfq', 'quotation']
    public_reference: str
    verification_code: str
    issued_at: datetime
    revision: int
    issuing_platform: str
    revoked_at: datetime | None = None
    superseded_at: datetime | None = None
    integrity_check_available: bool


class IntegrityIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    # Only the browser-computed SHA-256 is sent; the PDF itself never leaves the device.
    sha256: str = Field(pattern=r'^[0-9a-fA-F]{64}$')


class IntegrityOut(BaseModel):
    model_config = ConfigDict(extra='forbid')
    integrity: Literal['match', 'no_match', 'unavailable']
    status: Literal['valid', 'superseded', 'revoked']


def _public_record(db: Session, request: Request, code: str, *, scope: str, limit: int) -> DocumentVerification:
    enforce_rate_limit(request, scope=scope, identity='public', limit=limit, window_seconds=60)
    normalized = service.normalize_code(code)
    record = service.find(db, normalized) if normalized else None
    if record is None:
        # Same response for malformed and unknown codes (anti-enumeration).
        raise HTTPException(404, NOT_FOUND, headers=PUBLIC_HEADERS)
    return record


@router.get('/public/documents/verify/{verification_code}', response_model=PublicVerificationOut)
def verify_document(verification_code: str, request: Request, response: Response, db: Session = Depends(get_db)):
    record = _public_record(db, request, verification_code, scope='document-verify', limit=30)
    view = service.public_view(record)
    service.note_lookup(db, record)
    db.commit()
    response.headers.update(PUBLIC_HEADERS)
    return view


@router.post('/public/documents/verify/{verification_code}/integrity', response_model=IntegrityOut)
def check_document_integrity(verification_code: str, payload: IntegrityIn, request: Request, response: Response,
                             db: Session = Depends(get_db)):
    record = _public_record(db, request, verification_code, scope='document-integrity', limit=20)
    result = service.check_integrity(db, record, payload.sha256.lower())
    status = record.status
    db.commit()
    response.headers.update(PUBLIC_HEADERS)
    return {'integrity': result, 'status': status}


# ------------------------------------------------------------------ administration

class AdminVerificationOut(BaseModel):
    id: str
    verification_code: str
    verification_url: str
    document_type: str
    document_id: str
    public_reference: str
    revision: int
    source_revision: int
    status: str
    issuer_org_id: str | None
    issuer_name: str | None
    issued_at: datetime
    superseded_at: datetime | None
    superseded_by_id: str | None
    revoked_at: datetime | None
    revocation_reason: str | None
    backfilled: bool
    document_sha256: str | None
    fingerprint_count: int
    verification_count: int
    last_verified_at: datetime | None
    integrity_check_count: int
    last_integrity_check_at: datetime | None
    created_at: datetime


class FingerprintOut(BaseModel):
    sha256: str
    variant: str
    size_bytes: int
    created_at: datetime


class EventOut(BaseModel):
    event: str
    actor_user_id: str | None
    detail: dict
    created_at: datetime


class AdminVerificationDetail(AdminVerificationOut):
    fingerprints: list[FingerprintOut]
    events: list[EventOut]
    revisions: list[AdminVerificationOut]


class RevokeIn(BaseModel):
    model_config = ConfigDict(extra='forbid')
    reason: str = Field(min_length=10, max_length=500)


def _admin_view(record: DocumentVerification, issuer: str | None, fingerprints: int) -> dict:
    return {
        **{key: getattr(record, key) for key in (
            'id', 'document_type', 'document_id', 'public_reference', 'revision', 'source_revision', 'status', 'issuer_org_id',
            'issued_at', 'superseded_at', 'superseded_by_id', 'revoked_at', 'revocation_reason', 'backfilled',
            'document_sha256', 'verification_count', 'last_verified_at', 'integrity_check_count', 'last_integrity_check_at', 'created_at')},
        'verification_code': service.display_code(record.verification_code),
        'verification_url': service.verification_url(record.verification_code),
        'issuer_name': issuer, 'fingerprint_count': fingerprints,
    }


def _views(db: Session, records: list[DocumentVerification]) -> list[dict]:
    ids = [record.id for record in records]
    counts = dict(db.execute(select(DocumentFingerprint.verification_id, func.count()).where(
        DocumentFingerprint.verification_id.in_(ids)).group_by(DocumentFingerprint.verification_id)).all()) if ids else {}
    org_ids = {record.issuer_org_id for record in records if record.issuer_org_id}
    names = dict(db.execute(select(Organization.id, Organization.name).where(Organization.id.in_(org_ids))).all()) if org_ids else {}
    return [_admin_view(record, names.get(record.issuer_org_id), counts.get(record.id, 0)) for record in records]


@router.get('/admin/document-verifications', response_model=list[AdminVerificationOut])
def admin_list(q: str = Query('', max_length=120), document_type: Literal['rfq', 'quotation'] | None = None,
               status: Literal['valid', 'superseded', 'revoked'] | None = None,
               limit: int = Query(26, ge=1, le=100), offset: int = Query(0, ge=0),
               user: User = Depends(admin_user), db: Session = Depends(get_db)):
    query = select(DocumentVerification)
    if document_type:
        query = query.where(DocumentVerification.document_type == document_type)
    if status:
        query = query.where(DocumentVerification.status == status)
    term = q.strip()
    if term:
        code = service.normalize_code(term)
        escaped = term.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        conditions = [DocumentVerification.public_reference.ilike(f'%{escaped}%', escape='\\'),
                      DocumentVerification.document_id == term]
        if code:
            conditions.append(DocumentVerification.verification_code == code)
        query = query.where(or_(*conditions))
    records = db.scalars(query.order_by(DocumentVerification.created_at.desc(), DocumentVerification.id).limit(limit).offset(offset)).all()
    return _views(db, list(records))


def _record_or_404(db: Session, record_id: str) -> DocumentVerification:
    record = db.get(DocumentVerification, record_id)
    if record is None:
        raise HTTPException(404, 'Verification record not found')
    return record


@router.get('/admin/document-verifications/{record_id}', response_model=AdminVerificationDetail)
def admin_detail(record_id: str, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    record = _record_or_404(db, record_id)
    fingerprints = db.scalars(select(DocumentFingerprint).where(DocumentFingerprint.verification_id == record.id)
                              .order_by(DocumentFingerprint.created_at)).all()
    events = db.scalars(select(DocumentVerificationEvent).where(DocumentVerificationEvent.verification_id == record.id)
                        .order_by(DocumentVerificationEvent.created_at.desc()).limit(100)).all()
    revisions = db.scalars(select(DocumentVerification).where(DocumentVerification.document_type == record.document_type,
                                                              DocumentVerification.document_id == record.document_id)
                           .order_by(DocumentVerification.revision.desc())).all()
    view = _views(db, [record])[0]
    return {**view,
            'fingerprints': [{'sha256': row.sha256, 'variant': row.variant, 'size_bytes': row.size_bytes, 'created_at': row.created_at} for row in fingerprints],
            'events': [{'event': row.event, 'actor_user_id': row.actor_user_id, 'detail': row.detail or {}, 'created_at': row.created_at} for row in events],
            'revisions': _views(db, list(revisions))}


@router.post('/admin/document-verifications/{record_id}/revoke', response_model=AdminVerificationOut)
def admin_revoke(record_id: str, payload: RevokeIn, user: User = Depends(admin_user), db: Session = Depends(get_db)):
    record = _record_or_404(db, record_id)
    if record.status == 'revoked':
        raise HTTPException(409, 'This verification record is already revoked')
    service.revoke(db, record, user, payload.reason.strip())
    db.commit()
    return _views(db, [record])[0]
