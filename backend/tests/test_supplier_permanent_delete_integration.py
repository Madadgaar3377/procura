from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import (
    AccountPreference, Invitation, Member, Notification, Organization, Outbox,
    Quotation, QuoteLine, RFQ, RFQItem, RFQItemMatch, RFQMatch, SupplierAccessToken,
    SupplierPortalSession, User,
)
from app.modules.organizations.router import router
from app.security import current_user


def _fixture():
    engine = create_engine('sqlite:///:memory:', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions() as db:
        admin = User(username='delete-admin', phone='+966500000101', phone_e164='+966500000101', password_hash='x', is_admin=True)
        supplier_user = User(username='supplier-only', phone='+966500000102', phone_e164='+966500000102', password_hash='x')
        shared_user = User(username='supplier-shared', phone='+966500000103', phone_e164='+966500000103', password_hash='x')
        supplier = Organization(name='Supplier To Remove', name_normalized='supplier to remove', is_supplier=True, is_buyer=False)
        other = Organization(name='Other Supplier', name_normalized='other supplier', is_supplier=True, is_buyer=False)
        buyer = Organization(name='Buyer Organization', name_normalized='buyer organization', is_supplier=False, is_buyer=True)
        db.add_all([admin, supplier_user, shared_user, supplier, other, buyer])
        db.flush()
        db.add_all([
            Member(user_id=supplier_user.id, organization_id=supplier.id, role='owner'),
            Member(user_id=shared_user.id, organization_id=supplier.id, role='supplier'),
            Member(user_id=shared_user.id, organization_id=buyer.id, role='buyer'),
        ])
        rfq = RFQ(reference='RFQ-DELETE-1', buyer_org_id=buyer.id, title='Keep this RFQ', city='Riyadh',
                  response_deadline=datetime.now(UTC) + timedelta(days=3))
        db.add(rfq)
        db.flush()
        item = RFQItem(rfq_id=rfq.id, description='Valve', specifications='DN100', unit='EA',
                       quantity=Decimal('2'), discipline='Civil', required_brand='')
        db.add(item)
        db.flush()
        pending_rfq = RFQ(reference='RFQ-DELETE-2', buyer_org_id=buyer.id, title='Keep pending RFQ', city='Riyadh',
                          response_deadline=datetime.now(UTC) + timedelta(days=3))
        db.add(pending_rfq)
        db.flush()
        retained_inv = Invitation(rfq_id=rfq.id, supplier_org_id=supplier.id, status='invited')
        pending_inv = Invitation(rfq_id=pending_rfq.id, supplier_org_id=supplier.id, status='invited')
        other_inv = Invitation(rfq_id=rfq.id, supplier_org_id=other.id, status='invited')
        db.add_all([retained_inv, pending_inv, other_inv])
        db.flush()
        quote = Quotation(invitation_id=retained_inv.id, rfq_id=rfq.id, supplier_org_id=supplier.id,
                          status='submitted', submitted_at=datetime.now(UTC))
        db.add(quote)
        db.flush()
        db.add(QuoteLine(quotation_id=quote.id, rfq_item_id=item.id, quantity=Decimal('2'),
                         unit_price=Decimal('10'), offered_specs='DN100'))
        db.add_all([
            RFQMatch(rfq_id=rfq.id, supplier_org_id=supplier.id, score=80, reasons=['product']),
            RFQMatch(rfq_id=rfq.id, supplier_org_id=other.id, score=70, reasons=['category']),
            RFQItemMatch(rfq_id=rfq.id, rfq_item_id=item.id, supplier_org_id=supplier.id, rfq_revision=0,
                         stage=1, match_type='exact_product', evidence_source='supplier_product'),
            RFQItemMatch(rfq_id=rfq.id, rfq_item_id=item.id, supplier_org_id=other.id, rfq_revision=0,
                         stage=2, match_type='subcategory', evidence_source='capability'),
        ])
        access = SupplierAccessToken(token_hash='a' * 64, invitation_id=pending_inv.id, rfq_id=pending_rfq.id,
                                     supplier_org_id=supplier.id, channel='email', expires_at=datetime.now(UTC) + timedelta(hours=1))
        db.add(access)
        db.flush()
        db.add(SupplierPortalSession(token_hash='b' * 64, access_token_id=access.id, invitation_id=pending_inv.id,
                                     rfq_id=pending_rfq.id, supplier_org_id=supplier.id, expires_at=datetime.now(UTC) + timedelta(hours=1)))
        queued = Outbox(event='rfq.notice', payload={'rfq_id': rfq.id, 'invitation_id': pending_inv.id,
                                                     'supplier_org_id': supplier.id}, status='pending')
        db.add(queued)
        db.flush()
        db.add(Notification(recipient_user_id=shared_user.id, event='rfq.notice', message='queued',
                            status='pending', delivery_outbox_id=queued.id))
        db.add(AccountPreference(user_id=supplier_user.id))
        db.commit()
        ids = {'admin': admin.id, 'supplier': supplier.id, 'other': other.id, 'buyer': buyer.id,
               'supplier_user': supplier_user.id, 'shared_user': shared_user.id, 'rfq': rfq.id,
               'item': item.id, 'retained_inv': retained_inv.id, 'pending_inv': pending_inv.id,
               'quote': quote.id, 'queued': queued.id}
    app = FastAPI()
    app.include_router(router)

    def database():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = database
    with sessions() as db:
        admin = db.get(User, ids['admin'])
    app.dependency_overrides[current_user] = lambda: admin
    return TestClient(app), sessions, engine, ids


def test_permanent_supplier_delete_preserves_buyer_rfq_other_supplier_and_submitted_history():
    client, sessions, engine, ids = _fixture()
    try:
        response = client.post(
            f"/organizations/admin/companies/{ids['supplier']}/permanent-delete",
            json={'confirm': True, 'reason': 'Remove supplier account', 'exact_name': 'Supplier To Remove'},
        )
        assert response.status_code == 200, response.text
        with sessions() as db:
            supplier = db.get(Organization, ids['supplier'])
            assert supplier and not supplier.is_active and not supplier.is_supplier
            assert db.get(Organization, ids['buyer']) is not None
            assert db.get(RFQ, ids['rfq']) is not None
            assert db.scalar(select(RFQMatch).where(RFQMatch.supplier_org_id == ids['supplier'])) is None
            assert db.scalar(select(RFQItemMatch).where(RFQItemMatch.supplier_org_id == ids['supplier'])) is None
            assert db.scalar(select(RFQMatch).where(RFQMatch.supplier_org_id == ids['other'])) is not None
            assert db.get(Invitation, ids['pending_inv']) is None
            retained_inv = db.get(Invitation, ids['retained_inv'])
            assert retained_inv and retained_inv.status == 'cancelled'
            assert db.get(Quotation, ids['quote']) is not None
            assert db.scalar(select(SupplierAccessToken).where(
                SupplierAccessToken.supplier_org_id == ids['supplier'])) is None
            assert db.scalar(select(SupplierPortalSession).where(SupplierPortalSession.supplier_org_id == ids['supplier'])) is None
            assert db.scalar(select(Outbox.status).where(Outbox.id == ids['queued'])) == 'cancelled'
            assert db.scalar(select(Notification.id).where(Notification.delivery_outbox_id == ids['queued'])) is None
            assert db.get(User, ids['supplier_user']) is None
            assert db.get(User, ids['shared_user']) is not None
            assert db.scalar(select(Member).where(Member.user_id == ids['shared_user'], Member.organization_id == ids['supplier'])) is None
            assert db.scalar(select(Member).where(Member.user_id == ids['shared_user'], Member.organization_id == ids['buyer'])) is not None
    finally:
        client.close()
        engine.dispose()
