"""Document branding must never break an export when a logo is absent or stale."""
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.modules.procurement.branding import organization_logo
from app.modules.procurement.documents import render
from app.modules.quotations.document import build_quotation_pdf
from app.modules.rfqs.exports import build_rfq_excel, build_rfq_pdf


def test_missing_and_unavailable_logo_fall_back_to_company_name():
    company = SimpleNamespace(id='org', name='Example Buyer LLC', logo_file_id=None,
        address='Business Street', city='Riyadh', country='Saudi Arabia',
        business_email='buyer@example.test', business_phone=None, website=None)
    class MissingFileDb:
        def get(self, model, identifier):
            return None
    assert organization_logo(MissingFileDb(), company, max_width=100, max_height=40) is None
    company.logo_file_id = 'missing-file'
    assert organization_logo(MissingFileDb(), company, max_width=100, max_height=40) is None

    rfq = SimpleNamespace(reference='RFQ-BRAND', title='Pipe requirements', city='Riyadh',
        status='published', response_deadline=datetime.now(UTC) + timedelta(days=5),
        project_name='Water project', additional_instructions='', required_delivery_date=None)
    grouped = [{'main_category_name': 'Civil', 'subcategories': [
        {'subcategory_name': 'Pipes', 'items': [
            {'id': f'line-{n}', 'description': 'Ductile iron pipe',
             'specifications': f'DN {n}\nPressure PN16', 'required_brand': '',
             'unit': 'MTR', 'quantity': str(Decimal(n))} for n in range(1, 45)
        ]}
    ]}]
    pdf = build_rfq_pdf(rfq, grouped, buyer=company)
    assert pdf.startswith(b'%PDF-') and len(pdf) > 1000
    assert build_rfq_pdf(rfq, grouped, buyer=company, lang='ar').startswith(b'%PDF-')
    xlsx = build_rfq_excel(rfq, grouped)
    assert xlsx.startswith(b'PK')


def test_organization_owned_logo_loads_for_buyer_and_supplier_documents(tmp_path, monkeypatch):
    from PIL import Image as PILImage
    import app.modules.procurement.branding as branding
    logo_path = tmp_path / 'public' / 'public' / 'logos' / 'buyer.png'
    logo_path.parent.mkdir(parents=True)
    PILImage.new('RGB', (400, 100), '#1f6e5b').save(logo_path)
    stored = SimpleNamespace(organization_id='buyer', purpose='organization_logo',
        status='available', deleted_at=None, content_type='image/png', size_bytes=logo_path.stat().st_size,
        bucket_type='public', object_key='public/logos/buyer.png')
    class LogoDb:
        def get(self, model, identifier):
            return stored if identifier == 'logo-id' else None
    monkeypatch.setattr(branding, 'get_settings', lambda: SimpleNamespace(r2_enabled=False, upload_dir=str(tmp_path)))
    buyer = SimpleNamespace(id='buyer', logo_file_id='logo-id')
    supplier = SimpleNamespace(id='supplier', logo_file_id='logo-id')
    assert organization_logo(LogoDb(), buyer, max_width=140, max_height=40) is not None
    assert organization_logo(LogoDb(), supplier, max_width=140, max_height=40) is None


def test_shared_business_and_quotation_renderers_without_logo():
    spec = {'title': 'REQUEST FOR QUOTATION', 'reference': 'RFQ-TEST',
        'logo_text': 'Example Buyer LLC', 'columns': [('no', 'No', 10, 'left'),
        ('description', 'Description', 90, 'left')],
        'rows': [{'no': index, 'description': 'Pipe specification ' * 12} for index in range(70)]}
    assert render(spec).startswith(b'%PDF-')
    assert render(spec, lang='ar').startswith(b'%PDF-')
    quote = {'supplier': {'name': 'Example Supplier LLC'}, 'buyer': {'name': 'Example Buyer LLC'},
        'quotation_reference': 'QT-TEST', 'rfq_reference': 'RFQ-TEST', 'currency': 'SAR',
        'lines': [{'description': 'Pipe', 'specification': 'DN 600 / PN16', 'unit': 'MTR',
                   'quantity': '1', 'unit_price': '100.00', 'line_total': '100.00'}],
        'totals': {'subtotal': '100.00', 'discount': '0.00', 'vat': '15.00', 'total': '115.00'}}
    assert build_quotation_pdf(quote).startswith(b'%PDF-')
    assert build_quotation_pdf(quote, lang='ar').startswith(b'%PDF-')


def test_quotation_document_preserves_gross_and_authoritative_line_discount(monkeypatch):
    from app.modules.quotations.document import quotation_document
    import app.modules.quotations.router as quotation_router
    buyer = SimpleNamespace(name='Buyer', city='Riyadh', country='Saudi Arabia', address='',
        website='', cr_number='', vat_number='', business_email='', business_phone='', logo_file_id=None)
    supplier = SimpleNamespace(**{**vars(buyer), 'name': 'Supplier'})
    rfq = SimpleNamespace(id='rfq', buyer_org_id='buyer', reference='RFQ-1', project_name='Project', title='RFQ')
    quote = SimpleNamespace(rfq_id='rfq', supplier_org_id='supplier', commercial_terms={}, id='quote-1',
        created_at=datetime.now(UTC), currency='SAR', price_basis='supply', submission_source='manual',
        status='draft', vat_rate=Decimal('0.15'))
    line = SimpleNamespace(rfq_item_id='line-1', requested_snapshot={'description':'Pipe', 'unit':'MTR', 'specifications':'DN 900'},
        offered_description='Pipe', brand='', model='', offered_specs='', quantity=Decimal('2'),
        unit_price=Decimal('100'), discount_percent=Decimal('10'), lead_days=7, vat_rate=None,
        compliance='compliant')
    class Db:
        def get(self, model, identifier):
            return {'rfq':rfq, 'buyer':buyer, 'supplier':supplier}.get(identifier)
        def scalars(self, query):
            return []
    monkeypatch.setattr(quotation_router, 'invoice', lambda db, quotation, lines: {
        'subtotal':'200.00', 'discount':'20.00', 'vat':'27.00', 'total':'207.00'})
    document = quotation_document(Db(), quote, [line])
    assert document['lines'][0]['line_total'] == '200.00'
    assert document['lines'][0]['net_total'] == '180.00'
    assert document['totals']['net_amount'] == '180.00'


def test_measurement_unit_migration_keeps_existing_ids_and_distinct_codes(tmp_path):
    from pathlib import Path
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, text
    engine = create_engine(f"sqlite:///{tmp_path / 'units.sqlite'}")
    with engine.begin() as connection:
        connection.execute(text('CREATE TABLE measurement_units (id VARCHAR(36) PRIMARY KEY, code VARCHAR(30) UNIQUE, name_en VARCHAR(80), active BOOLEAN, sort_order INTEGER, created_at DATETIME)'))
        connection.execute(text('CREATE TABLE rfq_items (id VARCHAR(36) PRIMARY KEY, rfq_id VARCHAR(36), created_at DATETIME)'))
        connection.execute(text("INSERT INTO rfq_items VALUES ('second', 'rfq-1', '2026-01-01 00:00:02'), ('first', 'rfq-1', '2026-01-01 00:00:01')"))
        connection.execute(text("INSERT INTO measurement_units VALUES ('kept-id', 'MTR', 'Meter', 1, 0, CURRENT_TIMESTAMP)"))
        connection.execute(text('CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)'))
        connection.execute(text("INSERT INTO alembic_version VALUES ('zr61b8c9d0e1')"))
        cfg = Config(str(Path(__file__).resolve().parents[1] / 'alembic.ini'))
        cfg.attributes['connection'] = connection
        command.upgrade(cfg, 'zs62c9d0e1f2')
        assert connection.execute(text("SELECT id FROM measurement_units WHERE code='MTR'")).scalar() == 'kept-id'
        assert connection.execute(text("SELECT COUNT(*) FROM measurement_units WHERE code IN ('M','M2','M3')")).scalar() == 3
        assert connection.execute(text("SELECT id, line_number FROM rfq_items ORDER BY line_number")).all() == [('first', 1), ('second', 2)]
        count = connection.execute(text('SELECT COUNT(*) FROM measurement_units')).scalar()
        command.downgrade(cfg, 'zr61b8c9d0e1')
        assert connection.execute(text('SELECT COUNT(*) FROM measurement_units')).scalar() == count
        command.upgrade(cfg, 'zs62c9d0e1f2')
        assert connection.execute(text("SELECT id, line_number FROM rfq_items ORDER BY line_number")).all() == [('first', 1), ('second', 2)]
    engine.dispose()
