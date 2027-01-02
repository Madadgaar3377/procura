"""Read-only Audit Log enrichment, entity resolution, sensitive-data redaction, and activity details."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    Capability,
    Category,
    ContactInquiry,
    ImportBatch,
    Invitation,
    Material,
    MaterialRevision,
    Organization,
    Outbox,
    Quotation,
    RFQ,
    User,
)

SENSITIVE_KEYS = frozenset({
    'password', 'password_hash', 'new_password', 'old_password',
    'token', 'access_token', 'refresh_token', 'invitation_token',
    'secret', 'secret_ciphertext', 'api_key', 'authorization',
    'cookie', 'cookies', 'otp', 'code_hash', 'credential',
    'private_key', 'ssn', 'field_encryption_key',
})

ACTION_LABELS: dict[str, str] = {
    'material.group_saved': 'Material group saved',
    'material.created': 'Material created',
    'material.updated': 'Material updated',
    'material.archived': 'Material archived',
    'material.restored': 'Material restored',
    'category.created': 'Category created',
    'category.updated': 'Category updated',
    'category.archived': 'Category archived',
    'category.restored': 'Category restored',
    'category.deleted': 'Category deleted',
    'category.duplicates_merged': 'Category duplicates merged',
    'category.review_approved': 'Category review approved',
    'category.review_reclassified': 'Category reclassified',
    'category.review_retained_empty': 'Empty category retained',
    'rfq.created': 'RFQ created',
    'rfq.draft_updated': 'RFQ draft updated',
    'rfq.published': 'RFQ published',
    'rfq.edited': 'RFQ edited',
    'rfq.closed': 'RFQ closed',
    'rfq.cancelled': 'RFQ cancelled',
    'rfq.reopened': 'RFQ reopened',
    'rfq.deadline_changed': 'RFQ deadline changed',
    'rfq.materials_modified': 'RFQ materials modified',
    'admin.user_created': 'User created',
    'admin.user_updated': 'User updated',
    'admin.user_deleted': 'User deleted',
    'admin.user_approved': 'User approved',
    'admin.user_rejected': 'User rejected',
    'admin.settings_updated': 'Platform settings updated',
    'auth.login_succeeded': 'User signed in',
    'auth.login_failed': 'Sign-in failed',
    'auth.password_changed': 'Password changed',
    'auth.password_change_failed': 'Password change failed',
    'supplier.capability_reviewed': 'Supplier capability reviewed',
    'supplier.capability_confirmed': 'Supplier capability confirmed',
}


def redact_sensitive(value: Any) -> Any:
    """Recursively mask sensitive fields before returning audit metadata or payloads."""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key_norm = str(k).strip().casefold()
            if key_norm in SENSITIVE_KEYS or any(tok in key_norm for tok in ('password', 'secret', 'token', 'api_key', 'ciphertext', 'credential')):
                out[k] = '[REDACTED]'
            else:
                out[k] = redact_sensitive(v)
        return out
    if isinstance(value, list):
        return [redact_sensitive(item) for item in value]
    return value


def format_action_label(action: str) -> str:
    if action in ACTION_LABELS:
        return ACTION_LABELS[action]
    parts = action.replace('_', ' ').split('.')
    return ' · '.join(p.strip().capitalize() for p in parts if p.strip()) or action


def infer_entity_type(action: str, entity_id: str | None) -> str | None:
    if not entity_id:
        return None
    prefix = action.split('.', 1)[0].lower()
    if action == 'material.group_saved':
        return 'category'
    if prefix in {'material', 'materials'}:
        return 'material'
    if prefix in {'category', 'categories'}:
        return 'category'
    if prefix in {'rfq', 'rfqs'}:
        return 'rfq'
    if prefix in {'quotation', 'quotations'}:
        return 'quotation'
    if prefix in {'invitation', 'invitations'}:
        return 'invitation'
    if prefix in {'organization', 'org', 'company', 'buyer'}:
        return 'organization'
    if prefix in {'supplier', 'capability'}:
        return 'capability' if 'capability' in action else 'organization'
    if prefix in {'admin', 'auth'} and 'user' in action:
        return 'user'
    if prefix == 'auth' and ('login' in action or 'password' in action or 'avatar' in action or 'email' in action or 'phone_verified' in action):
        return 'user'
    if prefix == 'contact':
        return 'contact_inquiry'
    if 'import' in prefix or 'import' in action:
        return 'import_batch'
    if prefix == 'notification':
        return 'outbox'
    return prefix


def resolve_execution_status(action: str, metadata: dict[str, Any]) -> str:
    """Determine outcome strictly from recorded evidence without guessing from action name alone."""
    meta_status = str(metadata.get('status') or metadata.get('outcome') or metadata.get('delivery_status') or '').strip().lower()
    http_status = metadata.get('http_status') or metadata.get('status_code')

    if metadata.get('error') or metadata.get('error_message') or metadata.get('failure_reason') or action.endswith('_failed'):
        return 'failed'
    if isinstance(http_status, int) and http_status >= 400:
        return 'failed'
    if meta_status in {'failed', 'error', 'rejected', 'bounced', 'undelivered'}:
        return 'failed'
    if meta_status in {'pending', 'queued', 'processing', 'awaiting_status', 'in_progress'}:
        return 'pending'
    if meta_status in {'success', 'succeeded', 'completed', 'approved', 'delivered', 'processed', 'sent', 'cancelled', 'closed', 'published', 'reopened'}:
        return 'success'
    if isinstance(http_status, int) and 200 <= http_status < 400:
        return 'success'

    # Committed state-transition audit events written inside DB transactions represent completed operations
    committed_verbs = (
        '.created', '.updated', '.saved', '.group_saved', '.archived', '.restored',
        '.deleted', '.duplicates_merged', '.approved', '.rejected', '.cancelled',
        '.closed', '.reopened', '.published', '.completed', '.verified', '.confirmed',
        '.succeeded', '.login_succeeded', '.changed', '.reviewed', '.assigned',
    )
    if any(action.endswith(verb) for verb in committed_verbs):
        return 'success'
    return 'unknown'


def _entity_route(entity_type: str | None, entity_id: str | None, org: Organization | None = None) -> str | None:
    if not entity_type or not entity_id:
        return None
    if entity_type == 'rfq':
        return f'/app/admin/rfqs/{entity_id}'
    if entity_type == 'category':
        return '/app/admin/categories'
    if entity_type == 'material':
        return '/app/admin/materials'
    if entity_type == 'organization':
        if org and org.is_buyer and not org.is_supplier:
            return '/app/admin/buyers'
        return '/app/admin/suppliers'
    if entity_type == 'capability':
        return '/app/admin/suppliers'
    if entity_type == 'user':
        return '/app/admin/users'
    if entity_type == 'import_batch':
        return '/app/admin/bulk-import'
    if entity_type == 'contact_inquiry':
        return '/app/admin/contact-inquiries'
    if entity_type == 'quotation':
        return '/app/admin/quotations'
    if entity_type == 'outbox':
        return '/app/admin/notifications'
    return None


def _batch_resolve_entities(db: Session, events: list[AuditEvent]) -> dict[str, Any]:
    actor_ids = {e.actor_user_id for e in events if e.actor_user_id}
    org_ids = {e.org_id for e in events if e.org_id}
    by_type: dict[str, set[str]] = {}
    for e in events:
        etype = infer_entity_type(e.action, e.entity_id)
        if etype and e.entity_id:
            by_type.setdefault(etype, set()).add(e.entity_id)
            if etype == 'organization':
                org_ids.add(e.entity_id)
            elif etype == 'user':
                actor_ids.add(e.entity_id)

    users = {u.id: u for u in db.scalars(select(User).where(User.id.in_(actor_ids))).all()} if actor_ids else {}
    orgs = {o.id: o for o in db.scalars(select(Organization).where(Organization.id.in_(org_ids))).all()} if org_ids else {}
    categories = {c.id: c for c in db.scalars(select(Category).where(Category.id.in_(by_type.get('category', set())))).all()} if by_type.get('category') else {}
    parent_ids = {c.parent_id for c in categories.values() if c.parent_id and c.parent_id not in categories}
    if parent_ids:
        categories.update({c.id: c for c in db.scalars(select(Category).where(Category.id.in_(parent_ids))).all()})

    materials = {m.id: m for m in db.scalars(select(Material).where(Material.id.in_(by_type.get('material', set())))).all()} if by_type.get('material') else {}
    rfqs = {r.id: r for r in db.scalars(select(RFQ).where(RFQ.id.in_(by_type.get('rfq', set())))).all()} if by_type.get('rfq') else {}
    batches = {b.id: b for b in db.scalars(select(ImportBatch).where(ImportBatch.id.in_(by_type.get('import_batch', set())))).all()} if by_type.get('import_batch') else {}
    inquiries = {i.id: i for i in db.scalars(select(ContactInquiry).where(ContactInquiry.id.in_(by_type.get('contact_inquiry', set())))).all()} if by_type.get('contact_inquiry') else {}
    quotations = {q.id: q for q in db.scalars(select(Quotation).where(Quotation.id.in_(by_type.get('quotation', set())))).all()} if by_type.get('quotation') else {}
    capabilities = {c.id: c for c in db.scalars(select(Capability).where(Capability.id.in_(by_type.get('capability', set())))).all()} if by_type.get('capability') else {}

    return {
        'users': users,
        'orgs': orgs,
        'categories': categories,
        'materials': materials,
        'rfqs': rfqs,
        'batches': batches,
        'inquiries': inquiries,
        'quotations': quotations,
        'capabilities': capabilities,
    }


def _resolve_one_entity(resolved: dict[str, Any], etype: str | None, eid: str | None, org_id: str | None) -> tuple[str | None, bool, str | None]:
    if not etype or not eid:
        return None, False, None
    org = resolved['orgs'].get(org_id) if org_id else None
    if etype == 'category':
        cat = resolved['categories'].get(eid)
        if not cat:
            return None, False, None
        parent = resolved['categories'].get(cat.parent_id) if cat.parent_id else None
        name = f'{parent.name_en} / {cat.name_en}' if parent else cat.name_en
        return name, True, _entity_route(etype, eid, org)
    if etype == 'material':
        mat = resolved['materials'].get(eid)
        return (mat.name_en, True, _entity_route(etype, eid, org)) if mat else (None, False, None)
    if etype == 'rfq':
        rfq = resolved['rfqs'].get(eid)
        return (f'{rfq.reference} — {rfq.title}', True, _entity_route(etype, eid, org)) if rfq else (None, False, None)
    if etype == 'organization':
        target_org = resolved['orgs'].get(eid)
        return (target_org.name, True, _entity_route(etype, eid, target_org)) if target_org else (None, False, None)
    if etype == 'user':
        u = resolved['users'].get(eid)
        return ((u.username or u.email or u.phone), True, _entity_route(etype, eid, org)) if u else (None, False, None)
    if etype == 'import_batch':
        b = resolved['batches'].get(eid)
        return (f'{b.filename} ({b.kind})', True, _entity_route(etype, eid, org)) if b else (None, False, None)
    if etype == 'contact_inquiry':
        inq = resolved['inquiries'].get(eid)
        return (f'{inq.name} — {inq.company}', True, _entity_route(etype, eid, org)) if inq else (None, False, None)
    if etype == 'quotation':
        q = resolved['quotations'].get(eid)
        return (f'Quotation {q.id[:8]} ({q.status})', True, _entity_route(etype, eid, org)) if q else (None, False, None)
    if etype == 'capability':
        cap = resolved['capabilities'].get(eid)
        return (f'Capability ({cap.city})', True, _entity_route(etype, eid, org)) if cap else (None, False, None)
    return None, False, None


def enrich_audit_list(db: Session, events: list[AuditEvent]) -> list[dict[str, Any]]:
    """Batch-enrich AuditEvent rows with actor, org, entity display names, routes, and status."""
    resolved = _batch_resolve_entities(db, events)
    items: list[dict[str, Any]] = []
    for ev in events:
        meta = redact_sensitive(ev.metadata_json or {})
        actor = resolved['users'].get(ev.actor_user_id) if ev.actor_user_id else None
        org = resolved['orgs'].get(ev.org_id) if ev.org_id else None
        etype = infer_entity_type(ev.action, ev.entity_id)
        ename, eavail, eroute = _resolve_one_entity(resolved, etype, ev.entity_id, ev.org_id)
        items.append({
            'id': ev.id,
            'created_at': ev.created_at,
            'action': ev.action,
            'action_label': format_action_label(ev.action),
            'actor_user_id': ev.actor_user_id,
            'actor_name': (actor.username or actor.email or actor.phone) if actor else None,
            'org_id': ev.org_id,
            'org_name': org.name if org else None,
            'entity_id': ev.entity_id,
            'entity_type': etype,
            'entity_display_name': ename,
            'entity_available': eavail,
            'entity_route': eroute,
            'execution_status': resolve_execution_status(ev.action, meta),
            'metadata_json': meta,
        })
    return items


def get_audit_event_detail(db: Session, event_id: str) -> dict[str, Any]:
    """Return full read-only detail for one AuditEvent without fabricating missing data."""
    ev = db.get(AuditEvent, event_id)
    if not ev:
        raise HTTPException(404, 'Audit event not found')
    summary = enrich_audit_list(db, [ev])[0]
    meta = summary['metadata_json']

    # Request details (only if recorded in metadata)
    http_method = meta.get('http_method') or meta.get('method')
    request_path = meta.get('request_path') or meta.get('path') or meta.get('endpoint')
    request_id = meta.get('request_id') or meta.get('correlation_id')
    request_params = meta.get('request_params') or meta.get('params')
    request_body = meta.get('request_body') or meta.get('payload')
    related_record_ids = {
        k: meta[k]
        for k in ('rfq_id', 'quotation_id', 'invitation_id', 'category_id', 'material_id', 'batch_id', 'archived_ids', 'canonical_id')
        if k in meta and meta[k] is not None
    }
    request_recorded = any(v is not None for v in (http_method, request_path, request_id, request_params, request_body))

    # Response details
    http_status = meta.get('http_status') or meta.get('status_code')
    response_body = meta.get('response_body')
    response_message = meta.get('response_message') or meta.get('message')
    duration_ms = meta.get('duration_ms')
    response_recorded = any(v is not None for v in (http_status, response_body, response_message, duration_ms))

    # Error details
    error_message = meta.get('error_message') or meta.get('error')
    error_type = meta.get('error_type')
    failure_reason = meta.get('failure_reason') or meta.get('reason') if summary['execution_status'] == 'failed' else None
    validation_errors = meta.get('validation_errors')
    service_errors = meta.get('service_errors')

    # Changes
    previous_values = meta.get('before') or meta.get('previous') or meta.get('previous_values')
    updated_values = meta.get('after') or meta.get('new') or meta.get('updated_values') or meta.get('changes')
    created_records = meta.get('created_records')
    updated_records = meta.get('updated_records')

    related_entities: list[dict[str, Any]] = []
    if summary['entity_id'] and summary['entity_display_name']:
        related_entities.append({
            'type': summary['entity_type'],
            'id': summary['entity_id'],
            'name': summary['entity_display_name'],
            'route': summary['entity_route'],
        })

    merge_info: dict[str, Any] | None = None
    if ev.action == 'category.duplicates_merged':
        archived_ids = list(meta.get('archived_ids') or [])
        cats = {c.id: c for c in db.scalars(select(Category).where(Category.id.in_(archived_ids))).all()} if archived_ids else {}
        merge_info = {
            'destination_id': ev.entity_id,
            'destination_name': summary['entity_display_name'],
            'archived_sources': [
                {'id': cid, 'name': cats[cid].name_en if cid in cats else None, 'active': cats[cid].active if cid in cats else None}
                for cid in archived_ids
            ],
            'references_moved': meta.get('references_moved'),
        }

    legacy_group_info: dict[str, Any] | None = None
    if ev.action == 'material.group_saved' and ev.entity_id:
        cat = db.get(Category, ev.entity_id)
        parent = db.get(Category, cat.parent_id) if cat and cat.parent_id else None
        window_start = ev.created_at - timedelta(minutes=2)
        window_end = ev.created_at + timedelta(minutes=2)
        revs = db.execute(
            select(MaterialRevision, Material)
            .join(Material, Material.id == MaterialRevision.material_id)
            .where(
                Material.category_id == ev.entity_id,
                MaterialRevision.created_at >= window_start,
                MaterialRevision.created_at <= window_end,
            )
            .order_by(MaterialRevision.created_at.asc())
            .limit(50)
        ).all()
        candidate_materials = [
            {
                'id': mat.id,
                'name_en': mat.name_en,
                'unit': mat.unit,
                'active': mat.active,
                'revision_action': rev.action,
                'created_at': rev.created_at,
            }
            for rev, mat in revs
        ]
        # Check if this category was involved in any merge events
        merge_events = db.scalars(
            select(AuditEvent)
            .where(AuditEvent.action == 'category.duplicates_merged')
            .order_by(AuditEvent.created_at.desc())
            .limit(100)
        ).all()
        category_merges = [
            {
                'audit_id': me.id,
                'created_at': me.created_at,
                'destination_id': me.entity_id,
                'archived_ids': (me.metadata_json or {}).get('archived_ids', []),
            }
            for me in merge_events
            if me.entity_id == ev.entity_id or ev.entity_id in ((me.metadata_json or {}).get('archived_ids') or [])
        ]
        legacy_group_info = {
            'is_legacy_category_scoped': True,
            'category_id': ev.entity_id,
            'category_name': cat.name_en if cat else None,
            'category_active': cat.active if cat else None,
            'parent_category_id': parent.id if parent else None,
            'parent_category_name': parent.name_en if parent else None,
            'created_count': meta.get('created'),
            'reused_count': meta.get('reused'),
            'note': 'Legacy group-save events store the leaf category ID and created/reused counts rather than a dedicated group ID.',
            'nearby_material_revisions': candidate_materials,
            'related_category_merges': category_merges,
        }

    return {
        **summary,
        'request_details': {
            'recorded': request_recorded,
            'http_method': http_method,
            'request_path': request_path,
            'request_id': request_id,
            'request_params': request_params,
            'request_body': request_body,
            'related_record_ids': related_record_ids,
        },
        'response_details': {
            'recorded': response_recorded,
            'execution_status': summary['execution_status'],
            'http_status': http_status,
            'response_body': response_body,
            'response_message': response_message,
            'duration_ms': duration_ms,
        },
        'error_details': {
            'has_error': any(v is not None for v in (error_message, error_type, failure_reason, validation_errors, service_errors)),
            'error_message': error_message,
            'error_type': error_type,
            'failure_reason': failure_reason,
            'validation_errors': validation_errors,
            'service_errors': service_errors,
        },
        'changes': {
            'previous_values': previous_values,
            'updated_values': updated_values,
            'created_records': created_records,
            'updated_records': updated_records,
            'related_entities': related_entities,
            'merge_info': merge_info,
            'legacy_group_info': legacy_group_info,
        },
    }
