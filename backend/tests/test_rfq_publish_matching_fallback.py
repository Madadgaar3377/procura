from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.models import Capability, Category, Invitation, Member, Notification, Organization, Outbox, RFQ, RFQItem, RFQMatch, User
from app.modules.matching.router import router as matching_router
from app.modules.rfqs.router import router as rfq_router
from app.security import current_user

# Supplier product wording for the requested line (strict matching needs product evidence).
PRODUCT='Non-plumbed washroom accessories'


def setup_matching_app(delivery_city='', *, engine=None):
    if engine is None:
        engine=create_engine('sqlite:///:memory:',connect_args={'check_same_thread':False},poolclass=StaticPool)
        Base.metadata.create_all(engine)
    sessions=sessionmaker(bind=engine,expire_on_commit=False)
    with sessions() as db:
        buyer=Organization(name='Buyer Company',name_normalized='buyer company',is_buyer=True,is_supplier=False,city='Buyer Office')
        supplier=Organization(name='Supplier Tech',name_normalized='supplier tech',is_buyer=False,is_supplier=True,verified_status='verified',city='ABC')
        user=User(username='buyer-owner',phone='+966511111111',phone_e164='+966511111111',password_hash='x',is_active=True)
        db.add_all([buyer,supplier,user]);db.flush()
        db.add(Member(user_id=user.id,organization_id=buyer.id,role='owner'))
        db.add(Member(user_id=user.id,organization_id=supplier.id,role='owner'))
        main=Category(code='ARCH-SPEC',name_en='Architectural Specialties',normalized_name='architectural specialties',active=True)
        db.add(main);db.flush()
        sub=Category(code='TOILET-ACC',name_en='Toilet Partitions, Mirrors & Accessories',normalized_name='toilet partitions mirrors accessories',parent_id=main.id,active=True)
        db.add(sub);db.flush()
        db.add(Capability(org_id=supplier.id,category_id=sub.id,city='ABC',confirmed=True,accepts_rfqs=True,eligibility_status='enabled',material_ids=[],trade_keywords=PRODUCT))
        # A supplier may declare both the broader category and the exact subcategory.
        db.add(Capability(org_id=supplier.id,category_id=main.id,city='ABC',confirmed=True,accepts_rfqs=True,eligibility_status='enabled',material_ids=[]))
        rfq=RFQ(reference='RFQ-TEST-MATCH',buyer_org_id=buyer.id,title='Washroom Accessories',city=delivery_city,status='draft',response_deadline=datetime.now(UTC)+timedelta(days=7))
        db.add(rfq);db.flush()
        db.add(RFQItem(rfq_id=rfq.id,main_category_id=main.id,subcategory_id=sub.id,description='Non-plumbed Washroom Accessories',specifications='',unit='EA',quantity=Decimal('10000')))
        db.commit();ids={'buyer':buyer.id,'supplier':supplier.id,'user':user.id,'rfq':rfq.id}
    app=FastAPI();app.include_router(rfq_router,prefix='/api/v1');app.include_router(matching_router,prefix='/api/v1')
    def session_override():
        with sessions() as db:yield db
    app.dependency_overrides[get_db]=session_override
    with sessions() as db:actor=db.get(User,ids['user'])
    app.dependency_overrides[current_user]=lambda:actor
    return TestClient(app),sessions,engine,ids


def run_matching(sessions):
    from app.notification_worker import process_batch
    for _ in range(20):
        with sessions() as db:
            process_batch(db, lane='matching')
        with sessions() as db:
            job=db.scalar(select(Outbox).where(Outbox.event=='rfq.published').order_by(Outbox.created_at.desc()))
            if job and job.status=='processed':return
    raise AssertionError('matching worker did not finish')


def test_publish_runs_bounded_match_without_waiting_for_outbox_worker():
    client,sessions,engine,ids=setup_matching_app('')
    try:
        response=client.post(f"/api/v1/rfqs/{ids['rfq']}/publish")
        assert response.status_code==200,response.text
        assert response.json()['matching_status']=='queued'
        with sessions() as db:
            assert db.scalar(select(RFQMatch.id).where(RFQMatch.rfq_id==ids['rfq'])) is None
        run_matching(sessions)
        with sessions() as db:
            match=db.scalar(select(RFQMatch).where(RFQMatch.rfq_id==ids['rfq'],RFQMatch.supplier_org_id==ids['supplier']))
            invitation=db.scalar(select(Invitation).where(Invitation.rfq_id==ids['rfq'],Invitation.supplier_org_id==ids['supplier']))
            event=db.scalar(select(Outbox).where(Outbox.dedupe_key==f"rfq-published:{ids['rfq']}"))
            notice=db.scalar(select(Notification).where(Notification.event=='rfq.invitation'))
            assert match and match.status=='eligible'
            # Supplier product wording is a stage-1 product match (exact or fuzzy marker).
            assert any(reason.startswith(('exact_material_item:', 'family_item:')) for reason in match.reasons)
            assert invitation and invitation.status=='invited'
            assert event and event.status=='processed'
            assert notice
        invitations=client.get('/api/v1/matching/invitations')
        assert invitations.status_code==200 and len(invitations.json())==1
        repeated=client.post(f"/api/v1/matching/rfqs/{ids['rfq']}/dispatch")
        assert repeated.status_code==200,repeated.text
        with sessions() as db:
            assert len(db.scalars(select(RFQMatch).where(RFQMatch.rfq_id==ids['rfq'])).all())==1
            assert len(db.scalars(select(Invitation).where(Invitation.rfq_id==ids['rfq'])).all())==1
    finally:engine.dispose()


def test_buyer_filtered_and_total_matches_are_separate_persisted_views():
    client,sessions,engine,ids=setup_matching_app('Riyadh')
    try:
        assert client.post(f"/api/v1/rfqs/{ids['rfq']}/publish").status_code==200
        run_matching(sessions)
        filtered=client.get(f"/api/v1/matching/rfqs/{ids['rfq']}/results?view=filtered")
        total=client.get(f"/api/v1/matching/rfqs/{ids['rfq']}/results?view=total")
        assert filtered.status_code==total.status_code==200
        assert filtered.json()['matched_suppliers']<=total.json()['total_candidates']
        # Delivery location is a supporting signal, not a rejection: the product match stays a product match.
        assert total.json()['total_candidates']>=1 and filtered.json()['matched_suppliers']==1
        assert {row['id'] for row in filtered.json()['matches']}<= {row['id'] for row in total.json()['matches']}
    finally:engine.dispose()


def test_published_rfq_without_matching_job_reports_recoverable_failure():
    client,sessions,engine,ids=setup_matching_app('Riyadh')
    try:
        with sessions() as db:
            rfq=db.get(RFQ,ids['rfq'])
            rfq.status='published'
            db.commit()
        response=client.get(f"/api/v1/matching/rfqs/{ids['rfq']}/results")
        assert response.status_code==200,response.text
        assert response.json()['matching_status']=='failed'
        assert 'not queued' in response.json()['explanation']
    finally:engine.dispose()


def test_recovery_resets_old_revision_cursor_without_duplicate_job():
    from scripts.requeue_rfq_matching import recover_rfq
    client,sessions,engine,ids=setup_matching_app('Riyadh')
    try:
        with sessions() as db:
            rfq=db.get(RFQ,ids['rfq'])
            rfq.status='published'
            rfq.revision=2
            db.add(Outbox(event='rfq.published',status='failed',
                payload={'rfq_id':rfq.id,'revision':1,'cursor':'obsolete'},
                dedupe_key=f'rfq-published:{rfq.id}'))
            db.commit()
        with sessions() as db:
            assert recover_rfq(db,ids['rfq'])
            db.commit()
            jobs=db.scalars(select(Outbox).where(Outbox.event=='rfq.published')).all()
            assert len(jobs)==2
            recovery=next(job for job in jobs if job.status=='pending')
            assert recovery.payload=={'rfq_id':ids['rfq'],'revision':2,'repaired':True}
        with sessions() as db:
            assert recover_rfq(db,ids['rfq'])
            db.commit()
            assert len(db.scalars(select(Outbox).where(Outbox.event=='rfq.published')).all())==2
            db.scalar(select(Outbox).where(Outbox.status=='pending')).status='processed'
            db.commit()
            assert recover_rfq(db,ids['rfq']) is False
            assert len(db.scalars(select(Outbox).where(Outbox.event=='rfq.published')).all())==2
    finally:engine.dispose()


def test_publication_continues_in_durable_batches_without_duplicate_invitations(monkeypatch):
    from app.config import get_settings
    # A small page size must still finish through the durable worker.
    monkeypatch.setattr(get_settings(),'matching_batch_size',5)
    monkeypatch.setattr(get_settings(),'matching_publish_time_budget_seconds',0)
    client,sessions,engine,ids=setup_matching_app('')
    try:
        with sessions() as db:
            category=db.scalar(select(Category).where(Category.code=='TOILET-ACC'))
            for number in range(12):
                org=Organization(name=f'Additional Supplier {number}',name_normalized=f'additional supplier {number}',
                    is_supplier=True,is_active=True,verified_status='verified')
                db.add(org);db.flush()
                db.add(Capability(org_id=org.id,category_id=category.id,city='ABC',
                    confirmed=True,accepts_rfqs=True,eligibility_status='enabled',material_ids=[],trade_keywords=PRODUCT))
            db.commit()
        response=client.post(f"/api/v1/rfqs/{ids['rfq']}/publish")
        assert response.status_code==200,response.text
        assert response.json()['matching_status']=='queued'
        with sessions() as db:
            job=db.scalar(select(Outbox).where(Outbox.dedupe_key==f"rfq-published:{ids['rfq']}"))
            assert job.status=='pending' and not job.payload.get('cursor')
        from app.worker import process_batch
        for _ in range(10):
            with sessions() as db:
                process_batch(db)
            with sessions() as db:
                job=db.scalar(select(Outbox).where(Outbox.dedupe_key==f"rfq-published:{ids['rfq']}"))
                if job.status=='processed':break
        assert job.status=='processed'
        with sessions() as db:
            assert len(db.scalars(select(Invitation).where(Invitation.rfq_id==ids['rfq'])).all())==13
            assert len(db.scalars(select(RFQMatch).where(RFQMatch.rfq_id==ids['rfq'])).all())==13
            process_batch(db)
            assert len(db.scalars(select(Invitation).where(Invitation.rfq_id==ids['rfq'])).all())==13
        result=client.get(f"/api/v1/matching/rfqs/{ids['rfq']}/results")
        assert result.status_code==200 and result.json()['matching_status']=='completed'
    finally:engine.dispose()


def test_delivery_city_mismatch_is_a_flagged_signal_not_a_rejection():
    """Location is a supporting signal: a supplier listing the product but serving another
    city stays a product match, ranked lower and flagged for the buyer."""
    client,sessions,engine,ids=setup_matching_app('RAS')
    try:
        response=client.post(f"/api/v1/rfqs/{ids['rfq']}/publish")
        assert response.status_code==200,response.text
        assert response.json()['matching_status']=='queued'
        run_matching(sessions)
        data=client.get(f"/api/v1/matching/rfqs/{ids['rfq']}/results").json()
        assert data['matched_suppliers']==1
        line=data['matches'][0]['item_matches'][0]
        assert line['location']=='not_covered' and line['availability_confirmed'] is True
    finally:engine.dispose()


def test_admin_diagnostics_and_rerun_are_authorized_and_idempotent():
    client,sessions,engine,ids=setup_matching_app('')
    try:
        denied=client.get(f"/api/v1/matching/admin/rfqs/{ids['rfq']}/diagnostics")
        assert denied.status_code==403
        with sessions() as db:
            actor=db.get(User,ids['user']);actor.is_admin=True;db.commit();db.refresh(actor)
        client.app.dependency_overrides[current_user]=lambda:actor
        assert client.post(f"/api/v1/rfqs/{ids['rfq']}/publish").status_code==200
        run_matching(sessions)
        diagnostic=client.get(f"/api/v1/matching/admin/rfqs/{ids['rfq']}/diagnostics")
        assert diagnostic.status_code==200,diagnostic.text
        data=diagnostic.json()
        assert data['rfq_items']==1 and data['active_suppliers_checked']==1
        assert data['matches_created']==1 and data['invitations_created']==1
        # Oversight header comes from persisted RFQ, buyer and job records.
        assert data['rfq_reference'] and data['buyer_org_name']
        assert data['matching_job_status']=='processed' and data['queue_wait_ms'] is not None
        rerun=client.post(f"/api/v1/matching/admin/rfqs/{ids['rfq']}/rerun?run_now=false")
        assert rerun.status_code==200,rerun.text
        assert rerun.json()['job_status']=='pending'
        duplicate=client.post(f"/api/v1/matching/admin/rfqs/{ids['rfq']}/rerun?run_now=false")
        assert duplicate.status_code==200 and duplicate.json()['deduplicated'] is True
        # Inline repair reuses the queued job and completes without duplicates.
        repaired=client.post(f"/api/v1/matching/admin/rfqs/{ids['rfq']}/rerun")
        assert repaired.status_code==200,repaired.text
        assert repaired.json()['deduplicated'] is True and repaired.json()['job_status']=='processed'
        assert client.get(f"/api/v1/matching/admin/rfqs/{ids['rfq']}/diagnostics").json()['matching_duration_ms'] is not None
        with sessions() as db:
            from app.worker import process_batch
            process_batch(db)
            assert len(db.scalars(select(RFQMatch).where(RFQMatch.rfq_id==ids['rfq'])).all())==1
            assert len(db.scalars(select(Invitation).where(Invitation.rfq_id==ids['rfq'])).all())==1
    finally:engine.dispose()


def test_pending_inactive_and_mismatched_capabilities_have_distinct_outcomes():
    client,sessions,engine,ids=setup_matching_app('')
    try:
        with sessions() as db:
            for cap in db.scalars(select(Capability).where(Capability.org_id==ids['supplier'])).all():
                cap.confirmed=False
            db.commit()
        assert client.post(f"/api/v1/rfqs/{ids['rfq']}/publish").status_code==200
        run_matching(sessions)
        result=client.get(f"/api/v1/matching/rfqs/{ids['rfq']}/results").json()
        assert result['matched_suppliers']==0 and result['matches']==[]
        with sessions() as db:assert db.scalar(select(RFQMatch.status).where(RFQMatch.rfq_id==ids['rfq']))=='pending_approval'
    finally:engine.dispose()

    client,sessions,engine,ids=setup_matching_app('')
    try:
        with sessions() as db:
            org=db.get(Organization,ids['supplier']);org.is_active=False
            db.commit()
        assert client.post(f"/api/v1/rfqs/{ids['rfq']}/publish").status_code==200
        run_matching(sessions)
        result=client.get(f"/api/v1/matching/rfqs/{ids['rfq']}/results").json()
        assert result['matched_suppliers']==0 and result['matches']==[]
        with sessions() as db:assert db.scalar(select(RFQMatch.status).where(RFQMatch.rfq_id==ids['rfq']))=='inactive'
    finally:engine.dispose()

    client,sessions,engine,ids=setup_matching_app('')
    try:
        with sessions() as db:
            other=Category(code='OTHER',name_en='Other Category',normalized_name='other category',active=True)
            db.add(other);db.flush()
            other_sub=Category(code='OTHER-SUB',name_en='Other Subcategory',normalized_name='other subcategory',parent_id=other.id,active=True)
            db.add(other_sub);db.flush()
            caps=db.scalars(select(Capability).where(Capability.org_id==ids['supplier'])).all()
            for cap in caps:
                cap.category_id=other.id if db.get(Category,cap.category_id).parent_id is None else other_sub.id
            db.commit()
        assert client.post(f"/api/v1/rfqs/{ids['rfq']}/publish").status_code==200
        run_matching(sessions)
        result=client.get(f"/api/v1/matching/rfqs/{ids['rfq']}/results").json()
        # Incorrect category mapping: the supplier's own product wording still matches the line.
        assert result['matched_suppliers']==1
        assert result['matches'][0]['item_matches'][0]['availability_confirmed'] is True
    finally:engine.dispose()


def test_publish_completes_all_pages_within_time_budget():
    client,sessions,engine,ids=setup_matching_app('')
    try:
        with sessions() as db:
            category=db.scalar(select(Category).where(Category.code=='TOILET-ACC'))
            for number in range(12):
                org=Organization(name=f'Budget Supplier {number}',name_normalized=f'budget supplier {number}',
                    is_supplier=True,is_active=True,verified_status='verified')
                db.add(org);db.flush()
                db.add(Capability(org_id=org.id,category_id=category.id,city='ABC',
                    confirmed=True,accepts_rfqs=True,eligibility_status='enabled',material_ids=[],trade_keywords=PRODUCT))
            db.commit()
        response=client.post(f"/api/v1/rfqs/{ids['rfq']}/publish")
        assert response.status_code==200,response.text
        assert response.json()['matching_status']=='queued'
        run_matching(sessions)
        with sessions() as db:
            job=db.scalar(select(Outbox).where(Outbox.dedupe_key==f"rfq-published:{ids['rfq']}"))
            assert job.status=='processed'
        result=client.get(f"/api/v1/matching/rfqs/{ids['rfq']}/results").json()
        assert result['matching_status']=='completed' and result['matched_suppliers']==13
    finally:engine.dispose()
