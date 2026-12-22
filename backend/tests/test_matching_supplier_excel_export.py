"""Comprehensive tests for Exporting Selected Matched Suppliers to Excel (.xlsx)."""
from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import (
    Capability,
    Category,
    Contact,
    ContactCapability,
    ContactChannel,
    Invitation,
    Material,
    MeasurementUnit,
    Member,
    Organization,
    PublicProfileConsent,
    Quotation,
    RFQ,
    RFQItem,
    RFQItemMatch,
    RFQMatch,
    SupplierProduct,
    SupplierProfileDetails,
    User,
)
from app.modules.matching.router import router as matching_router
from app.security import current_user


@pytest.fixture
def env():
    engine = create_engine('sqlite:///:memory:', poolclass=StaticPool, connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    actor = ['buyer']

    with sessions() as db:
        db.add_all([
            User(id='buyer', username='buyer_user', phone='+966500000031', password_hash='x', is_active=True, is_admin=False),
            User(id='other_buyer', username='other_buyer', phone='+966500000032', password_hash='x', is_active=True, is_admin=False),
            User(id='admin', username='admin_user', phone='+966500000033', password_hash='x', is_active=True, is_admin=True),
        ])
        db.add_all([
            Organization(id='buyer-org', name='Buyer Co', name_normalized='buyer co', city='Riyadh', is_buyer=True, is_supplier=False, is_active=True),
            Organization(id='other-org', name='Other Buyer', name_normalized='other buyer', city='Jeddah', is_buyer=True, is_supplier=False, is_active=True),
            Organization(
                id='sup-1', name='شركة الأنابيب العربية', name_normalized='شركة الأنابيب العربية',
                country='Saudi Arabia', city='Riyadh', address='شارع الملك فهد، الرياض',
                website='https://arabpipes.sa', is_buyer=False, is_supplier=True,
                verified_status='verified', is_active=True,
                business_email='sales@arabpipes.sa', business_phone='+966112345678',
            ),
            Organization(
                id='sup-2', name='Beta Industrial Supply', name_normalized='beta industrial supply',
                country='Saudi Arabia', city='Dammam', address='Industrial Area 2',
                website='https://beta.sa', is_buyer=False, is_supplier=True,
                verified_status='verified', is_active=True,
            ),
            Organization(
                id='sup-unmatched', name='Unmatched Supplier', name_normalized='unmatched supplier',
                city='Jeddah', is_buyer=False, is_supplier=True, verified_status='verified', is_active=True,
            ),
        ])
        db.flush()
        db.add_all([
            Member(user_id='buyer', organization_id='buyer-org', role='owner'),
            Member(user_id='other_buyer', organization_id='other-org', role='owner'),
        ])
        db.add_all([
            Category(id='main-pl', code='PL', name_en='Plumbing', name_ar='السباكة', normalized_name='plumbing', active=True),
            Category(id='sub-pipes', code='PI', name_en='Pipes', name_ar='الأنابيب', parent_id='main-pl', normalized_name='pipes', active=True),
            MeasurementUnit(code='M', name_en='Meter', active=True),
        ])
        db.flush()
        db.add(Material(id='mat-pipe', code='PIPE-01', name_en='Ductile Iron Pipe', normalized_description='ductile iron pipe', category_id='sub-pipes', main_category_id='main-pl', subcategory_id='sub-pipes', unit='M', discipline='Mechanical', active=True))
        db.flush()

        # Public consents for sup-1 and sup-2
        db.add_all([
            PublicProfileConsent(org_id='sup-1', fields=['address', 'business_email', 'business_phone', 'website']),
            PublicProfileConsent(org_id='sup-2', fields=['website']),
            SupplierProfileDetails(org_id='sup-1', business_types=['manufacturer', 'supplier']),
        ])

        # Capabilities & products for sup-1
        cap1 = Capability(id='cap-1', org_id='sup-1', category_id='sub-pipes', city='Riyadh', confirmed=True, accepts_rfqs=True, eligibility_status='enabled', material_ids=['mat-pipe'])
        cap2 = Capability(id='cap-2', org_id='sup-1', category_id='main-pl', city='Jeddah', confirmed=True, accepts_rfqs=True, eligibility_status='enabled')
        db.add_all([cap1, cap2])
        db.add(SupplierProduct(org_id='sup-1', material_id='mat-pipe', category_id='sub-pipes', status='active'))

        # Contacts for sup-1: multiple emails, multiple phones, fax (must NEVER appear as phone!), capability assignment
        c1 = Contact(id='c1', org_id='sup-1', name='Ahmed Al-Mansoor', role='Sales Director', is_primary=True)
        c2 = Contact(id='c2', org_id='sup-1', name='Unrelated Contact', role='HR', is_primary=False)
        db.add_all([c1, c2])
        db.flush()
        db.add_all([
            ContactChannel(contact_id='c1', org_id='sup-1', kind='email', value='ahmed@arabpipes.sa', normalized_value='ahmed@arabpipes.sa', is_primary=True),
            ContactChannel(contact_id='c1', org_id='sup-1', kind='email', value='tenders@arabpipes.sa', normalized_value='tenders@arabpipes.sa', is_primary=False),
            ContactChannel(contact_id='c1', org_id='sup-1', kind='phone', value='0501234567', normalized_value='+966501234567', is_primary=True),
            ContactChannel(contact_id='c1', org_id='sup-1', kind='phone', value='+966559876543', normalized_value='+966559876543', is_primary=False),
            ContactChannel(contact_id='c1', org_id='sup-1', kind='fax', value='0119998888', normalized_value='+966119998888', is_primary=False),
            ContactChannel(contact_id='c2', org_id='sup-1', kind='email', value='hr@arabpipes.sa', normalized_value='hr@arabpipes.sa', is_primary=True),
            ContactCapability(contact_id='c1', capability_id='cap-1', material_ids=['mat-pipe'], is_primary=True),
        ])

        rfq = RFQ(
            id='rfq-1', reference='RFQ-EXP-001', buyer_org_id='buyer-org',
            title='Riyadh Water Network', city='Riyadh',
            response_deadline=datetime.now(UTC) + timedelta(days=7), status='collecting_quotes',
        )
        db.add(rfq)
        db.flush()
        item = RFQItem(
            id='item-1', rfq_id='rfq-1', line_number=1, material_id='mat-pipe',
            main_category_id='main-pl', subcategory_id='sub-pipes',
            description='Ductile Iron Pipe DN300', specifications='PN16',
            unit='M', quantity=100, discipline='Mechanical',
        )
        db.add(item)
        db.flush()

        db.add_all([
            RFQMatch(rfq_id='rfq-1', supplier_org_id='sup-1', score=95, status='eligible', reasons=['item:item-1', 'level:item-1:exact material', 'coverage:exact']),
            RFQMatch(rfq_id='rfq-1', supplier_org_id='sup-2', score=50, status='potential', reasons=['item:item-1', 'broad_only', 'coverage:other_cities']),
            RFQItemMatch(rfq_id='rfq-1', rfq_item_id='item-1', supplier_org_id='sup-1', stage=1, match_type='exact_product', evidence_source='supplier_product', evidence_text='Ductile Iron Pipe DN300', category_id='sub-pipes', signals={'location': 'covered'}),
            RFQItemMatch(rfq_id='rfq-1', rfq_item_id='item-1', supplier_org_id='sup-2', stage=3, match_type='main_category', evidence_source='capability', evidence_text='', category_id='main-pl', signals={'location': 'not_covered'}),
        ])
        inv1 = Invitation(id='inv-1', rfq_id='rfq-1', supplier_org_id='sup-1', status='accepted')
        db.add(inv1)
        db.flush()
        db.add(Quotation(invitation_id='inv-1', rfq_id='rfq-1', supplier_org_id='sup-1', status='submitted'))
        db.commit()

    app = FastAPI()
    app.include_router(matching_router, prefix='/api/v1')

    def database():
        with sessions() as db:
            yield db

    def user():
        with sessions() as db:
            return db.get(User, actor[0])

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[current_user] = user

    with TestClient(app) as client:
        yield SimpleNamespace(client=client, db=sessions, actor=actor)
    engine.dispose()


def _parse_xlsx(content: bytes):
    wb = load_workbook(BytesIO(content))
    ws = wb['Selected Suppliers']
    rows = list(ws.iter_rows(values_only=True))
    headers = list(rows[0])
    data = [dict(zip(headers, row)) for row in rows[1:]]
    return wb, ws, headers, data


def test_export_selected_suppliers_workbook_accuracy_and_formatting(env):
    e = env
    e.actor[0] = 'buyer'

    # 1, 5, 6, 7, 9, 10, 14, 15. Export sup-1 (with duplicate ID passed -> deduplicated)
    res = e.client.post('/api/v1/matching/rfqs/rfq-1/export-suppliers.xlsx', json={
        'supplier_ids': ['sup-1', 'sup-1'],
        'scope': 'product',
    })
    assert res.status_code == 200, res.text
    assert 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' in res.headers['content-type']
    assert 'Procumaterial_RFQ_Suppliers_RFQ-EXP-001_' in res.headers['content-disposition']
    assert res.headers['X-Exported-Count'] == '1'

    wb, ws, headers, data = _parse_xlsx(res.content)
    assert ws.freeze_panes == 'A2'
    assert ws.auto_filter.ref is not None
    assert 'Export Info' in wb.sheetnames
    assert len(data) == 1

    row = data[0]
    assert row['Supplier / Company Name'] == 'شركة الأنابيب العربية'
    assert row['Full Business Address'] == 'شارع الملك فهد، الرياض'
    assert row['Trade / Business Type'] == 'Manufacturer; Supplier'
    assert row['Contact Person Name'] == 'Ahmed Al-Mansoor'
    assert row['Contact Designation'] == 'Sales Director'
    # Multiple emails, capability-assigned contact preferred, unrelated HR contact excluded
    assert 'ahmed@arabpipes.sa' in row['Business Email']
    assert 'tenders@arabpipes.sa' in row['Additional Business Emails']
    assert 'hr@arabpipes.sa' not in (row['Business Email'] + row['Additional Business Emails'])
    # Phone preserved as string with leading zero / +, fax excluded
    assert row['Business Phone'] == '0501234567'
    assert '+966559876543' in row['Additional Business Phones']
    assert '0119998888' not in (row['Business Phone'] + row['Additional Business Phones'])
    # Verify phone cells use text format '@'
    phone_col_idx = headers.index('Business Phone') + 1
    assert ws.cell(row=2, column=phone_col_idx).number_format == '@'
    # Matching & invitation & quotation status
    assert row['RFQ Reference'] == 'RFQ-EXP-001'
    assert row['Invitation Status'] == 'Accepted'
    assert row['Quotation Status'] == 'Submitted'


def test_partial_columns_potential_scope_and_missing_contacts(env):
    e = env
    e.actor[0] = 'buyer'

    # 2, 3, 4, 8. Export across total scope with partial columns (including sup-2 with no contacts)
    res = e.client.post('/api/v1/matching/rfqs/rfq-1/export-suppliers.xlsx', json={
        'supplier_ids': ['sup-1', 'sup-2'],
        'scope': 'total',
        'columns': ['city', 'business_email'],  # supplier_name automatically enforced
    })
    assert res.status_code == 200, res.text
    _, _, headers, data = _parse_xlsx(res.content)
    assert headers == ['Supplier / Company Name', 'City', 'Business Email']
    assert len(data) == 2
    assert data[1]['Supplier / Company Name'] == 'Beta Industrial Supply'
    assert data[1]['City'] == 'Dammam'
    assert data[1]['Business Email'] in (None, '')


def test_authorization_empty_and_out_of_scope_suppliers(env):
    e = env

    # 11. Unauthorized buyer (other_buyer) cannot export
    e.actor[0] = 'other_buyer'
    assert e.client.post('/api/v1/matching/rfqs/rfq-1/export-suppliers.xlsx', json={
        'supplier_ids': ['sup-1'],
        'scope': 'product',
    }).status_code in {403, 404}

    # 12. Empty selection rejected (422)
    e.actor[0] = 'buyer'
    assert e.client.post('/api/v1/matching/rfqs/rfq-1/export-suppliers.xlsx', json={
        'supplier_ids': [],
        'scope': 'product',
    }).status_code == 422

    # 11. Unmatched supplier outside RFQ scope rejected (403)
    assert e.client.post('/api/v1/matching/rfqs/rfq-1/export-suppliers.xlsx', json={
        'supplier_ids': ['sup-unmatched'],
        'scope': 'product',
    }).status_code == 403

    # Mix of valid + out-of-scope supplier exports only valid and reports X-Skipped-Count
    mix = e.client.post('/api/v1/matching/rfqs/rfq-1/export-suppliers.xlsx', json={
        'supplier_ids': ['sup-1', 'sup-unmatched'],
        'scope': 'product',
    })
    assert mix.status_code == 200
    assert mix.headers['X-Exported-Count'] == '1'
    assert mix.headers['X-Skipped-Count'] == '1'


def test_large_supplier_selection_export(env):
    e = env
    # 13. Large selection (60 suppliers)
    large_ids = []
    with e.db() as db:
        for idx in range(60):
            sid = f'bulk-sup-{idx}'
            large_ids.append(sid)
            db.add(Organization(
                id=sid, name=f'Bulk Supplier {idx:02d}', name_normalized=f'bulk supplier {idx:02d}',
                city='Riyadh', is_buyer=False, is_supplier=True, verified_status='verified', is_active=True,
            ))
            db.flush()
            db.add(RFQMatch(rfq_id='rfq-1', supplier_org_id=sid, score=80, status='eligible', reasons=['item:item-1']))
        db.commit()

    e.actor[0] = 'buyer'
    res = e.client.post('/api/v1/matching/rfqs/rfq-1/export-suppliers.xlsx', json={
        'supplier_ids': large_ids,
        'scope': 'product',
    })
    assert res.status_code == 200, res.text
    _, _, _, data = _parse_xlsx(res.content)
    assert len(data) == 60
