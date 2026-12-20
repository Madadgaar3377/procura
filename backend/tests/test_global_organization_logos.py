"""Global Organization Logo Integration tests: Buyers, Suppliers, Avatars, R2, and all Procurement PDFs."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import storage as storage_mod
from app.config import get_settings
from app.database import Base, get_db
from app.models import (
    Category,
    Invitation,
    MeasurementUnit,
    Member,
    Organization,
    PurchaseOrder,
    PurchaseOrderLine,
    Quotation,
    QuoteLine,
    RFQ,
    RFQItem,
    User,
)
from app.modules.auth.router import router as auth_router
from app.modules.organizations.router import router as org_router
from app.modules.procurement.branding import _LOGO_CACHE
from app.modules.procurement.documents import po_spec, quotation_spec, render as render_doc, rfq_spec
from app.modules.quotations.router import router as quotations_router
from app.modules.rfqs.router import router as rfq_router
from app.security import current_user


def _make_png(color=(37, 99, 235), size=(120, 60)) -> bytes:
    buf = BytesIO()
    Image.new('RGB', size, color=color).save(buf, format='PNG')
    return buf.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    _LOGO_CACHE.clear()
    engine = create_engine('sqlite:///:memory:', poolclass=StaticPool, connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    actor = ['buyer']
    r2_store: dict[str, tuple[str, bytes, str]] = {}

    with sessions() as db:
        db.add_all([
            User(id='buyer', username='tradex_buyer', phone='+966500000021', password_hash='x', is_active=True, is_admin=False),
            User(id='sup', username='supplier_owner', phone='+966500000022', password_hash='x', is_active=True, is_admin=False),
            User(id='admin', username='admin_user', phone='+966500000023', password_hash='x', is_active=True, is_admin=True),
        ])
        db.add_all([
            Organization(id='tradex-org', name='tradex', name_normalized='tradex', city='Riyadh', is_buyer=True, is_supplier=False, is_active=True),
            Organization(id='sup-org', name='Al-Noor Steel', name_normalized='al-noor steel', city='Riyadh', is_buyer=False, is_supplier=True, verified_status='verified', is_active=True),
        ])
        db.flush()
        db.add_all([
            Member(user_id='buyer', organization_id='tradex-org', role='owner'),
            Member(user_id='sup', organization_id='sup-org', role='owner'),
        ])
        db.add_all([
            Category(id='main-pl', code='PL', name_en='Plumbing', name_ar='السباكة', normalized_name='plumbing', active=True),
            Category(id='sub-pipes', code='PI', name_en='Pipes', name_ar='الأنابيب', parent_id='main-pl', normalized_name='pipes', active=True),
            MeasurementUnit(code='M', name_en='Meter', active=True),
        ])
        db.commit()

    settings = get_settings()
    monkeypatch.setattr(settings, 'r2_enabled', True)
    monkeypatch.setattr(settings, 'r2_public_bucket', 'procumaterial-public')
    monkeypatch.setattr(settings, 'r2_private_bucket', 'procumaterial-private')
    monkeypatch.setattr(settings, 'r2_public_base_url', 'https://assets.procumaterial.com')
    monkeypatch.setattr(settings, 'upload_dir', str(tmp_path))

    def fake_upload(bucket_type, key, source, content_type, cache_control='private, no-store', max_bytes=None):
        data = source.read()
        r2_store[key] = (bucket_type, data, content_type)
        return {'size_bytes': len(data), 'etag': 'etag123', 'checksum_sha256': f'sha-{len(r2_store)}'}

    def fake_delete(bucket_type, key):
        r2_store.pop(key, None)

    monkeypatch.setattr(storage_mod, 'upload_file', fake_upload)
    monkeypatch.setattr(storage_mod, 'delete_object', fake_delete)
    monkeypatch.setattr(
        storage_mod,
        'get_storage_client',
        lambda: SimpleNamespace(
            get_object=lambda Bucket, Key: {'Body': BytesIO(r2_store[Key][1])}
        ),
    )

    app = FastAPI()
    app.include_router(auth_router, prefix='/api/v1')
    app.include_router(org_router, prefix='/api/v1')
    app.include_router(rfq_router, prefix='/api/v1')
    app.include_router(quotations_router, prefix='/api/v1')

    def database():
        with sessions() as db:
            yield db

    def user():
        with sessions() as db:
            return db.get(User, actor[0])

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[current_user] = user

    with TestClient(app) as client:
        yield SimpleNamespace(client=client, db=sessions, actor=actor, r2_store=r2_store)
    engine.dispose()


def _create_rfq_and_quote(e):
    e.actor[0] = 'buyer'
    deadline = (datetime.now(UTC) + timedelta(days=7)).isoformat()
    items = [
        {
            'main_category_id': 'main-pl',
            'subcategory_id': 'sub-pipes',
            'description': f'Ductile Iron Pipe Line {idx}',
            'specifications': 'DN300 PN16 cement mortar lined',
            'unit': 'M',
            'quantity': '100',
            'discipline': 'Mechanical',
        }
        for idx in range(1, 25)  # Enough items to span multiple pages in PDF
    ]
    res = e.client.post('/api/v1/rfqs', json={
        'buyer_org_id': 'tradex-org',
        'title': 'Tradex Multi-Page Water Supply',
        'city': 'Riyadh',
        'response_deadline': deadline,
        'items': items,
    })
    assert res.status_code == 201, res.text
    rfq_id = res.json()['rfq']['id']
    assert e.client.post(f'/api/v1/rfqs/{rfq_id}/publish').status_code == 200

    with e.db() as db:
        rfq = db.get(RFQ, rfq_id)
        rfq_item = db.query(RFQItem).filter(RFQItem.rfq_id == rfq_id).first()
        inv = Invitation(rfq_id=rfq_id, supplier_org_id='sup-org', status='accepted', rfq_revision=rfq.revision)
        db.add(inv)
        db.flush()
        quote = Quotation(
            invitation_id=inv.id,
            rfq_id=rfq_id,
            supplier_org_id='sup-org',
            status='submitted',
            submitted_at=datetime.now(UTC),
            revision=1,
            rfq_revision=rfq.revision,
        )
        db.add(quote)
        db.flush()
        db.add(QuoteLine(quotation_id=quote.id, rfq_item_id=rfq_item.id, unit_price=Decimal('150.00'), quantity=Decimal('100')))
        db.commit()
        return rfq_id, quote.id


def test_personal_avatar_separate_from_company_logo_and_permissions(env):
    e = env
    # Upload personal avatar for buyer user
    e.actor[0] = 'buyer'
    av = e.client.post('/api/v1/auth/me/avatar', files={'file': ('me.png', _make_png((255, 0, 0)), 'image/png')})
    assert av.status_code == 200, av.text

    # Personal avatar must NOT populate buyer organization logo_file_id
    with e.db() as db:
        buyer_user = db.get(User, 'buyer')
        tradex = db.get(Organization, 'tradex-org')
        assert buyer_user.avatar_file_id is not None
        assert tradex.logo_file_id is None

    # Upload buyer organization logo -> stored under organizations/{id}/branding/logo/
    up_buyer = e.client.post('/api/v1/organizations/tradex-org/logo', files={'file': ('tradex.png', _make_png((10, 80, 200)), 'image/png')})
    assert up_buyer.status_code == 200, up_buyer.text
    assert up_buyer.json()['logo_file_id'] is not None
    assert any(k.startswith('organizations/tradex-org/branding/logo/') for k in e.r2_store)

    # Changing personal avatar again does NOT overwrite company logo
    av2 = e.client.post('/api/v1/auth/me/avatar', files={'file': ('me2.png', _make_png((0, 255, 0)), 'image/png')})
    assert av2.status_code == 200
    with e.db() as db:
        assert db.get(Organization, 'tradex-org').logo_file_id == up_buyer.json()['logo_file_id']

    # Cross-tenant isolation: buyer cannot modify supplier logo; supplier cannot modify buyer logo
    assert e.client.post('/api/v1/organizations/sup-org/logo', files={'file': ('x.png', _make_png(), 'image/png')}).status_code in {403, 404}
    e.actor[0] = 'sup'
    assert e.client.post('/api/v1/organizations/tradex-org/logo', files={'file': ('x.png', _make_png(), 'image/png')}).status_code in {403, 404}

    # Supplier uploads its own logo -> stored under suppliers/{id}/branding/logo/
    up_sup = e.client.post('/api/v1/organizations/sup-org/logo', files={'file': ('alnoor.png', _make_png((16, 185, 129)), 'image/png')})
    assert up_sup.status_code == 200, up_sup.text
    assert any(k.startswith('suppliers/sup-org/branding/logo/') for k in e.r2_store)


def test_rfq_quotation_and_joint_pdfs_embed_logos_with_fallbacks_and_verification(env):
    e = env
    rfq_id, quote_id = _create_rfq_and_quote(e)

    # 1. Missing logo fallback: PDF still renders cleanly with no broken image XObject
    e.actor[0] = 'buyer'
    pdf_no_logo = e.client.get(f'/api/v1/rfqs/{rfq_id}/export.pdf?lang=en')
    assert pdf_no_logo.status_code == 200
    assert pdf_no_logo.content.startswith(b'%PDF')
    no_logo_image_count = pdf_no_logo.content.count(b'/Subtype /Image')

    # 2. Upload buyer logo & supplier logo
    e.actor[0] = 'buyer'
    assert e.client.post('/api/v1/organizations/tradex-org/logo', files={'file': ('tradex.png', _make_png((30, 58, 138)), 'image/png')}).status_code == 200
    e.actor[0] = 'sup'
    assert e.client.post('/api/v1/organizations/sup-org/logo', files={'file': ('alnoor.png', _make_png((5, 150, 105)), 'image/png')}).status_code == 200

    # 3. Buyer RFQ PDF (English & Arabic, multi-page) now embeds the buyer logo (+1 image)
    e.actor[0] = 'buyer'
    pdf_en = e.client.get(f'/api/v1/rfqs/{rfq_id}/export.pdf?lang=en')
    assert pdf_en.status_code == 200
    assert pdf_en.content.count(b'/Subtype /Image') == no_logo_image_count + 1

    pdf_ar = e.client.get(f'/api/v1/rfqs/{rfq_id}/export.pdf?lang=ar')
    assert pdf_ar.status_code == 200
    assert pdf_ar.content.count(b'/Subtype /Image') == no_logo_image_count + 1

    # 4. Supplier Quotation PDF embeds supplier logo + buyer logo (joint party card)
    e.actor[0] = 'sup'
    q_pdf = e.client.get(f'/api/v1/quotations/{quote_id}/export.pdf?lang=en')
    assert q_pdf.status_code == 200
    assert q_pdf.content.count(b'/Subtype /Image') >= 2

    # 5. Joint documents (rfq_spec, quotation_spec, po_spec) embed party logos
    with e.db() as db:
        rfq = db.get(RFQ, rfq_id)
        quote = db.get(Quotation, quote_id)
        po = PurchaseOrder(
            reference='PO-LOGO-001',
            rfq_id=rfq_id,
            quotation_id=quote_id,
            buyer_org_id='tradex-org',
            supplier_org_id='sup-org',
            quotation_reference='QT-001',
            currency='SAR',
            subtotal=Decimal('15000.00'),
            vat_total=Decimal('2250.00'),
            total=Decimal('17250.00'),
        )
        db.add(po)
        db.flush()
        db.add(PurchaseOrderLine(
            purchase_order_id=po.id,
            line_number=1,
            description='Ductile Iron Pipe',
            unit='M',
            quantity=Decimal('100'),
            unit_price=Decimal('150.00'),
            vat_rate=Decimal('0.15'),
            line_total=Decimal('15000.00'),
        ))
        db.commit()

        po_bytes = render_doc(po_spec(db, po), lang='en')
        assert po_bytes.startswith(b'%PDF')
        assert po_bytes.count(b'/Subtype /Image') == 2  # buyer header + supplier vendor card

        q_doc_bytes = render_doc(quotation_spec(db, quote), lang='en')
        assert q_doc_bytes.count(b'/Subtype /Image') == 2  # supplier header + buyer customer card

        rfq_doc_bytes = render_doc(rfq_spec(db, rfq), lang='en')
        assert rfq_doc_bytes.count(b'/Subtype /Image') == 1  # buyer header

    # 6. Invalid/missing R2 asset fallback: deleting R2 object & clearing cache falls back gracefully
    e.r2_store.clear()
    _LOGO_CACHE.clear()
    e.actor[0] = 'buyer'
    pdf_missing_r2 = e.client.get(f'/api/v1/rfqs/{rfq_id}/export.pdf?lang=en')
    assert pdf_missing_r2.status_code == 200
    assert pdf_missing_r2.content.count(b'/Subtype /Image') == no_logo_image_count
