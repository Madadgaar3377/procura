"""Description and Specification stay separate from template to import, RFQ and export."""
from datetime import UTC, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace

from openpyxl import Workbook, load_workbook
from sqlalchemy import func, select

from app.models import Material, MeasurementUnit, RFQItem
from app.modules.rfqs.material_matching import resolve_unit, same_unit
from app.modules.rfqs.exports import build_rfq_excel
from app.modules.rfqs.material_columns import HEADERS
from test_rfq_material_import import env, upload, work, accept_all  # noqa: F401  (shared fixture)


def workbook(rows, headers=HEADERS):
    book = Workbook()
    sheet = book.active
    sheet.title = 'Materials'
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def add_master(e, name='Ductile Iron Pipe', material_id='dip'):
    with e.db() as db:
        db.add(Material(id=material_id, code=material_id.upper(), name_en=name, normalized_description=name.casefold(),
                        category_id='pipes', main_category_id='main', subcategory_id='pipes', unit='M', active=True))
        db.commit()


def rfq_payload(lines):
    return {'buyer_org_id': 'org', 'title': 'Specification request', 'city': 'Riyadh',
            'response_deadline': (datetime.now(UTC) + timedelta(days=7)).isoformat(),
            'items': [{k: v for k, v in line.items() if k != 'key'} for line in lines]}


def test_same_material_with_different_specifications_imports_as_separate_lines(env):
    e = env
    add_master(e)
    content = workbook([
        ['Plumbing', 'Pipes', 'Ductile Iron Pipe', 'DN600, PN16', 'MTR', 474, 'Mechanical', ''],
        ['Plumbing', 'Pipes', 'Ductile Iron Pipe', 'DN900, PN16\nCement mortar lined', 'MTR', 4117.125, '', 'Saint-Gobain'],
        ['Plumbing', 'Pipes', 'Ductile Iron Pipe', 'DN600, PN16', 'MTR', 474, 'Mechanical', ''],
    ])
    key = upload(e, content, 'materials.xlsx')
    job = work(e, key)
    rows = job['rows']
    assert job['total'] == 3 and not job['legacy_template'], job
    # Specifications are requirements, not identity: all three link to the one master record.
    assert [r['material_id'] for r in rows] == ['dip', 'dip', 'dip'], rows
    assert [r['specifications'] for r in rows] == ['DN600, PN16', 'DN900, PN16\nCement mortar lined', 'DN600, PN16']
    assert [r['unit'] for r in rows] == ['M', 'M', 'M'] and [r['unit_original'] for r in rows] == ['MTR'] * 3
    assert rows[1]['quantity'] == '4117.125' and rows[1]['required_brand'] == 'Saint-Gobain'
    assert rows[0]['discipline'] == 'Mechanical'
    accept_all(e, key)
    confirmed = e.client.post(f'/api/v1/rfqs/imports/{key}/confirm')
    assert confirmed.status_code == 200, confirmed.text
    lines = confirmed.json()['lines']
    assert len(lines) == 3 and lines[1]['specifications'] == 'DN900, PN16\nCement mortar lined'
    created = e.client.post('/api/v1/rfqs', json=rfq_payload(lines))
    assert created.status_code == 201, created.text
    items = created.json()['items']
    # Identical rows are kept, never merged; row order and line IDs are preserved.
    assert [(i['description'], i['specifications'], i['quantity']) for i in items] == [
        ('Ductile Iron Pipe', 'DN600, PN16', '474.000'), ('Ductile Iron Pipe', 'DN900, PN16\nCement mortar lined', '4117.125'),
        ('Ductile Iron Pipe', 'DN600, PN16', '474.000')]
    assert len({i['id'] for i in items}) == 3
    with e.db() as db:
        assert db.scalar(select(func.count()).select_from(Material).where(Material.name_en == 'Ductile Iron Pipe')) == 1


def test_legacy_combined_column_is_preserved_and_split_only_on_request(env):
    e = env
    add_master(e)
    content = 'Description / Specification,Unit,Qty\nDuctile Iron Pipe DN600 PN16,MTR,474\nUnlisted Valve Type Z,nr,2\n'.encode()
    key = upload(e, content)
    job = work(e, key)
    assert job['legacy_template'] is True
    first, second = job['rows']
    # Nothing is discarded or guessed: the full text stays the description.
    assert first['description'] == first['original_description'] == 'Ductile Iron Pipe DN600 PN16'
    assert first['specifications'] == '' and first['legacy_combined'] and first['warnings']
    assert first['suggested_split']['description'] == 'Ductile Iron Pipe'
    assert first['suggested_split']['specifications'] == 'DN600 PN16'
    assert first['suggested_split']['material_id'] == 'dip'
    assert second['suggested_split'] is None and second['description'] == 'Unlisted Valve Type Z'
    split = first['suggested_split']
    body = {'expected_version': first['version'], 'description': split['description'], 'specifications': split['specifications'],
            'unit': first['unit'], 'quantity': first['quantity'], 'main_category_id': split['main_category_id'],
            'subcategory_id': split['subcategory_id'], 'material_id': split['material_id'], 'accepted': True}
    saved = e.client.put(f"/api/v1/rfqs/imports/{key}/rows/{first['id']}", json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()['warnings'] == []
    custom = {'expected_version': second['version'], 'description': second['description'], 'specifications': '',
              'unit': second['unit'], 'quantity': second['quantity'], 'main_category_id': 'main', 'subcategory_id': 'fits', 'accepted': True}
    assert e.client.put(f"/api/v1/rfqs/imports/{key}/rows/{second['id']}", json=custom).status_code == 200
    lines = e.client.post(f'/api/v1/rfqs/imports/{key}/confirm').json()['lines']
    assert (lines[0]['description'], lines[0]['specifications'], lines[0]['material_id']) == ('Ductile Iron Pipe', 'DN600 PN16', 'dip')


def test_row_level_validation_names_the_problem_and_unknown_units(env):
    e = env
    content = workbook([
        ['Plumbing', 'Pipes', '', 'DN50', 'M', 2, '', ''],
        ['Plumbing', 'Pipes', 'Galvanized Pipe', 'DN50', 'furlong', 2, '', ''],
        ['Plumbing', 'Pipes', 'Galvanized Pipe', 'DN65', 'M', 'abc', '', ''],
        ['Plumbing', 'Pipes', 'Galvanized Pipe', 'DN80', 'M', 1.2345, '', ''],
        ['Plumbing', 'Pipes', 'Galvanized Pipe', 'DN80', 'M', 3, 'Gardening', ''],
    ])
    key = upload(e, content, 'materials.xlsx')
    rows = {r['row_number']: r for r in work(e, key)['rows']}
    assert rows[2]['status'] == 'failed' and rows[2]['issue'] == 'Description is required'
    assert rows[2]['specifications'] == 'DN50'  # never discarded
    assert rows[3]['status'] == 'failed' and 'Unknown unit "furlong"' in rows[3]['issue']
    assert 'positive number' in rows[4]['issue'] and 'positive number' in rows[5]['issue']
    assert 'Discipline must be' in rows[6]['issue']
    row = rows[3]
    body = {'expected_version': row['version'], 'description': 'Galvanized Pipe', 'specifications': 'DN50', 'unit': 'furlong',
            'quantity': '2', 'main_category_id': 'main', 'subcategory_id': 'pipes', 'accepted': True}
    rejected = e.client.put(f"/api/v1/rfqs/imports/{key}/rows/{row['id']}", json=body)
    assert rejected.status_code == 422 and rejected.json()['detail'].startswith('Excel row 3: Unknown unit')
    assert e.client.put(f"/api/v1/rfqs/imports/{key}/rows/{row['id']}", json={**body, 'unit': 'M'}).status_code == 200


def test_unit_aliases_map_only_when_unambiguous():
    assert resolve_unit('m', {'MTR', 'KG'}) == ('MTR', None)
    assert resolve_unit('MTR', {'M', 'MTR'}) == ('MTR', None)
    assert resolve_unit('nr', {'PCS', 'KG'}) == ('PCS', None)
    code, issue = resolve_unit('nr', {'PCS', 'EA'})
    assert issue and 'more than one' in issue
    assert resolve_unit('MT', {'M'})[1]  # metric ton is not a metre
    assert resolve_unit('', {'M'})[1] == 'Unit is required'
    assert same_unit('M', 'MTR') and not same_unit('M', 'MT')


def test_export_round_trips_through_import_with_separate_columns(env):
    e = env
    rfq = SimpleNamespace(reference='RFQ-RT', title='Round trip', city='Riyadh', status='draft',
                          response_deadline=datetime.now(UTC) + timedelta(days=3), project_name='', additional_instructions='',
                          required_delivery_date=None)
    grouped = [{'discipline': '', 'main_category_name': 'Plumbing', 'subcategories': [{'subcategory_name': 'Pipes', 'items': [
        {'id': 'line-1', 'line_number': 1, 'description': 'Boosted Cold Water (BCW) Pipe Ø20', 'specifications': 'PN16\nWRAS approved',
         'discipline': '', 'required_brand': '', 'unit': 'M', 'quantity': '128.38'}]}]}]
    content = build_rfq_excel(rfq, grouped, buyer=SimpleNamespace(name='Buyer Co'))
    sheet = load_workbook(BytesIO(content)).active
    assert sheet.oddFooter.right.text == 'Powered by: Procumaterial'
    key = upload(e, content, 'export.xlsx')
    row = work(e, key)['rows'][0]
    assert (row['description'], row['specifications'], row['quantity']) == ('Boosted Cold Water (BCW) Pipe Ø20', 'PN16\nWRAS approved', '128.38')
    assert row['main_category_id'] == 'main' and row['subcategory_id'] == 'pipes' and row['material_id'] == 'pipe-0'


def test_quotation_documents_keep_specification_in_its_own_column():
    from app.modules.procurement.documents import _requested
    from app.modules.quotations.document import build_quotation_pdf
    items = {'line-1': SimpleNamespace(description='Ductile Iron Pipe', specifications='DN900')}
    quoted = SimpleNamespace(rfq_item_id='line-1', requested_snapshot={'description': 'Ductile Iron Pipe', 'specifications': 'DN600'})
    assert _requested(quoted, items) == {'description': 'Ductile Iron Pipe', 'specifications': 'DN600'}
    legacy = SimpleNamespace(rfq_item_id='line-1', requested_snapshot=None)
    assert _requested(legacy, items)['specifications'] == 'DN900'
    doc = {'supplier': {'name': 'Supplier'}, 'buyer': {'name': 'Buyer'}, 'quotation_reference': 'QT-1', 'rfq_reference': 'RFQ-1',
           'currency': 'SAR', 'lines': [{'description': 'Ductile Iron Pipe', 'specification': 'DN600, PN16', 'unit': 'MTR',
                                         'quantity': '474', 'unit_price': '10.00', 'line_total': '4740.00'}],
           'totals': {'subtotal': '4740.00', 'discount': '0.00', 'vat': '711.00', 'total': '5451.00'}}
    for lang in ('en', 'ar'):
        assert build_quotation_pdf(doc, lang=lang).startswith(b'%PDF-')


def test_editing_saved_rfq_keeps_specification_independent(env):
    e = env
    add_master(e)
    line = {'material_id': 'dip', 'main_category_id': 'main', 'subcategory_id': 'pipes', 'description': 'Ductile Iron Pipe',
            'specifications': 'DN600\nPN16', 'unit': 'M', 'quantity': '474'}
    created = e.client.post('/api/v1/rfqs', json=rfq_payload([line])).json()
    item = created['items'][0]
    assert item['specifications'] == 'DN600\nPN16' and item['material_id'] == 'dip'
    body = {**rfq_payload([{**line, 'id': item['id'], 'quantity': '500'}]), 'expected_revision': created['rfq'].get('revision', 0)}
    updated = e.client.put(f"/api/v1/rfqs/{created['rfq']['id']}", json=body)
    assert updated.status_code == 200, updated.text
    with e.db() as db:
        saved = db.get(RFQItem, item['id'])
        assert (saved.specifications, str(saved.quantity), saved.material_id) == ('DN600\nPN16', '500.000', 'dip')
        assert db.scalar(select(func.count()).select_from(MeasurementUnit).where(MeasurementUnit.code == 'MTR')) == 0
