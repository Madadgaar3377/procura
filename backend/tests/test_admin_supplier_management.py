from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.models import AuditEvent, Capability, Category, Contact, Material, Organization, StoredFile, User, Verification
from app.modules.organizations.router import router
from app.security import admin_user, current_user
from app.modules.capabilities.public_details import published_details


def setup_client():
    engine=create_engine('sqlite:///:memory:',connect_args={'check_same_thread':False},poolclass=StaticPool)
    Base.metadata.create_all(engine)
    sessions=sessionmaker(bind=engine,expire_on_commit=False)
    with sessions() as db:
        admin=User(username='admin_user',phone='+966501234567',phone_e164='+966501234567',password_hash='hash',is_admin=True)
        not_admin=User(username='normal_user',phone='+966511234567',phone_e164='+966511234567',password_hash='hash')
        org=Organization(name='Incomplete Supplier',name_normalized='incomplete supplier',is_supplier=True,is_buyer=False,source='imported',profile_status='incomplete',verified_status='unverified',city=None,cr_number=None)
        db.add_all([admin,not_admin,org]);db.flush()
        contact=Contact(org_id=org.id,name='Contact One',email='valid@example.com',phone_normalized=None,permission_to_notify=False,role='Sales')
        main=Category(code='ELEC',name_en='Electrical',normalized_name='electrical',active=True)
        db.add_all([contact,main]);db.flush()
        material=Material(code='LAMP-1',category_id=main.id,main_category_id=main.id,name_en='Light fixture',unit='PCS',active=True)
        db.add(material);db.flush()
        db.add(Capability(org_id=org.id,category_id=main.id,city='Riyadh',material_ids=[material.id],trade_keywords='lighting',confirmed=False,eligibility_status='enabled'))
        db.commit(); ids={'admin':admin.id,'normal':not_admin.id,'org':org.id,'contact':contact.id}
    app=FastAPI();app.include_router(router)
    def get_session():
        with sessions() as db: yield db
    app.dependency_overrides[get_db]=get_session
    client=TestClient(app)
    return client,sessions,engine,ids,app


def set_actor(app,sessions,user_id):
    with sessions() as db:
        actor=db.get(User,user_id)
        app.dependency_overrides[current_user]=lambda:actor


def test_admin_draft_accepts_empty_contacts_and_assignments_and_rejects_duplicate_company():
    client,sessions,engine,ids,app=setup_client()
    try:
        set_actor(app,sessions,ids['admin'])
        payload={'name':'Goldenwel KSA','country':'Saudi Arabia','city':'Riyadh',
                 'business_email':'office@goldenwel.example','contacts':[],'draft':True}
        created=client.post('/organizations/admin/suppliers',json=payload)
        assert created.status_code==201, created.text
        supplier_id=created.json()['id']
        assert client.get(f'/organizations/admin/suppliers/{supplier_id}').json()['contacts']==[]
        contact=client.post(f'/organizations/admin/suppliers/{supplier_id}/contacts',
                            json={'name':'Goldenwel Contact','email':'contact@goldenwel.example'})
        assert contact.status_code==201, contact.text
        assert client.post(f'/organizations/admin/suppliers/{supplier_id}/contacts',
                           json={'name':'Goldenwel Contact','email':'contact@goldenwel.example'}).status_code==409
        assert client.post(f'/organizations/admin/suppliers/{supplier_id}/contacts',
                           json={'name':'Another Person','email':'contact@goldenwel.example'}).status_code==201
        assignment=client.put(f'/organizations/admin/suppliers/{supplier_id}/contacts/{contact.json()["id"]}/assignments',
                              json={'assignments':[]})
        assert assignment.status_code==200, assignment.text
        assert client.post('/organizations/admin/suppliers',json=payload).status_code==409
        same_cr=client.post('/organizations/admin/suppliers',json={**payload,'name':'Goldenwel KSA Trading','cr_number':'1010123456'})
        assert same_cr.status_code==201, same_cr.text
        duplicate_cr=client.post('/organizations/admin/suppliers',json={**payload,'name':'Goldenwel KSA Branch','cr_number':'1010123456'})
        assert duplicate_cr.status_code==409, duplicate_cr.text
        with sessions() as db:
            assert len(db.scalars(select(Organization).where(Organization.name_normalized=='goldenwel ksa')).all())==1
            assert db.scalar(select(Organization).where(Organization.name_normalized=='goldenwel ksa branch')) is None
    finally:
        client.close();engine.dispose()


def test_admin_public_business_contacts_require_admin_and_explicit_selection():
    client,sessions,engine,ids,app=setup_client()
    try:
        path=f"/organizations/admin/suppliers/{ids['org']}/public-profile"
        with sessions() as db:
            org=db.get(Organization,ids['org'])
            org.business_email='office@example.test'
            org.business_phone='+966500001234'
            db.commit()
            assert 'business_email' not in published_details(db,ids['org'])
        set_actor(app,sessions,ids['normal'])
        assert client.get(path).status_code==403
        assert client.patch(path,json={'fields':['business_email']}).status_code==403
        set_actor(app,sessions,ids['admin'])
        assert client.get(path).json()=={'fields':[]}
        assert client.patch(path,json={'fields':['contact_name']}).status_code==422
        assert client.patch(path,json={'fields':['business_email']}).json()=={'fields':['business_email']}
        with sessions() as db:
            public=published_details(db,ids['org'])
            assert public['business_email']=='office@example.test'
            assert 'business_phone' not in public and 'contact_name' not in public
        assert client.patch(path,json={'fields':[]}).json()=={'fields':[]}
        with sessions() as db:
            assert 'business_email' not in published_details(db,ids['org'])
    finally:
        client.close();engine.dispose()


def test_supplier_delete_without_reason_is_admin_only_and_preserves_related_records():
    client,sessions,engine,ids,app=setup_client()
    try:
        path=f"/organizations/admin/suppliers/{ids['org']}/archive"
        set_actor(app,sessions,ids['normal'])
        assert client.post(path,json={'confirm':True}).status_code==403
        set_actor(app,sessions,ids['admin'])
        assert client.post(path,json={'confirm':False}).status_code==422
        assert client.post(path,json={'confirm':True}).status_code==200
        assert client.post(path,json={'confirm':True}).status_code==200
        with sessions() as db:
            assert db.get(Organization,ids['org']).is_active is False
            assert db.get(Contact,ids['contact']) is not None
            assert db.scalar(select(Capability).where(Capability.org_id==ids['org'])) is not None
            assert db.scalar(select(AuditEvent).where(AuditEvent.action=='supplier.archived',AuditEvent.org_id==ids['org']))
    finally:
        client.close();engine.dispose()


def test_supplier_permanent_delete_removes_exclusive_data_and_keeps_audit_tombstone():
    client,sessions,engine,ids,app=setup_client()
    try:
        set_actor(app,sessions,ids['admin'])
        preview=client.get(f"/organizations/admin/companies/{ids['org']}/deletion-preview")
        assert preview.status_code==200, preview.text
        response=client.post(f"/organizations/admin/companies/{ids['org']}/permanent-delete",
                             json={'confirm':True,'reason':'Supplier account removal','exact_name':'Incomplete Supplier'},
                             headers={'X-Request-ID':'permanent-delete-test'})
        assert response.status_code==200, response.text
        assert response.json()['status']=='permanently_deleted'
        assert response.json()['request_id']
        with sessions() as db:
            org=db.get(Organization,ids['org'])
            assert org is not None and org.is_active is False and org.is_supplier is False
            assert db.scalar(select(Contact).where(Contact.org_id==ids['org'])) is None
            assert db.scalar(select(Capability).where(Capability.org_id==ids['org'])) is None
            assert db.scalar(select(AuditEvent).where(AuditEvent.action=='organization.permanently_deleted',AuditEvent.org_id==ids['org'])) is not None
    finally:
        client.close();engine.dispose()


def test_supplier_permanent_delete_rolls_back_when_deletion_stage_fails(monkeypatch):
    client,sessions,engine,ids,app=setup_client()
    try:
        set_actor(app,sessions,ids['admin'])
        import app.modules.organizations.router as organizations_router
        monkeypatch.setattr(organizations_router, 'normalize_company_name', lambda _: (_ for _ in ()).throw(RuntimeError('test failure')))
        response=client.post(f"/organizations/admin/companies/{ids['org']}/permanent-delete",
                             json={'confirm':True,'reason':'Supplier account removal','exact_name':'Incomplete Supplier'})
        assert response.status_code==500, response.text
        assert response.json()['detail'].startswith('Permanent deletion failed. Request ID: ')
        with sessions() as db:
            assert db.get(Organization,ids['org']).is_active is True
            assert db.scalar(select(Contact).where(Contact.org_id==ids['org'])) is not None
            assert db.scalar(select(Capability).where(Capability.org_id==ids['org'])) is not None
            assert db.scalar(select(AuditEvent).where(AuditEvent.action=='organization.permanently_deleted',AuditEvent.org_id==ids['org'])) is None
    finally:
        client.close();engine.dispose()


def test_repeated_supplier_permanent_delete_does_not_resubmit():
    client,sessions,engine,ids,app=setup_client()
    try:
        set_actor(app,sessions,ids['admin'])
        path=f"/organizations/admin/companies/{ids['org']}/permanent-delete"
        payload={'confirm':True,'reason':'Supplier account removal','exact_name':'Incomplete Supplier'}
        assert client.post(path,json=payload).status_code==200
        second=client.post(path,json=payload)
        assert second.status_code==422
        with sessions() as db:
            assert db.scalar(select(AuditEvent.id).where(AuditEvent.action=='organization.permanently_deleted',AuditEvent.org_id==ids['org']))
            assert db.scalar(select(Contact).where(Contact.org_id==ids['org'])) is None
    finally:
        client.close();engine.dispose()


def test_supplier_permanent_delete_reports_partial_r2_cleanup_without_rollback(monkeypatch):
    client,sessions,engine,ids,app=setup_client()
    try:
        set_actor(app,sessions,ids['admin'])
        with sessions() as db:
            db.add(StoredFile(bucket_type='private',object_key='private/test-delete',original_filename='proof.pdf',
                              safe_filename='proof.pdf',content_type='application/pdf',file_extension='.pdf',
                              size_bytes=10,purpose='verification_document',status='available',
                              organization_id=ids['org'],entity_type='organization',entity_id=ids['org']))
            db.commit()
        import app.modules.organizations.router as organizations_router
        monkeypatch.setattr(organizations_router, 'delete_object', lambda *_: (_ for _ in ()).throw(OSError('R2 unavailable')))
        response=client.post(f"/organizations/admin/companies/{ids['org']}/permanent-delete",
                             json={'confirm':True,'reason':'Supplier account removal','exact_name':'Incomplete Supplier'})
        assert response.status_code==200, response.text
        cleanup=response.json()['storage_cleanup']
        assert cleanup['attempted']==1 and cleanup['deleted']==0 and len(cleanup['failed'])==1
        with sessions() as db:
            file=db.scalar(select(StoredFile).where(StoredFile.organization_id==ids['org']))
            assert file.status=='deleted' and file.deleted_at is not None
    finally:
        client.close();engine.dispose()


def test_supplier_details_contacts_capabilities_and_explicit_verification_persist():
    client,sessions,engine,ids,app=setup_client()
    try:
        set_actor(app,sessions,ids['admin'])
        detail=client.get(f"/organizations/admin/suppliers/{ids['org']}")
        assert detail.status_code==200
        data=detail.json()
        assert data['company']['cr_number'] is None
        assert data['status']['profile_status']=='incomplete'
        assert len(data['contacts'])==1 and len(data['capabilities'])==1
        assert data['capabilities'][0]['materials'][0]['name']=='Light fixture'
        saved=client.post(f"/organizations/admin/suppliers/{ids['org']}/verify",json={})
        assert saved.status_code==200
        assert saved.json()['status']=='approved'
        refreshed=client.get(f"/organizations/admin/suppliers/{ids['org']}").json()
        assert refreshed['status']['verification_status']=='verified'
        assert refreshed['status']['profile_status']=='incomplete'
        assert refreshed['status']['verified_by']==ids['admin']
        assert refreshed['status']['verified_at']
        with sessions() as db:
            assert db.scalar(select(Verification).where(Verification.org_id==ids['org'])).reviewer_id==ids['admin']
            assert db.scalar(select(AuditEvent).where(AuditEvent.action=='supplier.verified',AuditEvent.org_id==ids['org']))
    finally:
        client.close();engine.dispose()


def test_admin_can_edit_profile_and_add_invalid_contact_for_review():
    client,sessions,engine,ids,app=setup_client()
    try:
        set_actor(app,sessions,ids['admin'])
        response=client.patch(f"/organizations/admin/suppliers/{ids['org']}",json={'city':'Riyadh','address':'Industrial Area','cr_number':'12345'})
        assert response.status_code==200
        contact=client.post(f"/organizations/admin/suppliers/{ids['org']}/contacts",json={'name':'New contact','role':'Procurement','email':'bad email','phone':'not a phone'})
        assert contact.status_code==201
        assert contact.json()['raw_email']=='bad email'
        assert contact.json()['raw_phone']=='not a phone'
        assert contact.json()['needs_review'] is True
        with sessions() as db:
            saved=db.get(Contact,contact.json()['id'])
            assert saved.email is None and saved.phone_normalized is None
            assert db.get(Organization,ids['org']).city=='Riyadh'
    finally:
        client.close();engine.dispose()


def test_rejection_requires_reason_and_keeps_supplier_records():
    client,sessions,engine,ids,app=setup_client()
    try:
        set_actor(app,sessions,ids['admin'])
        path=f"/organizations/admin/suppliers/{ids['org']}/reject"
        assert client.post(path,json={}).status_code==422
        response=client.post(path,json={'reason':'CR details could not be validated'})
        assert response.status_code==200
        with sessions() as db:
            org=db.get(Organization,ids['org'])
            assert org.verified_status=='rejected'
            assert db.scalar(select(Contact.id).where(Contact.org_id==org.id))
            assert db.scalar(select(Capability.id).where(Capability.org_id==org.id))
            assert db.scalar(select(AuditEvent).where(AuditEvent.action=='supplier.rejected',AuditEvent.org_id==org.id))
    finally:
        client.close();engine.dispose()


def test_supplier_admin_routes_reject_non_admin_users():
    client,sessions,engine,ids,app=setup_client()
    try:
        set_actor(app,sessions,ids['normal'])
        assert client.get(f"/organizations/admin/suppliers/{ids['org']}").status_code==403
        assert client.post(f"/organizations/admin/suppliers/{ids['org']}/verify",json={}).status_code==403
        assert client.post(f"/organizations/admin/suppliers/{ids['org']}/capabilities",json={
            'category_id':'not-authorized','city':'','trade_keywords':'','material_ids':[]}).status_code==403
    finally:
        client.close();engine.dispose()


def test_admin_supplier_list_search_matches_contacts_without_duplicate_rows():
    client,sessions,engine,ids,app=setup_client()
    try:
        set_actor(app,sessions,ids['admin'])
        with sessions() as db:
            db.add(Contact(org_id=ids['org'],name='Second Contact',email='second@example.com',permission_to_notify=False))
            db.commit()
        response=client.get('/organizations/admin/suppliers',params={'q':'second@example.com','status_filter':'all'})
        assert response.status_code==200
        assert [row['id'] for row in response.json()]==[ids['org']]
        incomplete=client.get('/organizations/admin/suppliers',params={'status_filter':'incomplete'})
        assert incomplete.status_code==200 and len(incomplete.json())==1
    finally:
        client.close();engine.dispose()


def test_admin_created_supplier_is_verified_with_authenticated_admin_and_audited():
    client,sessions,engine,ids,app=setup_client()
    try:
        set_actor(app,sessions,ids['admin'])
        response=client.post('/organizations/admin/suppliers',json={'name':'Admin Created Supplier','city':'Jeddah'})
        assert response.status_code==201
        assert response.json()['verified_status']=='verified'
        with sessions() as db:
            org=db.scalar(select(Organization).where(Organization.name=='Admin Created Supplier'))
            verification=db.scalar(select(Verification).where(Verification.org_id==org.id,Verification.status=='approved'))
            assert org.source=='admin_created' and org.profile_status=='incomplete'
            assert verification.reviewer_id==ids['admin'] and verification.reviewed_at
            assert db.scalar(select(AuditEvent).where(AuditEvent.action=='supplier.automatically_verified',AuditEvent.org_id==org.id))
    finally:
        client.close();engine.dispose()


def test_admin_can_add_edit_and_remove_supplier_capability():
    client,sessions,engine,ids,app=setup_client()
    try:
        set_actor(app,sessions,ids['admin'])
        with sessions() as db:
            category=db.scalar(select(Category).where(Category.code=='ELEC'))
            material=db.scalar(select(Material).where(Material.code=='LAMP-1'))
            category_id=category.id;material_id=material.id
        path=f"/organizations/admin/suppliers/{ids['org']}/capabilities"
        created=client.post(path,json={'category_id':category_id,'city':'','trade_keywords':'Panels / MV','material_ids':[material_id]})
        assert created.status_code==201
        data=created.json();assert data['confirmed'] is True and data['trade_keywords']=='Panels / MV'
        edited=client.patch(f"{path}/{data['id']}",json={'category_id':category_id,'city':'','trade_keywords':'Panels','material_ids':[material_id]})
        assert edited.status_code==200 and edited.json()['trade_keywords']=='Panels'
        removed=client.delete(f"{path}/{data['id']}")
        assert removed.status_code==204
        with sessions() as db:
            assert db.scalar(select(Capability.id).where(Capability.id==data['id'])) is None
            assert db.scalar(select(AuditEvent).where(AuditEvent.action=='supplier.capability_admin_removed',AuditEvent.org_id==ids['org']))
    finally:
        client.close();engine.dispose()
