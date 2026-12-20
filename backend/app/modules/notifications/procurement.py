"""Procurement notification preparation shared by the active delivery worker."""

from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from sqlalchemy import func, select

from app.config import get_settings
from app.models import RFQ, Capability, Category, Invitation, Organization, Outbox, Quotation, RFQItem
from app.modules.capabilities.policy import eligibility_predicates
from app.modules.notifications.service import enqueue_org_notice
from app.modules.notifications.recipients import enqueue as enqueue_rfq_notice


def context_for(db, rfq):
    base = get_settings().frontend_url.rstrip("/")
    parsed = urlsplit(base)
    if (parsed.scheme not in {"https", "http"} or not parsed.netloc or parsed.username or parsed.password
        or parsed.query or parsed.fragment or (get_settings().is_production and
        (parsed.scheme != 'https' or parsed.hostname not in {'procumaterial.com', 'www.procumaterial.com'}))):
        raise ValueError("FRONTEND_URL must be an absolute application URL")
    pairs = db.execute(
        select(RFQItem.main_category_id, RFQItem.subcategory_id).where(RFQItem.rfq_id == rfq.id,RFQItem.is_active.is_(True))
    ).all()
    ids = {value for pair in pairs for value in pair if value}
    names = dict(db.execute(select(Category.id, Category.name_en).where(Category.id.in_(ids))).all())
    categories = sorted(
        {names.get(main, "") + (" / " + names.get(sub, "") if sub else "") for main, sub in pairs}
    )
    deadline = rfq.response_deadline
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    buyer=db.get(Organization,rfq.buyer_org_id)
    return {
        "reference": rfq.reference,
        "buyer": buyer.name if rfq.public_display_authorized and buyer else "Procumaterial buyer",
        "title": rfq.project_name or rfq.title,
        "delivery_location": rfq.city,
        "deadline": deadline.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "categories": ", ".join(categories),
        "url": base + "/app/supplier/rfqs/" + rfq.id,
        "rfq_id": rfq.id,
        # Workload isolation key: one buyer's large RFQ cannot starve other organizations.
        "buyer_org_id": rfq.buyer_org_id,
    }


def persisted_eligibility(db, rfq, org_ids=None) -> dict[str, str | None]:
    """Each supplier's invitation eligibility from the persisted final matching result.

    None means eligible: a current invitable match (``eligible``/``partial``, not a
    broad-only recommendation), an active (invited/accepted) invitation and an active,
    non-suspended supplier organization. Otherwise the exact reason. Matching is never
    re-run here: when capabilities change, the matching job re-evaluates the RFQ and
    supersedes invitations of suppliers that no longer qualify, which this reads.
    """
    from app.models import RFQMatch
    from app.modules.matching.service import BROAD_ONLY_REASON, MATCHED_STATUSES

    if org_ids is None:
        org_ids = db.scalars(select(Invitation.supplier_org_id).where(Invitation.rfq_id == rfq.id)).all()
    ids = list(dict.fromkeys(org_ids))
    if not ids:
        return {}
    matches = {m.supplier_org_id: m for m in db.scalars(select(RFQMatch).where(
        RFQMatch.rfq_id == rfq.id, RFQMatch.supplier_org_id.in_(ids)))}
    invitations = {i.supplier_org_id: i for i in db.scalars(select(Invitation).where(
        Invitation.rfq_id == rfq.id, Invitation.supplier_org_id.in_(ids)))}
    orgs = {o.id: o for o in db.scalars(select(Organization).where(Organization.id.in_(ids)))}
    result = {}
    for oid in ids:
        org, match, invitation = orgs.get(oid), matches.get(oid), invitations.get(oid)
        if not org or not org.is_active:
            reason = 'inactive: Supplier organization is inactive'
        elif org.verified_status in {'rejected', 'suspended'}:
            reason = f'{org.verified_status}: Supplier organization is {org.verified_status}'
        elif not invitation:
            reason = 'not_invited: no invitation recorded for this supplier'
        elif invitation.status == 'declined':
            reason = 'invitation_declined: supplier declined this invitation'
        elif not match or not (match.status in MATCHED_STATUSES or _approved_fallback(match)):
            # The matching job's own verdict, in the format it records ("status: reason").
            detail = next((r for r in (match.reasons if match else None) or [] if isinstance(r, str)), None)
            reason = (f"{match.status}: {detail}" if match and detail else
                      f"{match.status if match else 'not_matched'}: supplier is not in the final matching result")
        elif 'broad_only' in (match.reasons or []):
            reason = BROAD_ONLY_REASON
        elif invitation.status == 'cancelled':
            reason = 'superseded: ' + (invitation.cancellation_reason or 'invitation superseded before delivery')
        elif invitation.status not in {'invited', 'accepted'}:
            reason = f'invitation_{invitation.status}: invitation is no longer active'
        else:
            reason = None
        result[oid] = reason
    return result


def _approved_fallback(match) -> bool:
    """A category fallback supplier the buyer explicitly chose to invite."""
    from app.modules.matching.hierarchical import BUYER_APPROVED_FALLBACK, POTENTIAL_STATUS
    return match.status == POTENTIAL_STATUS and BUYER_APPROVED_FALLBACK in (match.reasons or [])


def eligible_orgs(db, rfq, org_ids=None):
    """Eligible supplier ids from persisted matching results (no matching re-run)."""
    return {oid for oid, reason in persisted_eligibility(db, rfq, org_ids).items() if reason is None}


def pending_invitations(db, rfq, invitation_ids=None):
    """Invitations awaiting a response, from the persisted matching result.

    Active (invited/accepted, never cancelled or declined) invitations of suppliers that
    are currently matched, active and not suspended, with no submitted quotation. The
    buyer page, the reminder endpoint and the reminder worker all use this one query,
    so a supplier offered for a reminder is exactly a supplier the endpoint accepts.
    """
    from app.models import RFQMatch
    from app.modules.matching.service import MATCHED_STATUSES

    responded = select(Quotation.supplier_org_id).where(Quotation.rfq_id == rfq.id, Quotation.status != "draft")
    from sqlalchemy import String, and_, cast, or_
    from app.modules.matching.hierarchical import BUYER_APPROVED_FALLBACK, POTENTIAL_STATUS
    matched = select(RFQMatch.supplier_org_id).where(RFQMatch.rfq_id == rfq.id, or_(
        RFQMatch.status.in_(MATCHED_STATUSES),
        and_(RFQMatch.status == POTENTIAL_STATUS, cast(RFQMatch.reasons, String).like(f'%"{BUYER_APPROVED_FALLBACK}"%'))))
    query = (select(Invitation).join(Organization, Organization.id == Invitation.supplier_org_id).where(
        Invitation.rfq_id == rfq.id, Invitation.status.in_({"invited", "accepted"}),
        Invitation.supplier_org_id.not_in(responded), Invitation.supplier_org_id.in_(matched),
        Organization.is_active.is_(True), Organization.verified_status.not_in({"rejected", "suspended"})))
    if invitation_ids is not None:
        query = query.where(Invitation.id.in_(list(invitation_ids)))
    return db.scalars(query.order_by(Invitation.id)).all()


def pending_orgs(db, rfq):
    return [invitation.supplier_org_id for invitation in pending_invitations(db, rfq)]


def revision_notices(db, event, now):
    """Page existing invitations after matching; each destination has a revision key."""
    from app.models import RFQRevision
    rfq = db.get(RFQ, event.payload.get('rfq_id'))
    if not rfq or rfq.status not in {'published', 'collecting_quotes'}:
        event.status, event.delivery_status = 'skipped', 'rfq_closed_or_expired'
        return
    number = event.payload['revision']
    if event.payload.get('matching_changed'):
        matching = db.scalar(select(Outbox.status).where(
            Outbox.dedupe_key == f'rfq-revision-match:{rfq.id}:{number}'))
        if matching in {'failed', 'uncertain', 'skipped'}:
            event.status, event.delivery_status = 'failed', 'matching_failed'
            return
        if matching not in {'processed'}:
            event.status, event.next_attempt_at = 'pending', now + timedelta(seconds=10)
            return
    revision = db.scalar(select(RFQRevision).where(
        RFQRevision.rfq_id == rfq.id, RFQRevision.number == number))
    if not revision or revision.status != 'published':
        event.status, event.delivery_status = 'skipped', 'revision_not_published'
        return
    cursor = event.payload.get('cursor')
    query = select(Invitation).where(Invitation.rfq_id == rfq.id,
        Invitation.status.in_({'invited', 'accepted'}))
    if cursor: query = query.where(Invitation.id > cursor)
    invitations = db.scalars(query.order_by(Invitation.id).limit(101)).all()
    affected = set(event.payload.get('affected_item_ids') or [])
    for invitation in invitations[:100]:
        invited_at = invitation.created_at.replace(tzinfo=UTC) if invitation.created_at and not invitation.created_at.tzinfo else invitation.created_at
        published_at = revision.published_at.replace(tzinfo=UTC) if revision.published_at and not revision.published_at.tzinfo else revision.published_at
        if invited_at and published_at and invited_at >= published_at:
            continue  # newly eligible suppliers receive the standard invitation
        if not event.payload.get('notify_all') and not affected.intersection(invitation.matched_item_ids or []):
            continue
        if affected:
            db.add(Outbox(event='quotation.auto_prepare',
                payload={'rfq_id': rfq.id, 'revision': number, 'invitation_id': invitation.id,
                         'affected_item_ids': sorted(affected)},
                dedupe_key=f'quotation-auto-revision:{rfq.id}:{number}:{invitation.id}'))
        db.add(Outbox(event='rfq.revision.notice',
            payload={'rfq_id': rfq.id, 'revision': number, 'invitation_id': invitation.id,
                     'supplier_org_id': invitation.supplier_org_id},
            dedupe_key=f'rfq-revision-notice:{rfq.id}:{number}:{invitation.id}'))
    if len(invitations) > 100:
        event.payload = {**event.payload, 'cursor': invitations[99].id}
        event.status, event.next_attempt_at = 'pending', now


def revision_notice(db, event):
    rfq = db.get(RFQ, event.payload.get('rfq_id'))
    invitation = db.get(Invitation, event.payload.get('invitation_id'))
    if not rfq or not invitation or invitation.rfq_id != rfq.id or invitation.status not in {'invited', 'accepted'}:
        event.status, event.delivery_status = 'skipped', 'invitation_not_active'
        return
    if persisted_eligibility(db, rfq, [invitation.supplier_org_id])[invitation.supplier_org_id]:
        event.status, event.delivery_status = 'skipped', 'supplier_not_eligible'
        return
    number = event.payload['revision']
    enqueue_rfq_notice(db, org_id=invitation.supplier_org_id, template='rfq_revision',
        context={**context_for(db, rfq), 'org_id': invitation.supplier_org_id,
                 'notice_key': f'rfq_revision:{rfq.id}:{number}', 'revision': number},
        source_key=f'rfq-revision:{rfq.id}:{number}:{invitation.id}')


def prepare(db, event):
    from app.worker import PermanentOutboxError

    rfq = db.get(RFQ, event.payload.get("rfq_id"))
    if not rfq:
        raise PermanentOutboxError("RFQ no longer exists")
    deadline = rfq.response_deadline
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    if rfq.status not in {"published", "collecting_quotes"} or deadline <= datetime.now(UTC):
        event.status = "skipped"
        event.delivery_status = "rfq_closed_or_expired"
        return
    context = context_for(db, rfq)
    if event.event == "rfq.invitation":
        invitation = db.get(Invitation, event.payload.get("invitation_id"))
        org = db.get(Organization, event.payload.get("supplier_org_id"))
        if not invitation or not org or invitation.rfq_id != rfq.id or invitation.supplier_org_id != org.id:
            raise PermanentOutboxError("Invalid invitation notification target")
        # Persisted final matching result only; matching is not re-run per notification.
        reason = persisted_eligibility(db, rfq, [org.id])[org.id]
        if reason:
            event.status = "skipped"
            event.delivery_status = "eligibility_review_required"
            event.payload = {**event.payload, "eligibility_reason": reason[:500]}
            return
        from app.modules.procurement.portal import matched_item_ids
        quote=db.scalar(select(Quotation).where(Quotation.invitation_id==invitation.id))
        from app.models import QuoteLine
        quoted=set(db.scalars(select(QuoteLine.rfq_item_id).where(QuoteLine.quotation_id==quote.id))) if quote else set()
        scope=matched_item_ids(db,invitation)
        missing_query=select(RFQItem.description).where(RFQItem.rfq_id==rfq.id,RFQItem.is_active.is_(True),RFQItem.id.not_in(quoted))
        missing=db.scalars(missing_query.where(RFQItem.id.in_(scope)) if scope else missing_query).all()
        pricing_message=('Your quotation is prepared from your saved prices. Open the secure link, review and approve it.' if quote and quote.status=='draft' else
            'Your quotation has been submitted.' if quote else 'Open the secure link to enter your prices.')
        if missing:pricing_message+=' Prices needed for: '+', '.join(missing[:10])+(f' (+{len(missing)-10} more)' if len(missing)>10 else '')
        enqueue_rfq_notice(
            db,
            org_id=org.id,
            template="rfq_invitation",
            context={**context, "supplier_name": org.name, "org_id": org.id,
                     "invitation_id": invitation.id,"pricing_message":pricing_message,
                     "matched_count": len(matched_item_ids(db, invitation)) or len(missing),
                     # One invitation per destination per RFQ, whatever re-queued it.
                     "notice_key": f"rfq_invitation:{rfq.id}"},
            source_key=f"rfq-invitation:{invitation.id}",
        )
    else:
        selected=event.payload.get('invitation_ids')
        targets=None if selected is None else set(db.scalars(select(Invitation.supplier_org_id).where(
            Invitation.rfq_id==rfq.id,Invitation.id.in_(selected))).all())
        now=datetime.now(UTC)
        cooldown=timedelta(hours=get_settings().rfq_reminder_cooldown_hours)
        for pending in pending_invitations(db, rfq):
            org_id=pending.supplier_org_id
            if targets is not None and org_id not in targets:continue
            if targets is None:
                # Automatic deadline reminder: honour the same per-supplier cooldown as
                # manual reminders, so a supplier just reminded is not reminded twice.
                last=pending.last_reminded_at
                if last and (last.replace(tzinfo=UTC) if last.tzinfo is None else last)+cooldown>now:continue
                pending.last_reminded_at=now;pending.reminder_count=(pending.reminder_count or 0)+1
            queue_in_app(db,event,org_id,'deadline_reminder',f'Procumaterial: {rfq.reference} response deadline is approaching.')
            enqueue_rfq_notice(
                db,
                org_id=org_id,
                template="deadline_reminder",
                context={**context, "org_id": org_id, "notice_key": f"deadline_reminder:{rfq.id}:{event.id}"},
                source_key=f"rfq-reminder:{event.id}:{org_id}",
            )


ACTIVE_RFQ_STATUSES = frozenset({"published", "collecting_quotes"})
# Jobs that would invite, remind or draft quotations for an RFQ.
RFQ_SOLICITATION_EVENTS = ("rfq.published", "rfq.invitation", "rfq.deadline.reminder", "quotation.auto_prepare", "rfq.revised", "rfq.revision.notice")
RFQ_SOLICITATION_TEMPLATES = ("rfq_invitation", "deadline_reminder", "rfq_revision")


def rfq_solicitation_state(rfq, now=None):
    """(open, reason_code, message): whether an RFQ may still invite, remind or auto-quote."""
    now = now or datetime.now(UTC)
    deadline = rfq.response_deadline
    if deadline.tzinfo is None:
        deadline = deadline.replace(tzinfo=UTC)
    if rfq.status == "cancelled":
        return False, "rfq_cancelled", "This RFQ was cancelled. Reminders are no longer available."
    if rfq.status == "closed":
        return False, "rfq_closed", "This RFQ is closed. Reminders are no longer available."
    if rfq.status == "expired" or (rfq.status in ACTIVE_RFQ_STATUSES and deadline <= now):
        return False, "rfq_expired", "The RFQ response deadline has passed. Reminders are no longer available."
    if rfq.status not in ACTIVE_RFQ_STATUSES:
        return False, "rfq_not_active", f"Reminders are only available for published RFQs (current status: {rfq.status})."
    return True, None, None


def cancel_unsent_rfq_jobs(db, rfq, reason):
    """Stop queued, never-submitted invitation/reminder/quotation work for a finished RFQ.

    Rows are kept (status 'skipped' with the reason) so delivery and audit history stay
    complete. Messages already handed to a provider (delivery_status set, awaiting a
    report) are left alone: their delivery status must still be reconciled.
    """
    cancelled = 0
    for event in db.scalars(select(Outbox).where(
            Outbox.event.in_(RFQ_SOLICITATION_EVENTS), Outbox.status.in_({"pending", "retry"}),
            Outbox.payload["rfq_id"].as_string() == rfq.id).with_for_update(skip_locked=True)):
        event.status, event.delivery_status, event.next_attempt_at = "skipped", reason, None
        cancelled += 1
    for event in db.scalars(select(Outbox).where(
            Outbox.event == "notification.delivery", Outbox.status.in_({"pending", "retry"}),
            Outbox.delivery_status.is_(None),
            Outbox.payload["context"]["rfq_id"].as_string() == rfq.id,
            Outbox.payload["template"].as_string().in_(RFQ_SOLICITATION_TEMPLATES)).with_for_update(skip_locked=True)):
        event.status, event.delivery_status, event.next_attempt_at = "skipped", reason, None
        event.secret_ciphertext = None
        cancelled += 1
    return cancelled


def schedule_reminders(db, now):
    due = db.scalars(
        select(RFQ)
        .where(
            RFQ.status.in_({"published", "collecting_quotes"}),
            RFQ.response_deadline > now,
            RFQ.response_deadline <= now + timedelta(hours=24),
        )
        .with_for_update(skip_locked=True)
    ).all()
    queued = 0
    for rfq in due:
        key = f"rfq-deadline-24h:{rfq.id}"
        recent = db.scalar(
            select(Outbox.id)
            .where(
                Outbox.event == "rfq.deadline.reminder",
                Outbox.payload["rfq_id"].as_string() == rfq.id,
                Outbox.created_at > now - timedelta(hours=24),
            )
            .limit(1)
        )
        if recent or db.scalar(select(Outbox.id).where(Outbox.dedupe_key == key)):
            continue
        db.add(Outbox(event="rfq.deadline.reminder", payload={"rfq_id": rfq.id}, dedupe_key=key))
        queued += 1
    if queued:
        db.commit()
    return queued


def quotation_notice(db, event):
    from app.worker import PermanentOutboxError

    quote = db.get(Quotation, event.payload.get("quotation_id"))
    rfq = db.get(RFQ, event.payload.get("rfq_id"))
    if not quote or not rfq or quote.rfq_id != rfq.id or quote.status == "draft":
        raise PermanentOutboxError("Invalid quotation notification target")
    supplier = db.get(Organization, quote.supplier_org_id)
    supplier_name = supplier.name if supplier else "Supplier"
    terms = quote.commercial_terms or {}
    quotation_ref = terms.get("quotation_reference") or f"QT-{quote.id[:8].upper()}"
    base = get_settings().frontend_url.rstrip("/")
    for org_id, role, template in (
        (rfq.buyer_org_id, "buyer", "quotation_submitted"),
        (quote.supplier_org_id, "supplier", "quotation_confirmation"),
    ):
        queue_in_app(db, event, org_id, template, f'Procumaterial: {rfq.reference} quotation {quotation_ref} from {supplier_name}.')
        enqueue_org_notice(
            db,
            org_id=org_id,
            template=template,
            context={
                "reference": rfq.reference,
                "title": rfq.project_name or rfq.title,
                "quotation_id": quote.id,
                "quotation_reference": quotation_ref,
                "supplier_name": supplier_name,
                "submission_source": quote.submission_source,
                "attach_quotation_pdf": True,
                "org_id": org_id,
                "rfq_id": rfq.id,
                "url": base + f"/app/{role}/quote/{quote.id}",
            },
            source_key=f"quotation-submitted:{quote.id}:{event.payload.get('quotation_revision', 1)}:{role}",
        )


def queue_in_app(db, event, org_id, template, message):
    from app.models import AccountPreference, Member, Notification, User
    recipients=db.scalars(select(User.id).join(Member,Member.user_id==User.id).where(Member.organization_id==org_id,User.is_active.is_(True))).all()
    for user_id in recipients:
        prefs=db.get(AccountPreference,user_id)
        if prefs and (not prefs.in_app_enabled or not prefs.events.get(template,True)):continue
        existing=db.scalar(select(Notification.id).where(Notification.delivery_outbox_id==event.id,Notification.recipient_user_id==user_id,Notification.channel=='in_app',Notification.event==template))
        if not existing:
            db.add(Notification(recipient_user_id=user_id,event=template,message=message,channel='in_app',status='delivered',delivery_outbox_id=event.id))
    db.flush()


def company_notice(db, event):
    from app.worker import PermanentOutboxError
    org=db.get(Organization,event.payload.get('org_id'))
    if not org or not org.is_active:
        raise PermanentOutboxError('Organization notification target no longer exists')
    enqueue_org_notice(db,org_id=org.id,template='verification_updated',context={'org_id':org.id,'status':str(event.payload.get('status','updated'))},source_key=f'verification-update:{event.id}')
    queue_in_app(db,event,org.id,'verification_updated','Your company verification status was updated.')


def invitation_response_notice(db, event):
    from app.worker import PermanentOutboxError
    rfq = db.get(RFQ, event.payload.get('rfq_id'))
    inv = db.get(Invitation, event.payload.get('invitation_id'))
    supplier = db.get(Organization, event.payload.get('supplier_org_id'))
    action = str(event.payload.get('action') or '')
    if not rfq or not inv or not supplier or action not in {'accept', 'decline'}:
        raise PermanentOutboxError('Invalid invitation response notification target')
    template = 'rfq_invitation_accepted' if action == 'accept' else 'rfq_invitation_declined'
    base = get_settings().frontend_url.rstrip('/')
    queue_in_app(
        db, event, rfq.buyer_org_id, template,
        f'Procumaterial: {supplier.name} {action}ed invitation for {rfq.reference}.',
    )
    enqueue_org_notice(
        db,
        org_id=rfq.buyer_org_id,
        template=template,
        context={
            'reference': rfq.reference,
            'title': rfq.project_name or rfq.title,
            'supplier_name': supplier.name,
            'org_id': rfq.buyer_org_id,
            'url': f'{base}/app/buyer/rfqs/{rfq.id}',
        },
        source_key=f'rfq-invitation-responded:{inv.id}:{action}',
    )


def rfq_status_notice(db, event):
    from app.worker import PermanentOutboxError
    rfq = db.get(RFQ, event.payload.get('rfq_id'))
    if not rfq:
        raise PermanentOutboxError('RFQ no longer exists')
    status = str(event.payload.get('status') or rfq.status)
    base = get_settings().frontend_url.rstrip('/')
    supplier_org_ids = db.scalars(
        select(Invitation.supplier_org_id).where(
            Invitation.rfq_id == rfq.id,
            Invitation.status != 'declined',
        )
    ).all()
    reopen_count = event.payload.get('reopen_count')
    source_suffix = f':{reopen_count}' if reopen_count is not None else ''
    for org_id in supplier_org_ids:
        queue_in_app(
            db, event, org_id, 'rfq_status_updated',
            f'Procumaterial: RFQ {rfq.reference} status is now {status}.',
        )
        enqueue_org_notice(
            db,
            org_id=org_id,
            template='rfq_status_updated',
            context={
                'reference': rfq.reference,
                'title': rfq.project_name or rfq.title,
                'status': status,
                'org_id': org_id,
                'url': f'{base}/app/supplier/rfqs/{rfq.id}',
            },
            source_key=f'rfq-status:{rfq.id}:{status}{source_suffix}:{org_id}',
        )


def account_approved_notice(db, event):
    from app.models import AccountPreference, Notification, User
    from app.modules.notifications.service import queue_delivery
    from app.worker import PermanentOutboxError
    user = db.get(User, event.payload.get('user_id'))
    if not user or not user.is_active:
        raise PermanentOutboxError('Approved account target no longer exists')
    base = get_settings().frontend_url.rstrip('/')
    prefs = db.get(AccountPreference, user.id)
    if not prefs or (prefs.in_app_enabled and prefs.events.get('account_approved', True)):
        existing = db.scalar(
            select(Notification.id).where(
                Notification.delivery_outbox_id == event.id,
                Notification.recipient_user_id == user.id,
                Notification.channel == 'in_app',
                Notification.event == 'account_approved',
            )
        )
        if not existing:
            db.add(Notification(
                recipient_user_id=user.id,
                event='account_approved',
                message='Your Procumaterial account has been approved.',
                channel='in_app',
                status='delivered',
                delivery_outbox_id=event.id,
            ))
    context = {
        'url': f'{base}/app',
        'approval_method': str(event.payload.get('approval_method') or ''),
    }
    if user.email and user.email_verified and user.email_notifications_enabled:
        queue_delivery(
            db, user_id=user.id, channel='email', template='account_approved',
            context=context, dedupe_key=f'account-approved:{user.id}:email',
        )
    if user.phone_verified and user.sms_notifications_enabled:
        queue_delivery(
            db, user_id=user.id, channel='sms', template='account_approved',
            context=context, dedupe_key=f'account-approved:{user.id}:sms',
        )
