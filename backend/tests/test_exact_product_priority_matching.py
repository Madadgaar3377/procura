"""Exact product matching has priority (incident 2026-12-08, "Tape Cartridge Casio").

An approved supplier whose imported capability links exactly the requested Material Master
product, and whose imported product list names it verbatim, was dropped as a "category
template" because more than ``matching_shared_list_max_suppliers`` suppliers held the same
single-product list. Four suppliers of a related product ("Support Material Casio Tape")
were returned as fuzzy matches instead. The fixture reproduces that data shape with neutral
identifiers; nothing in the engine refers to a supplier, product or RFQ by name.
"""
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import (
    RFQ,
    Capability,
    Category,
    ImportedSupplierTrade,
    Invitation,
    Material,
    Member,
    Organization,
    Outbox,
    PriceBookItem,
    Quotation,
    RFQItem,
    RFQItemMatch,
    RFQMatch,
    SupplierProduct,
    User,
)
from app.modules.matching import hierarchical
from app.modules.matching.hierarchical import EXACT, FUZZY, POTENTIAL_PRODUCT, SUB
from app.modules.matching.router import router as matching_router
from app.modules.matching.service import match_and_invite
from app.security import current_user

TAPE = 'Tape Cartridge Casio'
RELATED = 'Support Material Casio Tape'
# A broad list copied verbatim to many suppliers: a category template, never product evidence.
TEMPLATE = f'{RELATED}; Cable Tie; Cable Tie Base; Earthing Cable Cu PVC'
SHARED = 12   # more suppliers than matching_shared_list_max_suppliers (10)


def org(db, key, *, city='Riyadh', **kw):
    db.add(Organization(id=key, name=kw.pop('name', key), name_normalized=key, city=city, country='Saudi Arabia',
                        is_supplier=True, is_buyer=False, verified_status=kw.pop('verified_status', 'verified'), **kw))


def cap(db, org_id, category, *, city='Riyadh', materials=(), source='admin_import', **kw):
    db.add(Capability(org_id=org_id, category_id=category, city=city, material_ids=list(materials),
                      confirmed=kw.pop('confirmed', True), accepts_rfqs=True,
                      eligibility_status=kw.pop('eligibility_status', 'enabled'), mapping_source=source, **kw))


def trade(db, org_id, text, path='Electrical / Accessories'):
    db.add(ImportedSupplierTrade(org_id=org_id, import_batch_id='batch', raw_trade=text, raw_brands='', raw_type=path,
                                 raw_location='Riyadh', mapping_status='mapped'))


@pytest.fixture
def env():
    engine = create_engine('sqlite:///:memory:', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions() as db:
        db.add(Category(id='elec', code='EL', name_en='Electrical'))
        db.add(Category(id='mech', code='ME', name_en='Mechanical'))
        db.flush()
        db.add_all([Category(id='acc', code='EL1', name_en='Accessories', parent_id='elec'),
                    Category(id='second', code='EL2', name_en='Second Fix', parent_id='elec'),
                    Category(id='tools', code='EL3', name_en='Tools', parent_id='elec'),
                    Category(id='pumps', code='ME1', name_en='Pumps', parent_id='mech')])
        db.flush()
        for mid, name, sub in [('mat-tape', TAPE, 'acc'), ('mat-related', RELATED, 'second'),
                               ('mat-tie', 'Cable Tie', 'second'), ('mat-tagging', 'Casio Tagging Machine', 'tools'),
                               ('mat-pump', 'Booster Pump', 'pumps')]:
            db.add(Material(id=mid, code=mid.upper(), name_en=name, category_id=sub, subcategory_id=sub,
                            main_category_id='mech' if sub == 'pumps' else 'elec', unit='PCS', active=True,
                            discipline='Mechanical' if sub == 'pumps' else 'Electrical'))
        db.add(Organization(id='buyer', name='Buyer Co', name_normalized='buyer co', is_buyer=True, is_supplier=False))
        for uid, admin in (('buyer-user', False), ('admin', True)):
            db.add(User(id=uid, username=uid, phone=f'+96650000{len(uid):04d}', password_hash='x', is_active=True,
                        is_admin=admin))
        db.flush()
        db.add(Member(user_id='buyer-user', organization_id='buyer', role='owner'))

        # The exact product, imported for many suppliers as a one-product subcategory list.
        for n in range(SHARED):
            key = f'exact-{n:02d}'
            org(db, key, profile_status='incomplete')
            cap(db, key, 'acc', materials=['mat-tape'])
            trade(db, key, TAPE)
        # Supplier-specific lists naming the related product (the four former "fuzzy" matches).
        for n in range(4):
            key = f'related-{n}'
            org(db, key)
            cap(db, key, 'second', materials=['mat-related'])
            trade(db, key, f'Low Current System Terminal Block Points; {RELATED}', 'Electrical / Second Fix')
        # A broad category template copied to many suppliers.
        for n in range(SHARED):
            key = f'template-{n:02d}'
            org(db, key)
            cap(db, key, 'second', materials=['mat-related', 'mat-tie'])
            trade(db, key, TEMPLATE, 'Electrical / Second Fix')
        # Same exact product, other circumstances.
        org(db, 'jeddah-exact', city='Jeddah'); cap(db, 'jeddah-exact', 'acc', city='Jeddah', materials=['mat-tape'])
        org(db, 'blank-exact', city=None); cap(db, 'blank-exact', 'acc', city='', materials=['mat-tape'])
        org(db, 'draft-exact', profile_status='draft'); cap(db, 'draft-exact', 'acc', materials=['mat-tape'])
        org(db, 'pending-exact'); cap(db, 'pending-exact', 'acc', materials=['mat-tape'], confirmed=False)
        # Exact product filed under another category by the supplier (catalogue product).
        org(db, 'misfiled-exact'); cap(db, 'misfiled-exact', 'pumps', source='admin')
        db.add(SupplierProduct(org_id='misfiled-exact', material_id='mat-tape', category_id='pumps', status='active'))
        # Exact product on a private price list with another brand.
        org(db, 'brother-exact')
        db.add(PriceBookItem(org_id='brother-exact', material_id='mat-tape', main_category_id='elec', subcategory_id='acc',
                             supplier_description=TAPE, unit='PCS', unit_price=Decimal(12), brand='Brother'))
        # Unrelated tapes and Casio products sharing words with the request.
        org(db, 'tape-co'); cap(db, 'tape-co', 'second')
        trade(db, 'tape-co', 'Masking Tape; Gasket Tape; Tape Measure; Electrical Tape Vinyl', 'Electrical / Second Fix')
        org(db, 'tools-co'); cap(db, 'tools-co', 'tools', materials=['mat-tagging'])
        trade(db, 'tools-co', 'Casio Tagging Machine; Adjustable Wrench', 'Electrical / Tools')
        # Pump supplier (other discipline) and a supplier of the product in another spelling.
        org(db, 'pump-co'); cap(db, 'pump-co', 'pumps', materials=['mat-pump'])
        org(db, 'spelling-co'); cap(db, 'spelling-co', 'second', source='admin')
        trade(db, 'spelling-co', 'Casio Tape Cartrige For Label Printer', 'Electrical / Second Fix')
        db.commit()
    app = FastAPI()
    app.include_router(matching_router)
    from app.modules.capabilities.directory import router as directory_router
    app.include_router(directory_router)

    def dependency():
        with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = dependency
    yield sessions, app
    engine.dispose()


def rfq(db, ref, lines, *, city='Riyadh', instructions=''):
    db.add(RFQ(id=ref, reference=ref, buyer_org_id='buyer', title='Electrical supplies', city=city,
               delivery_country='Saudi Arabia', status='published', additional_instructions=instructions,
               response_deadline=datetime.now(UTC) + timedelta(days=5)))
    db.flush()
    for n, line in enumerate(lines, 1):
        description, material, extra = (line + ({},))[:3] if isinstance(line, tuple) else (line, None, {})
        sub = extra.get('sub', 'acc' if material == 'mat-tape' else None)
        db.add(RFQItem(id=f'{ref}-{n}', rfq_id=ref, line_number=n, description=description, specifications='',
                       unit='PCS', quantity=Decimal(1000), material_id=material, discipline='Electrical',
                       subcategory_id=sub, main_category_id=extra.get('main', 'elec' if sub else None),
                       required_brand=extra.get('brand', '')))
    db.commit()
    return db.get(RFQ, ref)


def lines(db, rfq_id, n=1):
    return {row.supplier_org_id: row for row in db.scalars(select(RFQItemMatch).where(
        RFQItemMatch.rfq_id == rfq_id, RFQItemMatch.rfq_item_id == f'{rfq_id}-{n}'))}


def statuses(db, rfq_id):
    return dict(db.execute(select(RFQMatch.supplier_org_id, RFQMatch.status).where(RFQMatch.rfq_id == rfq_id)).all())


def client(app, sessions, user_id):
    with sessions() as db:
        user = db.get(User, user_id)
    app.dependency_overrides[current_user] = lambda: user
    return TestClient(app)


# 1, 3, 5 ------------------------------------------------------------------------------------

def test_exact_product_shared_by_many_imported_suppliers_ranks_above_related_products(env):
    sessions, _ = env
    with sessions() as db:
        r = rfq(db, 'RFQ-TAPE', [(TAPE, 'mat-tape')])
        summary = match_and_invite(db, r)
        db.commit()
        rows = lines(db, r.id)
        exact = {oid for oid, row in rows.items() if row.match_type == EXACT}
        # Every approved imported supplier of the exact product is an Exact Product Match.
        assert {f'exact-{n:02d}' for n in range(SHARED)} <= exact
        assert rows['exact-00'].evidence_source == 'capability_material'
        assert rows['exact-00'].signals['match_method'] == 'exact_material_link'
        assert rows['exact-00'].signals['evidence_shared_by'] >= SHARED
        # The related product is reviewed, never confirmed or invited.
        assert {f'related-{n}' for n in range(4)} <= {oid for oid, row in rows.items() if row.match_type == POTENTIAL_PRODUCT}
        # Only the misspelt supplier wording of the same product is fuzzy.
        assert {oid for oid, row in rows.items() if row.match_type == FUZZY} == {'spelling-co'}
        assert min(rows[f'exact-{n:02d}'].rank_score for n in range(SHARED)) > max(
            rows[f'related-{n}'].rank_score for n in range(4))
        status = statuses(db, r.id)
        assert all(status[f'exact-{n:02d}'] == 'eligible' for n in range(SHARED))
        assert all(status[f'related-{n}'] == 'potential' for n in range(4))
        invited = set(db.scalars(select(Invitation.supplier_org_id).where(Invitation.rfq_id == r.id)))
        assert {f'exact-{n:02d}' for n in range(SHARED)} <= invited
        assert not invited & {f'related-{n}' for n in range(4)}
        # The broad template list is never product evidence, and no category fallback ran.
        assert not any(k.startswith('template-') for k in rows)
        assert not any(row.match_type == SUB for row in rows.values())
        assert summary['new_invitations'] == len(invited)


def test_single_product_list_is_evidence_but_broad_shared_list_stays_a_template(env):
    sessions, _ = env
    with sessions() as db:
        # Request the related product: the 12 template holders list it only in a broad copied list.
        r = rfq(db, 'RFQ-RELATED', [(RELATED, None, {'sub': 'second'})])
        plan = hierarchical.evaluate(db, r, diagnostics=True)
        entry = plan.items[0]
        assert {f'related-{n}' for n in range(4)} <= {o for o, ev in entry.matches.items() if ev.type == EXACT}
        assert not any(o.startswith('template-') and ev.type in {EXACT, FUZZY} for o, ev in entry.matches.items())
        assert entry.diagnostics['category_template_mentions'] == SHARED
        record = entry.trace['template-00']
        assert record['match_method'] == 'category_template' and 'shared verbatim by 12 suppliers' in record['exclusion_reason']


# 2 ------------------------------------------------------------------------------------------

def test_exact_product_under_a_different_category_is_still_exact_with_a_classification_warning(env):
    sessions, _ = env
    with sessions() as db:
        r = rfq(db, 'RFQ-MISFILED', [(TAPE, 'mat-tape')])
        match_and_invite(db, r)
        db.commit()
        row = lines(db, r.id)['misfiled-exact']
        assert row.match_type == EXACT and row.evidence_source == 'supplier_product'
        assert row.signals['category'] == 'different_category' and row.signals['classification_warning']
        assert statuses(db, r.id)['misfiled-exact'] == 'eligible'


# 4 ------------------------------------------------------------------------------------------

def test_publicly_listed_product_with_a_legitimate_eligibility_restriction_is_excluded(env):
    sessions, app = env
    # The draft supplier's product is shown on its public product list...
    public = client(app, sessions, 'buyer-user').get('/directory/suppliers/draft-exact/products').json()
    assert TAPE in {row['name'] for row in public['items']}
    with sessions() as db:
        r = rfq(db, 'RFQ-RESTRICTED', [(TAPE, 'mat-tape')])
        match_and_invite(db, r)
        db.commit()
        status = statuses(db, r.id)
        # ...but a draft profile and an unapproved capability are not matched or invited.
        assert status['draft-exact'] == 'inactive'
        assert status['pending-exact'] == 'pending_approval'
        invited = set(db.scalars(select(Invitation.supplier_org_id).where(Invitation.rfq_id == r.id)))
        assert not invited & {'draft-exact', 'pending-exact'}


# 6, 7 ---------------------------------------------------------------------------------------

@pytest.mark.parametrize('wording,expected', [
    ('Tape Cartridges Casio', EXACT),          # plural
    ('casio tape-cartridge', EXACT),           # case, punctuation, word order
    ('  Tape   Cartridge   CASIO ', EXACT),    # whitespace
])
def test_wording_variations_of_the_exact_product(env, wording, expected):
    sessions, _ = env
    with sessions() as db:
        r = rfq(db, 'RFQ-WORDING', [(wording, None, {'sub': 'acc'})])
        entry = hierarchical.evaluate(db, r).items[0]
        assert entry.matches['exact-00'].type == expected
        # The misspelt supplier wording is a fuzzy match, never exact.
        assert entry.matches['spelling-co'].type == FUZZY


def test_unrelated_products_sharing_common_words_are_not_matched(env):
    sessions, _ = env
    with sessions() as db:
        r = rfq(db, 'RFQ-TAPE-WORDS', [(TAPE, 'mat-tape')])
        entry = hierarchical.evaluate(db, r).items[0]
        assert 'tape-co' not in entry.matches          # Masking / Gasket Tape, Tape Measure
        assert 'tools-co' not in entry.matches         # Casio Tagging Machine
        assert 'pump-co' not in entry.matches


# 8, 9, 10 -----------------------------------------------------------------------------------

def test_mandatory_brand_mismatch_is_excluded_and_missing_brand_data_is_not(env):
    sessions, _ = env
    with sessions() as db:
        # The requested brand is mandatory (explicit required brand) and named nowhere in the wording.
        r = rfq(db, 'RFQ-BRAND', [(TAPE, 'mat-tape', {'brand': 'Brady'})])
        match_and_invite(db, r)
        db.commit()
        status = statuses(db, r.id)
        assert status['brother-exact'] == 'brand_mismatch'
        assert status['exact-00'] == 'eligible'
        assert lines(db, r.id)['exact-00'].signals['brand'] == 'unconfirmed'


def test_mandatory_delivery_location_mismatch_is_excluded(env):
    sessions, _ = env
    with sessions() as db:
        r = rfq(db, 'RFQ-DELIVERY', [(TAPE, 'mat-tape')], instructions='Delivery to Riyadh only.')
        match_and_invite(db, r)
        db.commit()
        status = statuses(db, r.id)
        assert status['jeddah-exact'] == 'location_mismatch'
        reasons = db.scalar(select(RFQMatch.reasons).where(RFQMatch.rfq_id == r.id, RFQMatch.supplier_org_id == 'jeddah-exact'))
        assert 'Mandatory delivery to Riyadh' in reasons[0]
        # No recorded service area is not a conflict: still matched, flagged unknown.
        assert status['blank-exact'] == 'eligible'
        assert lines(db, r.id)['blank-exact'].signals['location'] == 'unknown'


def test_optional_location_never_rejects(env):
    sessions, _ = env
    with sessions() as db:
        r = rfq(db, 'RFQ-OPTIONAL', [(TAPE, 'mat-tape')])
        match_and_invite(db, r)
        db.commit()
        rows = lines(db, r.id)
        assert rows['jeddah-exact'].match_type == EXACT and rows['jeddah-exact'].signals['location'] == 'not_covered'
        assert rows['blank-exact'].signals['location'] == 'unknown'
        assert rows['exact-00'].rank_score > rows['jeddah-exact'].rank_score
        # The product description is never read as a delivery city.
        r2 = rfq(db, 'RFQ-CITY-TEXT', [(TAPE, 'mat-tape')], city=TAPE, instructions='Delivery to Tape Cartridge Casio only')
        plan = hierarchical.evaluate(db, r2)
        assert plan.city_issue and not plan.mandatory_delivery
        assert 'jeddah-exact' in plan.items[0].matches


# 11, 12, 13 ---------------------------------------------------------------------------------

def test_multiple_items_fallback_and_one_row_per_supplier(env):
    sessions, _ = env
    with sessions() as db:
        r = rfq(db, 'RFQ-MULTI', [(TAPE, 'mat-tape'), ('Helical Bolt Anchor Kit', None, {'sub': 'acc'}),
                                  ('Casio Tagging Machine', 'mat-tagging', {'sub': 'tools'})])
        match_and_invite(db, r)
        db.commit()
        assert lines(db, r.id, 1)['exact-00'].match_type == EXACT
        # No supplier lists line 2: subcategory fallback, never invited for that line.
        assert {row.match_type for row in lines(db, r.id, 2).values()} == {SUB}
        assert lines(db, r.id, 3)['tools-co'].match_type == EXACT
        # Duplicate prevention: one supplier row however many lines and evidence sources.
        count = db.scalar(select(func.count()).select_from(RFQMatch).where(RFQMatch.rfq_id == r.id))
        assert count == db.scalar(select(func.count(func.distinct(RFQMatch.supplier_org_id))).where(RFQMatch.rfq_id == r.id))
        inv = db.scalar(select(Invitation).where(Invitation.rfq_id == r.id, Invitation.supplier_org_id == 'exact-00'))
        assert inv.matched_item_ids == [f'{r.id}-1']
        assert statuses(db, r.id)['exact-00'] == 'partial'


# 14, 15 -------------------------------------------------------------------------------------

def test_repeated_matching_creates_no_duplicate_invitations_or_notifications(env):
    sessions, _ = env
    with sessions() as db:
        r = rfq(db, 'RFQ-REPEAT', [(TAPE, 'mat-tape')])
        match_and_invite(db, r)
        db.commit()
        counts = lambda: tuple(db.scalar(select(func.count()).select_from(m)) for m in (Invitation, Outbox, RFQItemMatch))
        first = counts()
        assert match_and_invite(db, r)['new_invitations'] == 0
        db.commit()
        assert counts() == first


def test_existing_rfq_rematch_preview_and_confirmed_apply(env):
    sessions, app = env
    with sessions() as db:
        r = rfq(db, 'RFQ-OLD', [(TAPE, 'mat-tape')])
        # Saved results of the previous engine: the four related suppliers as fuzzy matches, one invited and quoted.
        for n in range(4):
            key = f'related-{n}'
            db.add(RFQMatch(rfq_id=r.id, supplier_org_id=key, score=75, status='eligible',
                            reasons=['active supplier company', f'item:{r.id}-1', f'family_item:{r.id}-1']))
            db.add(RFQItemMatch(rfq_id=r.id, rfq_item_id=f'{r.id}-1', supplier_org_id=key, stage=1, match_type=FUZZY,
                                evidence_source='imported_product', evidence_text=RELATED, coverage=0.667, rank_score=90))
        db.add(Invitation(id='inv-old', rfq_id=r.id, supplier_org_id='related-0', status='invited',
                          matched_item_ids=[f'{r.id}-1']))
        db.add(Quotation(rfq_id=r.id, invitation_id='inv-old', supplier_org_id='related-0', status='submitted'))
        db.commit()
    assert client(app, sessions, 'buyer-user').get('/matching/admin/rfqs/RFQ-OLD/rematch-preview').status_code == 403
    admin = client(app, sessions, 'admin')
    preview = admin.get('/matching/admin/rfqs/RFQ-OLD/rematch-preview').json()
    assert preview['match_type_counts']['previous'] == {FUZZY: 4}
    assert preview['match_type_counts']['proposed'][EXACT] >= SHARED
    new = {row['supplier_org_id']: row for row in preview['newly_discovered']}
    assert new['exact-00']['proposed'] == EXACT and new['exact-00']['supplier_product'] == TAPE
    assert {row['supplier_org_id'] for row in preview['downgraded']} == {f'related-{n}' for n in range(4)}
    assert preview['exclusion_reasons']['inactive']['count'] >= 1          # the draft supplier
    assert preview['invitations_that_would_be_created'] >= SHARED
    with sessions() as db:   # the dry run wrote nothing
        assert db.scalar(select(func.count()).select_from(RFQItemMatch)) == 4
        assert db.scalar(select(func.count()).select_from(Invitation)) == 1
    assert admin.post('/matching/admin/rfqs/RFQ-OLD/rematch-apply', json={'confirm_reference': 'RFQ-X'}).status_code == 409
    applied = admin.post('/matching/admin/rfqs/RFQ-OLD/rematch-apply', json={'confirm_reference': 'RFQ-OLD'})
    assert applied.status_code == 200 and applied.json()['invitations_sent'] == 0
    with sessions() as db:
        status = statuses(db, 'RFQ-OLD')
        assert status['exact-00'] == 'eligible' and status['related-0'] == 'potential'
        # The historical invitation and quotation are untouched; nothing was sent.
        assert [(i.id, i.status) for i in db.scalars(select(Invitation))] == [('inv-old', 'invited')]
        assert db.scalar(select(func.count()).select_from(Quotation)) == 1
        assert db.scalar(select(func.count()).select_from(Outbox)) == 0
    # Sending invitations afterwards invites only confirmed product matches, once.
    with sessions() as db:
        summary = match_and_invite(db, db.get(RFQ, 'RFQ-OLD'))
        db.commit()
        again = match_and_invite(db, db.get(RFQ, 'RFQ-OLD'))
        db.commit()
        invited = set(db.scalars(select(Invitation.supplier_org_id).where(Invitation.rfq_id == 'RFQ-OLD')))
        assert summary['new_invitations'] >= SHARED and again['new_invitations'] == 0
        assert {f'exact-{n:02d}' for n in range(SHARED)} <= invited
        assert not invited & {'related-1', 'related-2', 'related-3'}
        assert db.scalar(select(func.count()).select_from(Quotation)) == 1


# Potential products, diagnostics, buyer results ----------------------------------------------

def test_related_product_alone_is_a_potential_match_for_buyer_review(env):
    sessions, app = env
    with sessions() as db:
        # Without the exact suppliers: the related product is reviewed, not a fuzzy match.
        for key in [*(f'exact-{n:02d}' for n in range(SHARED)), 'jeddah-exact', 'blank-exact', 'misfiled-exact', 'brother-exact']:
            db.get(Organization, key).is_active = False
        db.commit()
        r = rfq(db, 'RFQ-REVIEW', [(TAPE, None, {'sub': 'acc'})])
        summary = match_and_invite(db, r)
        db.commit()
        rows = lines(db, r.id)
        assert {row.match_type for oid, row in rows.items() if oid.startswith('related-')} == {POTENTIAL_PRODUCT}
        # Only the confirmed (fuzzy, misspelt) product supplier is invited and auto-quoted.
        assert summary['new_invitations'] == 1
        assert set(db.scalars(select(Invitation.supplier_org_id).where(Invitation.rfq_id == r.id))) == {'spelling-co'}
        prepared = [e.payload['supplier_org_id'] for e in db.scalars(select(Outbox).where(Outbox.event == 'quotation.auto_prepare'))]
        assert prepared == ['spelling-co']
    buyer = client(app, sessions, 'buyer-user')
    body = buyer.get('/matching/rfqs/RFQ-REVIEW/results?view=potential&limit=50').json()
    related = next(m for m in body['matches'] if m['supplier_org_id'] == 'related-0')
    detail = related['item_matches'][0]
    assert detail['match_label'] == 'Potential Product Match' and detail['supplier_product'] == RELATED
    assert detail['availability_confirmed'] is False and detail['matched_keywords'] == ['tape', 'casio']
    assert detail['missing_keywords'] == ['cartridge'] and any('does not establish' in why for why in detail['why'])
    assert related['availability_note'] == hierarchical.POTENTIAL_PRODUCT_NOTICE
    # The buyer may invite it explicitly; the supplier must confirm availability, no automatic quotation.
    invited = buyer.post('/matching/rfqs/RFQ-REVIEW/potential-invitations', json={'supplier_org_ids': ['related-0']}).json()
    assert invited['invited'] == 1
    with sessions() as db:
        inv = db.scalar(select(Invitation).where(Invitation.rfq_id == 'RFQ-REVIEW', Invitation.supplier_org_id == 'related-0'))
        assert inv.match_evidence['RFQ-REVIEW-1']['availability_confirmation_required'] is True
        from app.modules.quotations.automation import prepare_invitation_quote
        assert prepare_invitation_quote(db, inv.id) is None


def test_admin_supplier_trace_explains_matches_and_exclusions(env):
    sessions, app = env
    with sessions() as db:
        rfq(db, 'RFQ-TRACE', [(TAPE, 'mat-tape')])
    assert client(app, sessions, 'buyer-user').get(
        '/matching/admin/rfqs/RFQ-TRACE/supplier-trace?supplier_org_id=exact-00').status_code == 403
    admin = client(app, sessions, 'admin')
    exact = admin.get('/matching/admin/rfqs/RFQ-TRACE/supplier-trace?supplier_org_id=exact-00').json()['records'][0]
    assert exact['result'] == EXACT and exact['match_method'] == 'exact_material_link'
    assert exact['eligibility_status'] == 'eligible' and exact['final_ranking'] >= 1
    assert exact['similarity']['trigram_similarity'] == 1.0 and exact['category_compatibility'] == 'same_subcategory'
    draft = admin.get('/matching/admin/rfqs/RFQ-TRACE/supplier-trace?supplier_org_id=draft-exact').json()['records'][0]
    assert draft['result'] == 'not_matched' and draft['eligibility_status'] == 'inactive'
    assert 'draft' in draft['exclusion_reason']
    pump = admin.get('/matching/admin/rfqs/RFQ-TRACE/supplier-trace?supplier_org_id=pump-co').json()['records'][0]
    assert pump['match_method'] == 'no_evidence' and 'neither' in pump['exclusion_reason']
    evaluation = admin.get('/matching/admin/rfqs/RFQ-TRACE/evaluation?limit_per_line=5').json()
    assert len(evaluation['records']) == 5 and evaluation['records'][0]['result'] == EXACT
    with sessions() as db:   # diagnostics are computed live and never stored
        assert db.scalar(select(func.count()).select_from(RFQItemMatch)) == 0


def test_trigram_similarity_matches_pg_trgm():
    from app.modules.matching.hierarchical import trigram_similarity
    assert trigram_similarity('word', 'word') == 1.0
    assert trigram_similarity('word', 'two words') == 0.364   # SELECT similarity('word', 'two words')
    assert trigram_similarity('', 'x') == 0.0
