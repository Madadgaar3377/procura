"""Tests for Supplier Company Logo Upload with Cloudflare R2 Integration."""
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import storage as storage_mod
from app.config import get_settings
from app.database import Base, get_db
from app.models import Member, Organization, StoredFile, User
from app.modules.capabilities.directory import router as directory_router
from app.modules.capabilities.router import router as capabilities_router
from app.modules.files.router import router as files_router
from app.modules.organizations.router import router as org_router
from app.modules.procurement.branding import organization_logo
from app.security import current_user


def _make_png(color=(37, 99, 235), size=(120, 60)) -> bytes:
    buf = BytesIO()
    Image.new('RGB', size, color=color).save(buf, format='PNG')
    return buf.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    engine = create_engine('sqlite:///:memory:', poolclass=StaticPool, connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    actor = ['admin']
    r2_store: dict[str, tuple[str, bytes, str]] = {}
    fail_upload = [False]

    with sessions() as db:
        db.add_all([
            User(id='admin', username='admin_user', phone='+966500000011', password_hash='x', is_active=True, is_admin=True),
            User(id='sup1', username='sup1_user', phone='+966500000012', password_hash='x', is_active=True, is_admin=False),
            User(id='sup2', username='sup2_user', phone='+966500000013', password_hash='x', is_active=True, is_admin=False),
        ])
        db.add_all([
            Organization(id='sup1-org', name='Alpha Pipes Co', name_normalized='alpha pipes co', city='Riyadh', is_buyer=False, is_supplier=True, verified_status='verified', is_active=True),
            Organization(id='sup2-org', name='Beta Valves Co', name_normalized='beta valves co', city='Jeddah', is_buyer=False, is_supplier=True, verified_status='verified', is_active=True),
        ])
        db.flush()
        db.add_all([
            Member(user_id='sup1', organization_id='sup1-org', role='owner'),
            Member(user_id='sup2', organization_id='sup2-org', role='owner'),
        ])
        db.commit()

    settings = get_settings()
    monkeypatch.setattr(settings, 'r2_enabled', True)
    monkeypatch.setattr(settings, 'r2_public_bucket', 'procumaterial-public')
    monkeypatch.setattr(settings, 'r2_private_bucket', 'procumaterial-private')
    monkeypatch.setattr(settings, 'r2_public_base_url', 'https://assets.procumaterial.com')
    monkeypatch.setattr(settings, 'upload_dir', str(tmp_path))

    def fake_upload(bucket_type, key, source, content_type, cache_control='private, no-store', max_bytes=None):
        if fail_upload[0]:
            raise storage_mod.StorageUnavailable('Simulated R2 outage')
        data = source.read()
        r2_store[key] = (bucket_type, data, content_type)
        return {'size_bytes': len(data), 'etag': 'etag123', 'checksum_sha256': 'sha256abc'}

    def fake_delete(bucket_type, key):
        r2_store.pop(key, None)

    def fake_stream(bucket_type, key):
        if key not in r2_store:
            raise FileNotFoundError(key)
        _, data, ct = r2_store[key]
        return data, ct, len(data)

    monkeypatch.setattr(storage_mod, 'upload_file', fake_upload)
    monkeypatch.setattr(storage_mod, 'delete_object', fake_delete)
    monkeypatch.setattr(storage_mod, 'stream_object', fake_stream)
    monkeypatch.setattr(
        storage_mod,
        'get_storage_client',
        lambda: SimpleNamespace(
            get_object=lambda Bucket, Key: {'Body': BytesIO(r2_store[Key][1])}
        ),
    )

    app = FastAPI()
    app.include_router(org_router, prefix='/api/v1')
    app.include_router(files_router, prefix='/api/v1')
    app.include_router(capabilities_router, prefix='/api/v1')
    app.include_router(directory_router, prefix='/api/v1')

    def database():
        with sessions() as db:
            yield db

    def user():
        with sessions() as db:
            return db.get(User, actor[0])

    app.dependency_overrides[get_db] = database
    app.dependency_overrides[current_user] = user

    with TestClient(app) as client:
        yield SimpleNamespace(client=client, db=sessions, actor=actor, r2_store=r2_store, fail_upload=fail_upload)
    engine.dispose()


def test_upload_preview_replace_remove_and_public_display_with_r2(env):
    e = env
    e.actor[0] = 'admin'

    # 4. Supplier with no logo initially
    d0 = e.client.get('/api/v1/organizations/admin/suppliers/sup1-org')
    assert d0.status_code == 200, d0.text
    assert d0.json()['company']['logo_url'] is None

    # 1. Upload new supplier logo to R2 public bucket
    png_bytes = _make_png()
    up1 = e.client.post(
        '/api/v1/organizations/sup1-org/logo',
        files={'file': ('company-logo.png', png_bytes, 'image/png')},
    )
    assert up1.status_code == 200, up1.text
    logo1_url = up1.json()['logo_url']
    logo1_id = up1.json()['logo_file_id']
    assert logo1_url == f'/api/v1/files/public/{logo1_id}'

    # Verify structured R2 key & public bucket, and no credentials exposed
    assert len(e.r2_store) == 1
    key1, (bucket1, stored_bytes1, ct1) = next(iter(e.r2_store.items()))
    assert key1.startswith('suppliers/sup1-org/branding/logo/')
    assert key1.endswith('.webp')
    assert bucket1 == 'public'
    assert ct1 == 'image/webp'
    assert 'r2_access_key_id' not in up1.text and 'r2_secret_access_key' not in up1.text

    # 3. Save supplier other fields and confirm logo stays intact
    patch_res = e.client.patch('/api/v1/organizations/admin/suppliers/sup1-org', json={'city': 'Dammam'})
    assert patch_res.status_code == 200, patch_res.text
    d1 = e.client.get('/api/v1/organizations/admin/suppliers/sup1-org').json()
    assert d1['company']['logo_url'] == logo1_url
    assert d1['company']['city'] == 'Dammam'

    # 13. Public asset URL redirects to canonical R2 public asset domain
    pub_file = e.client.get(f'/api/v1/files/public/{logo1_id}', follow_redirects=False)
    assert pub_file.status_code == 307
    assert pub_file.headers['location'] == f'https://assets.procumaterial.com/{key1}'

    # 14. Public supplier profile includes logo_url
    pub_prof = e.client.get('/api/v1/directory/suppliers/sup1-org')
    assert pub_prof.status_code == 200, pub_prof.text
    assert pub_prof.json()['logo_url'] == logo1_url

    # 15. Branded PDF helper resolves the R2 logo image
    with e.db() as db:
        org = db.get(Organization, 'sup1-org')
        pdf_img = organization_logo(db, org, max_width=120, max_height=50)
        assert pdf_img is not None

    # 5. Replace existing logo: new object uploaded, old object deleted
    up2 = e.client.post(
        '/api/v1/organizations/sup1-org/logo',
        files={'file': ('new-logo.png', _make_png((16, 185, 129)), 'image/png')},
    )
    assert up2.status_code == 200, up2.text
    logo2_id = up2.json()['logo_file_id']
    assert logo2_id != logo1_id
    assert key1 not in e.r2_store
    assert len(e.r2_store) == 1

    # 6. Remove existing logo
    rm = e.client.delete('/api/v1/organizations/sup1-org/logo')
    assert rm.status_code == 200, rm.text
    assert rm.json()['logo_url'] is None
    assert rm.json()['logo_file_id'] is None
    assert len(e.r2_store) == 0


def test_validation_security_and_failure_rollbacks(env, monkeypatch):
    e = env
    e.actor[0] = 'admin'

    # Upload initial valid logo first
    up = e.client.post(
        '/api/v1/organizations/sup1-org/logo',
        files={'file': ('logo.png', _make_png(), 'image/png')},
    )
    assert up.status_code == 200
    orig_id = up.json()['logo_file_id']
    orig_key = next(iter(e.r2_store.keys()))

    # 7. Oversized file (> 5 MB)
    oversized = b'\x89PNG\r\n\x1a\n' + b'0' * (5_000_005)
    r_big = e.client.post(
        '/api/v1/organizations/sup1-org/logo',
        files={'file': ('big.png', oversized, 'image/png')},
    )
    assert r_big.status_code == 413

    # 8. Fake image extension (HTML disguised as PNG) & SVG rejection
    r_fake = e.client.post(
        '/api/v1/organizations/sup1-org/logo',
        files={'file': ('evil.png', b'<html><script>alert(1)</script></html>', 'image/png')},
    )
    assert r_fake.status_code == 422

    r_svg = e.client.post(
        '/api/v1/organizations/sup1-org/logo',
        files={'file': ('logo.svg', b'<svg><script>alert(1)</script></svg>', 'image/svg+xml')},
    )
    assert r_svg.status_code == 415
    assert 'PNG, JPEG, or WebP' in r_svg.json()['detail']

    # 9. Corrupted image
    r_corrupt = e.client.post(
        '/api/v1/organizations/sup1-org/logo',
        files={'file': ('bad.png', b'\x89PNG\r\n\x1a\nnot-a-real-png', 'image/png')},
    )
    assert r_corrupt.status_code == 422

    # 10 & 12. Simulate R2 upload failure -> 503 and previous logo remains intact
    e.fail_upload[0] = True
    r_r2_fail = e.client.post(
        '/api/v1/organizations/sup1-org/logo',
        files={'file': ('logo2.png', _make_png((200, 10, 10)), 'image/png')},
    )
    assert r_r2_fail.status_code == 503
    e.fail_upload[0] = False
    with e.db() as db:
        assert db.get(Organization, 'sup1-org').logo_file_id == orig_id
    assert orig_key in e.r2_store

    # 11 & 12. Simulate DB commit failure -> new R2 object cleaned up, old logo intact
    from sqlalchemy.orm import Session as SASession
    real_commit = SASession.commit

    def boom_commit(self):
        raise RuntimeError('Simulated DB failure')

    monkeypatch.setattr(SASession, 'commit', boom_commit)
    with pytest.raises(RuntimeError, match='Simulated DB failure'):
        e.client.post(
            '/api/v1/organizations/sup1-org/logo',
            files={'file': ('logo3.png', _make_png((10, 10, 200)), 'image/png')},
        )
    monkeypatch.setattr(SASession, 'commit', real_commit)
    with e.db() as db:
        assert db.get(Organization, 'sup1-org').logo_file_id == orig_id
    assert list(e.r2_store.keys()) == [orig_key]

    # 17. Cross-tenant authorization: sup2 cannot modify sup1's logo
    e.actor[0] = 'sup2'
    r_cross_up = e.client.post(
        '/api/v1/organizations/sup1-org/logo',
        files={'file': ('hack.png', _make_png(), 'image/png')},
    )
    assert r_cross_up.status_code in {403, 404}
    r_cross_del = e.client.delete('/api/v1/organizations/sup1-org/logo')
    assert r_cross_del.status_code in {403, 404}
