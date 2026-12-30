"""Comprehensive tests for Admin RFQ Edit, Reopen, and Lifecycle Management."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import (
    AuditEvent,
    Capability,
    Category,
    Invitation,
    Material,
    MeasurementUnit,
    Member,
    Organization,
    Outbox,
    Quotation,
    QuotationRevision,
    QuoteLine,
    RFQ,
    RFQItem,
    RFQRevision,
    SupplierProduct,
    User,
)
from app.modules.matching.router import router as matching_router
from app.modules.quotations.router import router as quotations_router
from app.modules.rfqs.public import router as public_rfq_router
from app.modules.rfqs.router import router as rfq_router
from app.security import current_user


@pytest.fixture
def env():
    engine = create_engine('sqlite:///:memory:', poolclass=StaticPool, connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    actor = ['admin']

    with sessions() as db:
        db.add_all([
            User(id='admin', username='admin_user', phone='+966500000001', password_hash='x', is_active=True, is_admin=True),
            User(id='admin2', username='admin_user_2', phone='+966500000002', password_hash='x', is_active=True, is_admin=True),
            User(id='buyer', username='buyer_user', phone='+966500000003', password_hash='x', is_active=True, is_admin=False),
            User(id='sup1', username='supplier_1', phone='+966500000004', password_hash='x', is_active=True, is_admin=False),
            User(id='sup2', username='supplier_2', phone='+966500000005', password_hash='x', is_active=True, is_admin=False),
        ])
        db.add_all([
            Organization(id='buyer-org', name='Buyer Co', name_normalized='buyer co', city='Riyadh', is_buyer=True, is_supplier=False, is_active=True),
            Organization(id='sup1-org', name='Supplier One', name_normalized='supplier one', city='Riyadh', is_buyer=False, is_supplier=True, verified_status='verified', is_active=True),
            Organization(id='sup2-org', name='Supplier Two', name_normalized='supplier two', city='Riyadh', is_buyer=False, is_supplier=True, verified_status='verified', is_active=True),
        ])
        db.flush()
        db.add_all([
            Member(user_id='buyer', organization_id='buyer-org', role='owner'),
            Member(user_id='sup1', organization_id='sup1-org', role='owner'),
            Member(user_id='sup2', organization_id='sup2-org', role='owner'),
        ])
        db.add_all([
            Category(id='main-pl', code='PL', name_en='Plumbing', name_ar='السباكة', normalized_name='plumbing', active=True),
            Category(id='sub-pipes', code='PI', name_en='Pipes', name_ar='الأنابيب', parent_id='main-pl', normalized_name='pipes', active=True),
        ])
        db.flush()
        db.add_all([
            Material(id='mat-pipe', code='PIPE-001', name_en='Ductile Iron Pipe', normalized_description='ductile iron pipe', category_id='sub-pipes', main_category_id='main-pl', subcategory_id='sub-pipes', unit='M', discipline='Mechanical', active=True),
            Material(id='mat-valve', code='VALVE-001', name_en='Gate Valve', normalized_description='gate valve', category_id='sub-pipes', main_category_id='main-pl', subcategory_id='sub-pipes', unit='NO.', discipline='Mechanical', active=True),
        ])
        db.add_all([
            MeasurementUnit(code='M', name_en='Meter', active=True),
            MeasurementUnit(code='NO.', name_en='Number', active=True),
        ])
        db.add_all([
            Capability(org_id='sup1-org', category_id='sub-pipes', city='Riyadh', confirmed=True, accepts_rfqs=True, eligibility_status='enabled', material_ids=['mat-pipe']),
            Capability(org_id='sup2-org', category_id='sub-pipes', city='Riyadh', confirmed=True, accepts_rfqs=True, eligibility_status='enabled', material_ids=['mat-valve']),
            SupplierProduct(org_id='sup1-org', material_id='mat-pipe', category_id='sub-pipes', status='active'),
            SupplierProduct(org_id='sup2-org', material_id='mat-valve', category_id='sub-pipes', status='active'),
        ])
        db.commit()

    app = FastAPI()
    app.include_router(rfq_router, prefix='/api/v1')
    app.include_router(matching_router, prefix='/api/v1')
    app.include_router(quotations_router, prefix='/api/v1')
    app.include_router(public_rfq_router, prefix='/api/v1')

    def database():
        with sessions() as db:
            yield db

    def user():
        with sessions() as db:
            return db.get(User, actor[0])

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[current_user] = user

    with TestClient(app) as client:
        yield SimpleNamespace(client=client, db=sessions, engine=engine, actor=actor)
    engine.dispose()


def _create_and_publish_rfq(e, *, public_display=True, status='published'):
    e.actor[0] = 'buyer'
    deadline = (datetime.now(UTC) + timedelta(days=5)).isoformat()
    res = e.client.post('/api/v1/rfqs', json={
        'buyer_org_id': 'buyer-org',
        'title': 'Water Network Pipes',
        'project_name': 'Riyadh Phase 1',
        'city': 'Riyadh',
        'delivery_country': 'Saudi Arabia',
        'delivery_address': 'Site A',
        'additional_instructions': 'Deliver to gate 2',
        'response_deadline': deadline,
        'items': [{
            'material_id': 'mat-pipe',
            'main_category_id': 'main-pl',
            'subcategory_id': 'sub-pipes',
            'description': 'Ductile Iron Pipe',
            'specifications': 'DN300 PN16',
            'unit': 'M',
            'quantity': '100',
            'discipline': 'Mechanical',
            'required_brand': 'Saint-Gobain',
        }],
    })
    assert res.status_code == 201, res.text
    rfq_id = res.json()['rfq']['id']
    pub = e.client.post(f'/api/v1/rfqs/{rfq_id}/publish')
    assert pub.status_code == 200, pub.text
    with e.db() as db:
        rfq = db.get(RFQ, rfq_id)
        rfq.public_display_authorized = public_display
        db.commit()
    return rfq_id


def _create_invitation_and_quote(e, rfq_id, supplier_org_id='sup1-org'):
    with e.db() as db:
        rfq = db.get(RFQ, rfq_id)
        item = db.scalar(select(RFQItem).where(RFQItem.rfq_id == rfq_id, RFQItem.is_active.is_(True)))
        inv = Invitation(rfq_id=rfq_id, supplier_org_id=supplier_org_id, status='accepted', rfq_revision=rfq.revision)
        db.add(inv)
        db.flush()
        quote = Quotation(
            invitation_id=inv.id,
            rfq_id=rfq_id,
            supplier_org_id=supplier_org_id,
            status='submitted',
            submitted_at=datetime.now(UTC),
            revision=1,
            rfq_revision=rfq.revision,
        )
        db.add(quote)
        db.flush()
        db.add(QuoteLine(
            quotation_id=quote.id,
            rfq_item_id=item.id,
            unit_price=Decimal('150.00'),
            quantity=item.quantity,
        ))
        db.commit()
        return inv.id, quote.id


def test_edit_and_reopen_closed_rfq_preserves_reference_revisions_quotations_and_invitations(env):
    e = env
    rfq_id = _create_and_publish_rfq(e, public_display=True)
    inv_id, quote_id = _create_invitation_and_quote(e, rfq_id, 'sup1-org')

    # Close the RFQ
    e.actor[0] = 'buyer'
    close_res = e.client.post(f'/api/v1/rfqs/{rfq_id}/close')
    assert close_res.status_code == 200, close_res.text
    original_ref = close_res.json()['reference']

    # Closed RFQ must be hidden from public Open RFQs
    pub_list = e.client.get('/api/v1/public/rfqs')
    assert pub_list.status_code == 200
    assert all(item['reference'] != original_ref for item in pub_list.json()['items'])

    # 1. Admin edits the closed RFQ (including adding a new item that matches sup2-org)
    e.actor[0] = 'admin'
    detail = e.client.get(f'/api/v1/rfqs/{rfq_id}').json()
    existing_item = detail['items'][0]
    future_deadline = (datetime.now(UTC) + timedelta(days=10)).isoformat()
    edit_res = e.client.put(f'/api/v1/rfqs/{rfq_id}/admin-edit', json={
        'expected_revision': detail['rfq']['revision'],
        'reason': 'Updated quantities and added gate valve',
        'public_display_authorized': True,
        'rfq': {
            'buyer_org_id': 'buyer-org',
            'title': 'Water Network Pipes & Valves',
            'project_name': 'Riyadh Phase 1 Updated',
            'city': 'Riyadh',
            'delivery_country': 'Saudi Arabia',
            'delivery_address': 'Site B',
            'additional_instructions': 'Deliver to gate 3',
            'response_deadline': future_deadline,
            'items': [
                {
                    'id': existing_item['id'],
                    'material_id': 'mat-pipe',
                    'main_category_id': 'main-pl',
                    'subcategory_id': 'sub-pipes',
                    'description': 'Ductile Iron Pipe',
                    'specifications': 'DN300 PN25',
                    'unit': 'M',
                    'quantity': '200',
                    'discipline': 'Mechanical',
                    'required_brand': 'Saint-Gobain',
                },
                {
                    'material_id': 'mat-valve',
                    'main_category_id': 'main-pl',
                    'subcategory_id': 'sub-pipes',
                    'description': 'Gate Valve',
                    'specifications': 'DN300',
                    'unit': 'NO.',
                    'quantity': '10',
                    'discipline': 'Mechanical',
                    'required_brand': '',
                },
            ],
        },
    })
    assert edit_res.status_code == 200, edit_res.text
    edited = edit_res.json()
    assert edited['rfq']['reference'] == original_ref
    assert edited['rfq']['title'] == 'Water Network Pipes & Valves'
    assert edited['rfq']['status'] == 'closed'
    assert edited['rfq']['revision'] == 1
    assert len(edited['items']) == 2

    # Previous quotation preserved & flagged for review, requested_snapshot captured
    with e.db() as db:
        q = db.get(Quotation, quote_id)
        assert q is not None
        assert q.status == 'submitted'
        assert q.review_required is True
        assert q.rfq_revision == 0

    # 2. Reopen preview shows accurate counts
    preview = e.client.get(f'/api/v1/rfqs/{rfq_id}/reopen-preview')
    assert preview.status_code == 200, preview.text
    assert preview.json()['quotations_count'] == 1
    assert preview.json()['invitations_count'] == 1
    assert preview.json()['can_reopen'] is True

    # 5. Reject past response deadline on reopen
    past_deadline = (datetime.now(UTC) - timedelta(hours=2)).isoformat()
    bad_reopen = e.client.post(f'/api/v1/rfqs/{rfq_id}/reopen', json={
        'expected_revision': edited['rfq']['revision'],
        'new_deadline': past_deadline,
        'reason': 'Reopening closed RFQ',
    })
    assert bad_reopen.status_code == 422, bad_reopen.text

    # 2, 6, 7, 8, 9, 11, 12. Reopen closed RFQ with valid future deadline
    new_deadline = (datetime.now(UTC) + timedelta(days=14)).isoformat()
    reopen_res = e.client.post(f'/api/v1/rfqs/{rfq_id}/reopen', json={
        'expected_revision': edited['rfq']['revision'],
        'new_deadline': new_deadline,
        'reason': 'Buyer wants to continue procurement',
        'rerun_matching': True,
        'notify_invited_suppliers': True,
        'public_display_authorized': True,
    })
    assert reopen_res.status_code == 200, reopen_res.text
    reopened = reopen_res.json()
    assert reopened['previous_status'] == 'closed'
    assert reopened['new_status'] in {'published', 'collecting_quotes'}
    assert reopened['quotations_preserved'] == 1
    assert reopened['invitations_preserved'] == 1
    assert reopened['detail']['rfq']['reference'] == original_ref
    assert reopened['detail']['rfq']['reopened_by_user_id'] == 'admin'
    assert reopened['detail']['rfq']['reopened_at'] is not None
    assert reopened['detail']['rfq']['reopen_count'] == 1

    # Check no duplicate invitations for sup1-org, and sup2-org was newly invited by matching
    with e.db() as db:
        invs = db.scalars(select(Invitation).where(Invitation.rfq_id == rfq_id)).all()
        sup_orgs = [i.supplier_org_id for i in invs]
        assert len(sup_orgs) == len(set(sup_orgs))
        assert 'sup1-org' in sup_orgs
        assert 'sup2-org' in sup_orgs

        # Historical revisions preserved (rev 1 edit + rev 2 reopen)
        revs = db.scalars(select(RFQRevision).where(RFQRevision.rfq_id == rfq_id).order_by(RFQRevision.number)).all()
        assert [r.number for r in revs] == [1, 2]

    # 9. Reopened RFQ reappears on public Open RFQs with new deadline
    pub_list_after = e.client.get('/api/v1/public/rfqs')
    assert pub_list_after.status_code == 200
    assert any(item['reference'] == original_ref for item in pub_list_after.json()['items'])
    pub_detail = e.client.get(f'/api/v1/public/rfqs/{original_ref}')
    assert pub_detail.status_code == 200

    # 8. Audit history contains Created, Published, Edited, Materials modified, Deadline changed, Closed, Reopened
    hist = e.client.get(f'/api/v1/rfqs/{rfq_id}/history')
    assert hist.status_code == 200, hist.text
    actions = {ev['action'] for ev in hist.json()}
    assert {'rfq.created', 'rfq.published', 'rfq.closed', 'rfq.edited', 'rfq.materials_modified', 'rfq.deadline_changed', 'rfq.reopened'} <= actions


def test_edit_and_reopen_cancelled_rfq_requires_reason_and_hides_when_cancelled(env):
    e = env
    rfq_id = _create_and_publish_rfq(e, public_display=True)
    e.actor[0] = 'buyer'
    cancel_res = e.client.post(f'/api/v1/rfqs/{rfq_id}/cancel')
    assert cancel_res.status_code == 200
    ref = cancel_res.json()['reference']

    # 10. Cancelled RFQ hidden from public Open RFQs
    pub = e.client.get('/api/v1/public/rfqs')
    assert all(item['reference'] != ref for item in pub.json()['items'])

    # 3. Admin edits cancelled RFQ
    e.actor[0] = 'admin'
    detail = e.client.get(f'/api/v1/rfqs/{rfq_id}').json()
    dl = detail['rfq']['response_deadline']
    if not (dl.endswith('Z') or '+' in dl[10:]):
        dl += 'Z'
    edit_res = e.client.put(f'/api/v1/rfqs/{rfq_id}/admin-edit', json={
        'expected_revision': detail['rfq']['revision'],
        'rfq': {
            'buyer_org_id': 'buyer-org',
            'title': 'Water Network Pipes (Revised)',
            'city': 'Riyadh',
            'response_deadline': dl,
            'items': [{
                'id': detail['items'][0]['id'],
                'material_id': 'mat-pipe',
                'main_category_id': 'main-pl',
                'subcategory_id': 'sub-pipes',
                'description': 'Ductile Iron Pipe',
                'specifications': 'DN400 PN16',
                'unit': 'M',
                'quantity': '150',
                'discipline': 'Mechanical',
                'required_brand': '',
            }],
        },
    })
    assert edit_res.status_code == 200, edit_res.text
    rev = edit_res.json()['rfq']['revision']

    # 4. Reopening cancelled RFQ without reason fails (422)
    future_deadline = (datetime.now(UTC) + timedelta(days=10)).isoformat()
    no_reason = e.client.post(f'/api/v1/rfqs/{rfq_id}/reopen', json={
        'expected_revision': rev,
        'new_deadline': future_deadline,
        'reason': '',
    })
    assert no_reason.status_code == 422, no_reason.text

    # 4. Reopening cancelled RFQ with reason succeeds
    with_reason = e.client.post(f'/api/v1/rfqs/{rfq_id}/reopen', json={
        'expected_revision': rev,
        'new_deadline': future_deadline,
        'reason': 'Buyer budget approved to resume tender',
    })
    assert with_reason.status_code == 200, with_reason.text
    assert with_reason.json()['previous_status'] == 'cancelled'
    assert with_reason.json()['detail']['rfq']['reopen_reason'] == 'Buyer budget approved to resume tender'


def test_authorization_and_concurrent_admin_edits_and_supplier_submission(env):
    e = env
    rfq_id = _create_and_publish_rfq(e, public_display=False)
    e.actor[0] = 'buyer'
    e.client.post(f'/api/v1/rfqs/{rfq_id}/close')

    # 13. Unauthorized users (supplier) cannot call admin-edit, reopen-preview, or reopen; buyer cannot call admin-edit
    e.actor[0] = 'sup1'
    assert e.client.get(f'/api/v1/rfqs/{rfq_id}/reopen-preview').status_code in {403, 404}
    assert e.client.post(f'/api/v1/rfqs/{rfq_id}/reopen', json={
        'expected_revision': 0,
        'new_deadline': (datetime.now(UTC) + timedelta(days=5)).isoformat(),
        'reason': 'unauthorized',
    }).status_code in {403, 404}
    for non_admin in ('buyer', 'sup1'):
        e.actor[0] = non_admin
        assert e.client.put(f'/api/v1/rfqs/{rfq_id}/admin-edit', json={
            'expected_revision': 0,
            'rfq': {
                'buyer_org_id': 'buyer-org',
                'title': 'Hacked',
                'city': 'Riyadh',
                'response_deadline': (datetime.now(UTC) + timedelta(days=5)).isoformat(),
                'items': [{'description': 'Pipe', 'unit': 'M', 'quantity': '1', 'main_category_id': 'main-pl', 'subcategory_id': 'sub-pipes'}],
            },
        }).status_code == 403

    # 14. Concurrent administrator edits: stale revision returns 409
    e.actor[0] = 'admin'
    detail = e.client.get(f'/api/v1/rfqs/{rfq_id}').json()
    rev0 = detail['rfq']['revision']
    future_deadline = (datetime.now(UTC) + timedelta(days=8)).isoformat()

    r1 = e.client.put(f'/api/v1/rfqs/{rfq_id}/admin-edit', json={
        'expected_revision': rev0,
        'rfq': {
            'buyer_org_id': 'buyer-org',
            'title': 'Admin 1 Title',
            'city': 'Riyadh',
            'response_deadline': future_deadline,
            'items': [{
                'id': detail['items'][0]['id'],
                'material_id': 'mat-pipe',
                'main_category_id': 'main-pl',
                'subcategory_id': 'sub-pipes',
                'description': 'Ductile Iron Pipe',
                'specifications': 'DN300 PN16',
                'unit': 'M',
                'quantity': '100',
                'discipline': 'Mechanical',
            }],
        },
    })
    assert r1.status_code == 200

    e.actor[0] = 'admin2'
    r2 = e.client.put(f'/api/v1/rfqs/{rfq_id}/admin-edit', json={
        'expected_revision': rev0,  # Stale!
        'rfq': {
            'buyer_org_id': 'buyer-org',
            'title': 'Admin 2 Overwrite',
            'city': 'Riyadh',
            'response_deadline': future_deadline,
            'items': [{
                'id': detail['items'][0]['id'],
                'material_id': 'mat-pipe',
                'main_category_id': 'main-pl',
                'subcategory_id': 'sub-pipes',
                'description': 'Ductile Iron Pipe',
                'specifications': 'DN300 PN16',
                'unit': 'M',
                'quantity': '100',
                'discipline': 'Mechanical',
            }],
        },
    })
    assert r2.status_code == 409
    assert r2.json()['detail']['code'] == 'stale_revision'

    # Stale revision on reopen also returns 409
    r3 = e.client.post(f'/api/v1/rfqs/{rfq_id}/reopen', json={
        'expected_revision': rev0,
        'new_deadline': future_deadline,
    })
    assert r3.status_code == 409

    # Reopen with current revision
    r4 = e.client.post(f'/api/v1/rfqs/{rfq_id}/reopen', json={
        'expected_revision': r1.json()['rfq']['revision'],
        'new_deadline': future_deadline,
    })
    assert r4.status_code == 200

    # 15. Supplier can accept invitation, draft, edit lines, and submit a quotation on the reopened RFQ
    e.actor[0] = 'sup1'
    with e.db() as db:
        inv = db.scalar(select(Invitation).where(Invitation.rfq_id == rfq_id, Invitation.supplier_org_id == 'sup1-org'))
        assert inv is not None
        item = db.scalar(select(RFQItem).where(RFQItem.rfq_id == rfq_id, RFQItem.is_active.is_(True)))
    acc = e.client.post(f'/api/v1/matching/invitations/{inv.id}/accept')
    assert acc.status_code == 200, acc.text
    q_draft = e.client.post(f'/api/v1/quotations/invitations/{inv.id}/auto-draft')
    assert q_draft.status_code == 200, q_draft.text
    qid = q_draft.json()['quotation']['id']
    q_edit = e.client.put(f'/api/v1/quotations/{qid}/lines', json={
        'price_basis': 'supply',
        'currency': 'SAR',
        'lines': [{'rfq_item_id': item.id, 'unit_price': '120.00', 'quantity': '100', 'lead_days': 7}],
    })
    assert q_edit.status_code == 200, q_edit.text
    q_submit = e.client.post(f'/api/v1/quotations/{qid}/submit')
    assert q_submit.status_code == 200, q_submit.text
    assert q_submit.json()['quotation']['status'] == 'submitted'
