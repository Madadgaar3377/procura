"""Administrator RFQ lifecycle management: editing closed/cancelled RFQs, reopening, and immutable audit history."""
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import (
    AuditEvent,
    Invitation,
    Outbox,
    Quotation,
    QuoteLine,
    RFQ,
    RFQItem,
    RFQRevision,
    User,
)
from app.response_contracts import RFQDetail
from app.schemas import RFQIn
from app.security import admin_user, as_utc, audit, current_user, org_member
from app.serializers import record

from .revisions import (
    MATCH_FIELDS,
    RFQ_FIELDS,
    difference,
    snapshot,
)

router = APIRouter()

REOPENABLE_STATUSES = {'closed', 'cancelled', 'expired'}
OPEN_STATUSES = {'published', 'collecting_quotes'}
SUBMITTED_QUOTE_STATUSES = {'submitted', 'shortlisted', 'awarded', 'rejected'}


class ReopenPreviewOut(BaseModel):
    rfq_id: str
    reference: str
    title: str
    status: str
    response_deadline: datetime
    revision: int
    public_display_authorized: bool
    quotations_count: int
    quotations_submitted: int
    quotations_draft: int
    invitations_count: int
    invitations_active: int
    invitations_cancelled: int
    invitations_declined: int
    can_reopen: bool
    reason_required: bool
    block_reason: str | None = None


class RFQReopenIn(BaseModel):
    expected_revision: int = Field(ge=0)
    new_deadline: datetime
    reason: str | None = Field(default=None, max_length=1000)
    rerun_matching: bool = True
    notify_invited_suppliers: bool = True
    public_display_authorized: bool | None = None


class RFQReopenOut(BaseModel):
    detail: RFQDetail
    previous_status: str
    new_status: str
    quotations_preserved: int
    invitations_preserved: int
    matching_job_id: str | None = None
    matching_job_status: str | None = None


class AdminRFQEditIn(BaseModel):
    expected_revision: int = Field(ge=0)
    rfq: RFQIn
    public_display_authorized: bool | None = None
    reason: str | None = Field(default=None, max_length=1000)
    notify_invited_suppliers: bool = True


class RFQHistoryEventOut(BaseModel):
    id: str
    action: str
    action_label: str
    timestamp: datetime
    actor_user_id: str | None = None
    actor_name: str | None = None
    actor_is_admin: bool = False
    reason: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


ACTION_LABELS = {
    'rfq.created': 'Created',
    'rfq.draft_updated': 'Edited',
    'rfq.published': 'Published',
    'rfq.edited': 'Edited',
    'rfq.revision_staged': 'Revision staged',
    'rfq.revision_published': 'Edited',
    'rfq.revision_discarded': 'Revision discarded',
    'rfq.closed': 'Closed',
    'rfq.cancelled': 'Cancelled',
    'rfq.reopened': 'Reopened',
    'rfq.deadline_changed': 'Deadline changed',
    'rfq.materials_modified': 'Materials modified',
    'rfq.match_admin_rerun_queued': 'Matching rerun',
    'rfq.matching_completed': 'Matching completed',
    'rfq.invitation_superseded': 'Invitation superseded',
    'rfq.reminder_requested': 'Invitations / reminders sent',
    'rfq.attachment_uploaded': 'Attachment uploaded',
    'rfq.attachment_removed': 'Attachment removed',
}


def _apply_quotation_review_flags(
    db: Session,
    rfq: RFQ,
    revision_number: int,
    changes: dict[str, Any],
    current_items: dict[str, RFQItem],
) -> None:
    """Protect historical quotations by snapshotting requested lines and flagging review_required."""
    affected = set(changes.get('quotation_item_ids') or [])
    commercial_changed = bool(
        {'response_deadline', 'required_delivery_date', 'delivery_country', 'city', 'delivery_address', 'additional_instructions'}
        & set((changes.get('fields') or {}).keys())
    )
    affected_quote_ids: set[str] = set()
    if affected:
        for line in db.scalars(
            select(QuoteLine)
            .join(Quotation, Quotation.id == QuoteLine.quotation_id)
            .where(Quotation.rfq_id == rfq.id, QuoteLine.rfq_item_id.in_(affected))
        ):
            affected_quote_ids.add(line.quotation_id)
            if line.requested_snapshot is None and line.rfq_item_id in current_items:
                line.requested_snapshot = record(current_items[line.rfq_item_id])
    if changes.get('added_materials') or commercial_changed:
        affected_quote_ids.update(db.scalars(select(Quotation.id).where(Quotation.rfq_id == rfq.id)))
    if affected_quote_ids:
        for quote in db.scalars(select(Quotation).where(Quotation.id.in_(affected_quote_ids))):
            quote.review_required = True
            quote.review_reasons = list(
                dict.fromkeys([
                    *(quote.review_reasons or []),
                    f'RFQ revision {revision_number} changed requested requirements; supplier review required',
                ])
            )
    db.execute(
        update(Quotation)
        .where(
            Quotation.rfq_id == rfq.id,
            Quotation.id.not_in(affected_quote_ids) if affected_quote_ids else True,
            or_(Quotation.status == 'draft', Quotation.review_required.is_(False)),
        )
        .values(rfq_revision=revision_number)
    )


@router.get('/{rfq_id}/reopen-preview', response_model=ReopenPreviewOut)
def reopen_preview(
    rfq_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    rfq = db.get(RFQ, rfq_id)
    if not rfq:
        raise HTTPException(404, 'RFQ not found')
    if not user.is_admin:
        org_member(db, user, rfq.buyer_org_id, {'owner', 'manager', 'buyer'})
    quotes = db.scalars(select(Quotation.status).where(Quotation.rfq_id == rfq.id)).all()
    invs = db.scalars(select(Invitation.status).where(Invitation.rfq_id == rfq.id)).all()
    has_awarded = any(s == 'awarded' for s in quotes)
    can_reopen = rfq.status in REOPENABLE_STATUSES and not has_awarded
    block_reason = (
        'An awarded RFQ cannot be reopened.'
        if has_awarded
        else None
        if rfq.status in REOPENABLE_STATUSES
        else f'RFQ is currently {rfq.status} and does not need reopening.'
    )
    return {
        'rfq_id': rfq.id,
        'reference': rfq.reference,
        'title': rfq.title,
        'status': rfq.status,
        'response_deadline': rfq.response_deadline,
        'revision': int(rfq.revision or 0),
        'public_display_authorized': bool(rfq.public_display_authorized),
        'quotations_count': len(quotes),
        'quotations_submitted': sum(1 for s in quotes if s in SUBMITTED_QUOTE_STATUSES),
        'quotations_draft': sum(1 for s in quotes if s == 'draft'),
        'invitations_count': len(invs),
        'invitations_active': sum(1 for s in invs if s in {'invited', 'accepted'}),
        'invitations_cancelled': sum(1 for s in invs if s == 'cancelled'),
        'invitations_declined': sum(1 for s in invs if s == 'declined'),
        'can_reopen': can_reopen,
        'reason_required': rfq.status == 'cancelled',
        'block_reason': block_reason,
    }


@router.post('/{rfq_id}/reopen', response_model=RFQReopenOut)
def reopen_rfq(
    rfq_id: str,
    payload: RFQReopenIn,
    run_now: bool = Query(True, description='Run matching immediately within publish time budget'),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    from .router import contents

    rfq = db.scalar(select(RFQ).where(RFQ.id == rfq_id).with_for_update())
    if not rfq:
        raise HTTPException(404, 'RFQ not found')
    if not user.is_admin:
        org_member(db, user, rfq.buyer_org_id, {'owner', 'manager', 'buyer'})
    current_rev = int(rfq.revision or 0)
    if (
        rfq.status in OPEN_STATUSES
        and current_rev == payload.expected_revision + 1
        and rfq.reopened_by_user_id == user.id
        and as_utc(rfq.response_deadline) == as_utc(payload.new_deadline)
    ):
        quotations_count = int(db.scalar(select(func.count(Quotation.id)).where(Quotation.rfq_id == rfq.id)) or 0)
        invitations_count = int(db.scalar(select(func.count(Invitation.id)).where(Invitation.rfq_id == rfq.id)) or 0)
        existing_job = db.scalar(
            select(Outbox)
            .where(Outbox.dedupe_key == f'rfq-reopen-match:{rfq.id}:{current_rev}')
            .limit(1)
        )
        return {
            'detail': contents(db, rfq),
            'previous_status': 'cancelled' if rfq.reopen_reason else 'closed',
            'new_status': rfq.status,
            'quotations_preserved': quotations_count,
            'invitations_preserved': invitations_count,
            'matching_job_id': existing_job.id if existing_job else None,
            'matching_job_status': existing_job.status if existing_job else None,
        }
    if rfq.status not in REOPENABLE_STATUSES:
        raise HTTPException(409, {'code': 'rfq_not_reopenable', 'message': f'RFQ with status "{rfq.status}" cannot be reopened.'})
    if db.scalar(select(Quotation.id).where(Quotation.rfq_id == rfq.id, Quotation.status == 'awarded').limit(1)):
        raise HTTPException(409, {'code': 'rfq_awarded', 'message': 'An awarded RFQ cannot be reopened.'})
    if payload.expected_revision != current_rev:
        raise HTTPException(409, {
            'code': 'stale_revision',
            'message': 'This RFQ changed. Reload before reopening.',
            'current_revision': current_rev,
        })
    now = datetime.now(UTC)
    if as_utc(payload.new_deadline) <= now:
        raise HTTPException(422, [{'loc': ['body', 'new_deadline'], 'msg': 'Response deadline must be in the future', 'type': 'value_error'}])
    clean_reason = (payload.reason or '').strip()
    if rfq.status == 'cancelled' and len(clean_reason) < 3:
        raise HTTPException(422, [{'loc': ['body', 'reason'], 'msg': 'A reason is required to reopen a cancelled RFQ', 'type': 'value_error'}])
    active_items = db.scalars(select(RFQItem).where(RFQItem.rfq_id == rfq.id, RFQItem.is_active.is_(True))).all()
    if not active_items:
        raise HTTPException(422, 'Add RFQ items before reopening')

    before = snapshot(db, rfq)
    previous_status = rfq.status
    previous_deadline = rfq.response_deadline
    before_public = bool(rfq.public_display_authorized)

    quotations_count = int(db.scalar(select(func.count(Quotation.id)).where(Quotation.rfq_id == rfq.id)) or 0)
    invitations_count = int(db.scalar(select(func.count(Invitation.id)).where(Invitation.rfq_id == rfq.id)) or 0)
    has_active_invitations = bool(
        db.scalar(select(Invitation.id).where(Invitation.rfq_id == rfq.id, Invitation.status != 'cancelled').limit(1))
    )
    new_status = 'collecting_quotes' if has_active_invitations else 'published'

    rfq.status = new_status
    rfq.response_deadline = payload.new_deadline
    if rfq.published_at is None:
        rfq.published_at = now
    if user.is_admin and payload.public_display_authorized is not None:
        rfq.public_display_authorized = payload.public_display_authorized
    rfq.reopened_at = now
    rfq.reopened_by_user_id = user.id
    rfq.reopen_reason = clean_reason or None
    rfq.reopen_count = int(rfq.reopen_count or 0) + 1
    rfq.revision = current_rev + 1
    rfq.updated_at = now
    rfq.updated_by_user_id = user.id

    after = snapshot(db, rfq)
    changes = difference(before, after)
    changes['reopened'] = True
    changes['previous_status'] = previous_status
    changes['new_status'] = new_status
    if clean_reason:
        changes['reason'] = clean_reason
    if before_public != bool(rfq.public_display_authorized):
        changes['fields']['public_display_authorized'] = {
            'previous': before_public,
            'new': bool(rfq.public_display_authorized),
        }

    db.add(
        RFQRevision(
            rfq_id=rfq.id,
            number=rfq.revision,
            status='published',
            created_by_user_id=user.id,
            published_at=now,
            before_snapshot=before,
            after_snapshot=after,
            changes=changes,
        )
    )

    match_job: Outbox | None = None
    if payload.rerun_matching:
        match_job = Outbox(
            event='rfq.published',
            payload={
                'rfq_id': rfq.id,
                'buyer_org_id': rfq.buyer_org_id,
                'revision': rfq.revision,
                'reopened': True,
                'requested_by': user.id,
            },
            dedupe_key=f'rfq-reopen-match:{rfq.id}:{rfq.revision}',
        )
        db.add(match_job)

    if payload.notify_invited_suppliers and has_active_invitations:
        db.add(
            Outbox(
                event='rfq.status_updated',
                payload={
                    'rfq_id': rfq.id,
                    'status': 'reopened',
                    'new_deadline': payload.new_deadline.isoformat(),
                    'reopen_count': rfq.reopen_count,
                },
                dedupe_key=f'rfq-status:{rfq.id}:reopened:{rfq.reopen_count}',
            )
        )

    audit(
        db,
        user,
        'rfq.reopened',
        rfq.buyer_org_id,
        rfq.id,
        previous_status=previous_status,
        new_status=new_status,
        previous_deadline=previous_deadline.isoformat() if previous_deadline else None,
        new_deadline=payload.new_deadline.isoformat(),
        reason=clean_reason or None,
        revision=rfq.revision,
        reopen_count=rfq.reopen_count,
        quotations_preserved=quotations_count,
        invitations_preserved=invitations_count,
    )
    if as_utc(previous_deadline) != as_utc(payload.new_deadline):
        audit(
            db,
            user,
            'rfq.deadline_changed',
            rfq.buyer_org_id,
            rfq.id,
            revision=rfq.revision,
            previous_deadline=previous_deadline.isoformat() if previous_deadline else None,
            new_deadline=payload.new_deadline.isoformat(),
            reason=clean_reason or 'RFQ reopened',
        )

    db.commit()

    job_status = match_job.status if match_job else None
    if match_job and run_now:
        from app.modules.matching.service import run_matching_job

        try:
            run_matching_job(
                db.get_bind(),
                match_job.id,
                time_budget=get_settings().matching_publish_time_budget_seconds,
                restart=True,
            )
        except Exception:
            import logging
            logging.getLogger('uvicorn.error').exception('Matching after RFQ reopen failed rfq_id=%s', rfq.id)
        db.expire_all()
        job_status = db.scalar(select(Outbox.status).where(Outbox.id == match_job.id)) or job_status
        rfq = db.get(RFQ, rfq_id)

    return {
        'detail': contents(db, rfq),
        'previous_status': previous_status,
        'new_status': rfq.status,
        'quotations_preserved': quotations_count,
        'invitations_preserved': invitations_count,
        'matching_job_id': match_job.id if match_job else None,
        'matching_job_status': job_status,
    }


@router.put('/{rfq_id}/admin-edit', response_model=RFQDetail)
def admin_edit_rfq(
    rfq_id: str,
    payload: AdminRFQEditIn,
    run_now: bool = Query(True, description='Run matching immediately if open RFQ matching fields changed'),
    user: User = Depends(admin_user),
    db: Session = Depends(get_db),
):
    from .router import contents, prepare_lines

    rfq = db.scalar(select(RFQ).where(RFQ.id == rfq_id).with_for_update())
    if not rfq:
        raise HTTPException(404, 'RFQ not found')
    if db.scalar(select(Quotation.id).where(Quotation.rfq_id == rfq.id, Quotation.status == 'awarded').limit(1)):
        raise HTTPException(409, {'code': 'rfq_awarded', 'message': 'An awarded RFQ cannot be edited.'})
    current_rev = int(rfq.revision or 0)
    if payload.expected_revision != current_rev:
        raise HTTPException(409, {
            'code': 'stale_revision',
            'message': 'This RFQ changed. Reload before saving.',
            'current_revision': current_rev,
        })
    if payload.rfq.buyer_org_id != rfq.buyer_org_id:
        raise HTTPException(422, 'Cannot change RFQ organization')

    now = datetime.now(UTC)
    deadline_changed = as_utc(payload.rfq.response_deadline) != as_utc(rfq.response_deadline)
    if (rfq.status in {'draft', 'published', 'collecting_quotes', 'review'} or deadline_changed) and as_utc(payload.rfq.response_deadline) <= now:
        raise HTTPException(422, [{'loc': ['body', 'rfq', 'response_deadline'], 'msg': 'Deadline must be in the future', 'type': 'value_error'}])

    before = snapshot(db, rfq)
    old_ids = {item['id'] for item in before['items']}
    lines = prepare_lines(db, payload.rfq.items)
    submitted = [line['id'] for line in lines if line.get('id')]
    if len(submitted) != len(set(submitted)) or any(item_id not in old_ids for item_id in submitted):
        raise HTTPException(422, 'An RFQ material ID does not belong to this RFQ')
    for position, line in enumerate(lines, 1):
        line['line_number'] = position
        if not line.get('id'):
            line['id'] = str(uuid4())

    after = {
        'rfq': {field: payload.rfq.model_dump(mode='json').get(field) for field in RFQ_FIELDS},
        'items': [{**line, 'quantity': str(line['quantity'])} for line in lines],
    }
    changes = difference(before, after)
    if payload.public_display_authorized is not None and payload.public_display_authorized != bool(rfq.public_display_authorized):
        changes['fields']['public_display_authorized'] = {
            'previous': bool(rfq.public_display_authorized),
            'new': bool(payload.public_display_authorized),
        }

    has_changes = bool(
        changes['fields'] or changes['added_materials'] or changes['removed_materials'] or changes['modified_materials']
    )
    if not has_changes:
        return contents(db, rfq)

    current_items = {
        item.id: item
        for item in db.scalars(select(RFQItem).where(RFQItem.rfq_id == rfq.id, RFQItem.is_active.is_(True))).all()
    }
    new_rev = current_rev + 1

    if rfq.status != 'draft':
        _apply_quotation_review_flags(db, rfq, new_rev, changes, current_items)

    for line in lines:
        item_id = line.pop('id')
        if item_id in current_items:
            item = current_items.pop(item_id)
            for field, value in line.items():
                setattr(item, field, value)
        else:
            db.add(RFQItem(id=item_id, rfq_id=rfq.id, **line))

    for item in current_items.values():
        if rfq.status == 'draft':
            db.delete(item)
        else:
            item.is_active = False
            item.removed_at = now

    for field in RFQ_FIELDS:
        setattr(rfq, field, getattr(payload.rfq, field))
    if user.is_admin and payload.public_display_authorized is not None:
        rfq.public_display_authorized = payload.public_display_authorized
    rfq.revision = new_rev
    rfq.updated_at = now
    rfq.updated_by_user_id = user.id

    if rfq.status != 'draft':
        db.add(
            RFQRevision(
                rfq_id=rfq.id,
                number=new_rev,
                status='published',
                created_by_user_id=user.id,
                published_at=now,
                before_snapshot=before,
                after_snapshot=after,
                changes=changes,
            )
        )

    clean_reason = (payload.reason or '').strip() or None
    audit(
        db,
        user,
        'rfq.edited' if rfq.status != 'draft' else 'rfq.draft_updated',
        rfq.buyer_org_id,
        rfq.id,
        revision=new_rev,
        status=rfq.status,
        reason=clean_reason,
        changes=changes,
    )
    if 'response_deadline' in changes['fields']:
        audit(
            db,
            user,
            'rfq.deadline_changed',
            rfq.buyer_org_id,
            rfq.id,
            revision=new_rev,
            previous_deadline=changes['fields']['response_deadline']['previous'],
            new_deadline=changes['fields']['response_deadline']['new'],
            reason=clean_reason,
        )
    if changes['added_materials'] or changes['removed_materials'] or changes['modified_materials']:
        audit(
            db,
            user,
            'rfq.materials_modified',
            rfq.buyer_org_id,
            rfq.id,
            revision=new_rev,
            added=len(changes['added_materials']),
            removed=len(changes['removed_materials']),
            modified=len(changes['modified_materials']),
            reason=clean_reason,
        )

    match_job: Outbox | None = None
    if rfq.status in OPEN_STATUSES:
        if changes['matching_changed']:
            match_job = Outbox(
                event='rfq.published',
                payload={
                    'rfq_id': rfq.id,
                    'buyer_org_id': rfq.buyer_org_id,
                    'revision': new_rev,
                    'matching_item_ids': changes['matching_item_ids'],
                    'full_rematch': bool(MATCH_FIELDS & set(changes['fields'].keys())),
                    'requested_by': user.id,
                },
                dedupe_key=f'rfq-revision-match:{rfq.id}:{new_rev}',
            )
            db.add(match_job)
        if payload.notify_invited_suppliers:
            db.add(
                Outbox(
                    event='rfq.revised',
                    payload={
                        'rfq_id': rfq.id,
                        'revision': new_rev,
                        'matching_changed': changes['matching_changed'],
                        'affected_item_ids': changes['quotation_item_ids'],
                        'notify_all': bool(changes['fields'] or changes['removed_materials']),
                    },
                    dedupe_key=f'rfq-revised:{rfq.id}:{new_rev}',
                )
            )

    db.commit()

    if match_job and run_now:
        from app.modules.matching.service import run_matching_job

        try:
            run_matching_job(
                db.get_bind(),
                match_job.id,
                time_budget=get_settings().matching_publish_time_budget_seconds,
                restart=True,
            )
        except Exception:
            import logging
            logging.getLogger('uvicorn.error').exception('Matching after admin RFQ edit failed rfq_id=%s', rfq.id)
        db.expire_all()
        rfq = db.get(RFQ, rfq_id)

    return contents(db, rfq)


@router.get('/{rfq_id}/history', response_model=list[RFQHistoryEventOut])
def rfq_audit_history(
    rfq_id: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Immutable lifecycle audit history for an RFQ."""
    rfq = db.get(RFQ, rfq_id)
    if not rfq:
        raise HTTPException(404, 'RFQ not found')
    org_member(db, user, rfq.buyer_org_id, {'owner', 'manager', 'buyer'})
    events = db.scalars(
        select(AuditEvent)
        .where(AuditEvent.entity_id == rfq_id, AuditEvent.action.like('rfq.%'))
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(200)
    ).all()
    actor_ids = {ev.actor_user_id for ev in events if ev.actor_user_id}
    actors = (
        {
            row.id: (row.username, bool(row.is_admin))
            for row in db.execute(select(User.id, User.username, User.is_admin).where(User.id.in_(actor_ids))).all()
        }
        if actor_ids
        else {}
    )
    out = []
    for ev in events:
        meta = dict(ev.metadata_json or {})
        actor_info = actors.get(ev.actor_user_id) if ev.actor_user_id else None
        out.append({
            'id': ev.id,
            'action': ev.action,
            'action_label': ACTION_LABELS.get(ev.action, ev.action.replace('rfq.', '').replace('_', ' ').title()),
            'timestamp': ev.created_at,
            'actor_user_id': ev.actor_user_id,
            'actor_name': actor_info[0] if actor_info else 'System',
            'actor_is_admin': actor_info[1] if actor_info else False,
            'reason': meta.get('reason'),
            'metadata': meta,
        })
    return out
