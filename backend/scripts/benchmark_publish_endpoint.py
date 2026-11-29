"""Measure the real POST /rfqs/{id}/publish endpoint, matching worker, and saved results.

Usage: python -P scripts/benchmark_publish_endpoint.py <backend_dir> <label> <suppliers> [<suppliers> ...]
Uses a disposable SQLite file per run; never sends email/SMS (MOCK_NOTIFICATIONS).
"""
import os, sys, tempfile, time, statistics, json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

backend, label, tiers = sys.argv[1], sys.argv[2], [int(x) for x in sys.argv[3:]]
sys.path.insert(0, backend)
os.environ.update(APP_ENV='test', MOCK_NOTIFICATIONS='true', REDIS_URL='',
                  DATABASE_URL='sqlite:///:memory:')
import logging; logging.disable(logging.WARNING)

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from app.database import Base, get_db
from app.models import (Capability, Category, Contact, Material, MeasurementUnit, Member,
                        Organization, Outbox, RFQ, RFQItem, User)
from app.modules.matching.router import router as matching_router
from app.modules.rfqs.router import router as rfq_router
from app.security import current_user

ELIGIBLE = 60
REPEATS = 3


def seed(sessions, n):
    with sessions() as db:
        db.add(MeasurementUnit(code='EA', name_en='Each', active=True))
        main = Category(code='ELEC', name_en='Electrical', normalized_name='electrical', active=True); db.add(main); db.flush()
        subs = []
        for s in range(6):
            sc = Category(code=f'ELEC-{s}', name_en=f'Electrical Sub {s}', normalized_name=f'electrical sub {s}', parent_id=main.id, active=True)
            db.add(sc); db.flush(); subs.append(sc)
        target = subs[0]
        m1 = Material(code='MAT-1', name_en='Copper Cable 16mm', category_id=target.id, main_category_id=main.id, subcategory_id=target.id, unit='EA', active=True, version=1)
        m2 = Material(code='MAT-2', name_en='Circuit Breaker 63A', category_id=target.id, main_category_id=main.id, subcategory_id=target.id, unit='EA', active=True, version=1)
        db.add_all([m1, m2]); db.flush()
        user = User(username='bench-buyer', phone='+966500000001', phone_e164='+966500000001', password_hash='x', is_active=True)
        buyer = Organization(name='Bench Buyer', name_normalized='bench buyer', is_buyer=True, is_supplier=False, city='Riyadh')
        db.add_all([user, buyer]); db.flush()
        db.add(Member(user_id=user.id, organization_id=buyer.id, role='owner'))
        orgs = [Organization(name=f'Supplier {i:05d}', name_normalized=f'supplier {i:05d}', is_supplier=True, is_buyer=False,
                             is_active=True, verified_status='verified', city='Riyadh') for i in range(n)]
        db.add_all(orgs); db.flush()
        rows = []
        for i, org in enumerate(orgs):
            if i < ELIGIBLE:
                rows.append(Capability(org_id=org.id, category_id=target.id, city='Riyadh', confirmed=True, accepts_rfqs=True,
                                       eligibility_status='enabled', material_ids=[m1.id, m2.id]))
                rows.append(Contact(org_id=org.id, name=f'Sales {i}', email=f's{i}@bench.invalid', phone=f'+96650200{i:04d}',
                                    phone_normalized=f'+96650200{i:04d}', is_primary=True))
            else:
                rows.append(Capability(org_id=org.id, category_id=subs[1 + i % 5].id, city='Jeddah', confirmed=True,
                                       accepts_rfqs=True, eligibility_status='enabled', material_ids=[]))
        db.add_all(rows)
        rfq = RFQ(reference=f'RFQ-HTTP-{n}', buyer_org_id=buyer.id, title='Bench', city='Riyadh', status='draft',
                  response_deadline=datetime.now(UTC) + timedelta(days=7))
        db.add(rfq); db.flush()
        db.add(RFQItem(rfq_id=rfq.id, material_id=m1.id, main_category_id=main.id, subcategory_id=target.id, description=m1.name_en, specifications='', unit='EA', quantity=Decimal('10')))
        db.add(RFQItem(rfq_id=rfq.id, material_id=m2.id, main_category_id=main.id, subcategory_id=target.id, description=m2.name_en, specifications='', unit='EA', quantity=Decimal('5')))
        db.commit()
        return user.id, rfq.id


def run(n):
    tmp = tempfile.NamedTemporaryFile(prefix='procura_http_', suffix='.db', delete=False); tmp.close()
    eng = create_engine(f'sqlite:///{tmp.name}', connect_args={'check_same_thread': False})
    Base.metadata.create_all(eng)
    sessions = sessionmaker(bind=eng, expire_on_commit=False)
    uid, rfq_id = seed(sessions, n)
    app = FastAPI(); app.include_router(rfq_router, prefix='/api/v1'); app.include_router(matching_router, prefix='/api/v1')
    def override():
        with sessions() as db: yield db
    app.dependency_overrides[get_db] = override
    with sessions() as db: actor = db.get(User, uid)
    app.dependency_overrides[current_user] = lambda: actor
    client = TestClient(app)
    t = time.perf_counter(); r = client.post(f'/api/v1/rfqs/{rfq_id}/publish'); publish_ms = (time.perf_counter() - t) * 1000
    assert r.status_code == 200, r.text
    pub = r.json()
    from app.notification_worker import process_batch
    t = time.perf_counter(); polls = 0
    while True:
        with sessions() as db:
            job = db.scalar(select(Outbox).where(Outbox.event == 'rfq.published'))
            if job.status in ('processed', 'failed'): break
            process_batch(db, lane='matching'); polls += 1
        if polls > 200: break
    worker_ms = (time.perf_counter() - t) * 1000
    with sessions() as db:
        job = db.scalar(select(Outbox).where(Outbox.event == 'rfq.published'))
        job_ms = (job.payload or {}).get('matching_duration_ms')
    t = time.perf_counter(); res = client.get(f'/api/v1/matching/rfqs/{rfq_id}/results?limit=25&offset=0'); results_ms = (time.perf_counter() - t) * 1000
    assert res.status_code == 200, res.text
    body = res.json()
    eng.dispose(); os.unlink(tmp.name)
    return dict(publish_ms=publish_ms, publish_status=pub.get('matching_status'), worker_ms=worker_ms, job_ms=job_ms,
                results_ms=results_ms, matched=body.get('matched_suppliers'), status=body.get('matching_status'))


out = {}
for n in tiers:
    samples = [run(n) for _ in range(REPEATS)]
    out[n] = samples
    def rng(k):
        vals = [s[k] for s in samples if s[k] is not None]
        return f'{min(vals):.0f}-{max(vals):.0f} (median {statistics.median(vals):.0f})' if vals else 'n/a'
    print(f'[{label}] suppliers={n} publish_http_ms={rng("publish_ms")} publish_status={samples[-1]["publish_status"]} '
          f'worker_after_publish_ms={rng("worker_ms")} job_matching_ms={rng("job_ms")} results_http_ms={rng("results_ms")} '
          f'matched={samples[-1]["matched"]} final_status={samples[-1]["status"]}', flush=True)
