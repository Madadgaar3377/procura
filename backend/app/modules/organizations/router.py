from datetime import UTC, datetime
from app.search import ListSearch
from app.response_contracts import ClaimDetailsOut, ClaimOut, ClaimableSupplierMatch, MemberOut, OrganizationOut, ReviewQueue, VerificationOut
import os, uuid
from types import SimpleNamespace
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, File, Query
from sqlalchemy.orm import Session
from sqlalchemy import select, or_, func, literal, delete, update as sa_update
from sqlalchemy.exc import IntegrityError
from app.database import get_db
from app.models import (Organization, User, Member, AccountPreference, RefreshSession, PhoneOTP, EmailOTP,
    RFQMatch, RFQItemMatch, Invitation, Quotation, QuoteLine, QuotationRevision, ImportBatch,
    FavoriteSupplier, SupplierPortalSession, DocumentExtraction, DocumentVerification,
    Organization, Verification, CompanyClaim, Outbox, Notification,
    Contact, ContactChannel, ContactImportSource, ContactCapability, ContactSupplierTrade, StoredFile,
    Capability, Category, Material, ImportedSupplierTrade, AuditEvent, SupplierProduct,
    SupplierBrandPartner, SupplierBrandCategory, SupplierAccessToken, OrganizationLocation,
    SupplierProfileDetails, PublicProfileConsent, PriceBookItem, Subscription, Promotion,
    utcnow)
from app.modules.auth.router import norm_phone, norm_email
from app.identity import normalize_phone as normalize_business_phone
from app.security import current_user,admin_user,org_member,audit
from app.schemas import OrgCreate,OrgUpdate,VerifyCreate,ClaimCreate,Decision,AdminSupplierCreate
from app.serializers import record
from app.config import get_settings
from app.storage import delete_object
from app.profile_schema import missing_profile_columns
from fastapi.responses import FileResponse,RedirectResponse
from pathlib import Path
from pydantic import BaseModel, Field, field_validator
import re
import logging

from app.modules.organizations.public_profile import router as public_profile_router
from app.modules.organizations.supplier_admin import router as supplier_admin_router, detail_extensions, split_discipline
from app.modules.organizations.contact_import import parse_emails, parse_phones, norm_name, _add_channel, import_contact_row
from app.modules.organizations.claims import (
    decide_claim,
    detect_claim_match_signals,
    search_claimable_suppliers,
    serialize_claim_details,
)
from app.modules.organizations.identity import normalize_company_name, normalize_identifier, normalize_domain, match_organization, is_candidate

router=APIRouter(prefix='/organizations',tags=['Organizations & Verification'])
logger = logging.getLogger(__name__)

class SupplierProfileAdminUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=220)
    country: str | None = Field(default=None, max_length=100)
    city: str | None = Field(default=None, max_length=100)
    address: str | None = Field(default=None, max_length=300)
    cr_number: str | None = Field(default=None, max_length=80)
    vat_number: str | None = Field(default=None, max_length=80)
    website: str | None = Field(default=None, max_length=300)
    description: str | None = None
    contact_name: str | None = Field(default=None, max_length=150)
    designation: str | None = Field(default=None, max_length=100)
    business_email: str | None = Field(default=None, max_length=200)
    business_phone: str | None = Field(default=None, max_length=30)

    @field_validator('business_email')
    @classmethod
    def _valid_business_email(cls, value):
        if value and value.strip() and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', value.strip()):
            raise ValueError('Enter a valid business email')
        return value

    @field_validator('website')
    @classmethod
    def _valid_website(cls, value):
        if value and value.strip() and (' ' in value.strip() or '.' not in value):
            raise ValueError('Enter a valid website address')
        return value

class SupplierContactAdminInput(BaseModel):
    name: str | None = Field(default=None, max_length=150)
    role: str | None = Field(default=None, max_length=100)
    email: str | None = Field(default=None, max_length=500)
    phone: str | None = Field(default=None, max_length=300)
    fax: str | None = Field(default=None, max_length=80)
    is_primary: bool | None = None

class OrganizationDeletionRequest(BaseModel):
    confirm: bool = False
    reason: str = Field(min_length=4, max_length=500)
    exact_name: str | None = Field(default=None, max_length=220)

def _organization_deletion_counts(db, org_id: str) -> dict:
    def count(model, *conditions): return int(db.scalar(select(func.count()).select_from(model).where(*conditions)) or 0)
    return {
        'users': count(Member, Member.organization_id == org_id),
        'contacts': count(Contact, Contact.org_id == org_id),
        'products': count(SupplierProduct, SupplierProduct.org_id == org_id),
        'capabilities': count(Capability, Capability.org_id == org_id),
        'branches': count(OrganizationLocation, OrganizationLocation.org_id == org_id),
        'files': count(StoredFile, StoredFile.organization_id == org_id, StoredFile.deleted_at.is_(None)),
        'rfqs': count(Invitation, Invitation.supplier_org_id == org_id) if 'Invitation' in globals() else 0,
        'quotations': count(Quotation, Quotation.supplier_org_id == org_id) if 'Quotation' in globals() else 0,
        'rfq_matches': count(RFQMatch, RFQMatch.supplier_org_id == org_id),
        'rfq_item_matches': count(RFQItemMatch, RFQItemMatch.supplier_org_id == org_id),
        'favorites': count(FavoriteSupplier, FavoriteSupplier.supplier_org_id == org_id),
        'portal_sessions': count(SupplierPortalSession, SupplierPortalSession.supplier_org_id == org_id),
        'supplier_only_users': count(User, User.id.in_(select(Member.user_id).where(Member.organization_id == org_id))),
    }

def _supplier_only_user_ids(db, org_id: str) -> list[str]:
    """Users whose only organization membership is the supplier being deleted."""
    member_user_ids = list(db.scalars(select(Member.user_id).where(Member.organization_id == org_id)).all())
    if not member_user_ids:
        return []
    shared = set(db.scalars(select(Member.user_id).where(
        Member.user_id.in_(member_user_ids), Member.organization_id != org_id,
    )).all())
    return [user_id for user_id in member_user_ids if user_id not in shared]

def _eligible_supplier_files(db, org_id: str, user_ids: list[str]) -> list[StoredFile]:
    """Files owned exclusively by the supplier; procurement files are retained."""
    owner_scope = [StoredFile.organization_id == org_id]
    if user_ids:
        owner_scope.append(StoredFile.owner_user_id.in_(user_ids))
    return db.scalars(select(StoredFile).where(
        or_(*owner_scope),
        StoredFile.status == 'available',
        StoredFile.deleted_at.is_(None),
        StoredFile.entity_type.not_in({'rfq', 'rfq_revision', 'quotation', 'purchase_order'}),
    )).all()

@router.get('/admin/companies/{org_id}/deletion-preview')
def organization_deletion_preview(org_id: str, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    org = db.get(Organization, org_id)
    if not org: raise HTTPException(404, 'Organization not found')
    counts = _organization_deletion_counts(db, org_id)
    member_user_ids = list(db.scalars(select(Member.user_id).where(Member.organization_id == org_id)).all())
    owned_files = _eligible_supplier_files(db, org_id, member_user_ids)
    retained = ['audit events']
    if counts['rfqs'] or counts['quotations']:
        retained += ['RFQ invitations', 'quotations and procurement history']
    return {'organization': {'id':org.id, 'name':org.name, 'is_supplier':org.is_supplier, 'is_buyer':org.is_buyer},
        'counts':counts, 'permanently_deleted': ['memberships', 'contacts', 'capabilities', 'products', 'branches', 'eligible file metadata'],
        'retained':retained, 'requires_exact_name': True}

@router.post('/admin/companies/{org_id}/deactivate')
def deactivate_organization(org_id: str, payload: OrganizationDeletionRequest, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    org = db.scalar(select(Organization).where(Organization.id == org_id).with_for_update())
    if not org: raise HTTPException(404, 'Organization not found')
    if not payload.confirm: raise HTTPException(422, 'Explicit confirmation is required')
    org.is_active = False
    audit(db, admin, 'organization.deactivated', org.id, org.id, reason=payload.reason)
    db.commit(); return {'deactivated': True, 'organization_id': org.id}

@router.post('/admin/companies/{org_id}/permanent-delete')
def permanently_delete_organization(org_id: str, payload: OrganizationDeletionRequest,
                                    request: Request, admin: User = Depends(admin_user),
                                    db: Session = Depends(get_db)):
    request_id = getattr(request.state, 'correlation_id', str(uuid.uuid4()))
    stage = 'load'
    try:
        org = db.scalar(select(Organization).where(Organization.id == org_id).with_for_update())
        if not org: raise HTTPException(404, 'Organization not found')
        if not payload.confirm: raise HTTPException(422, 'Second confirmation is required')
        if payload.exact_name != org.name:
            raise HTTPException(422, 'Type the exact organization name to permanently delete it')

        counts = _organization_deletion_counts(db, org_id)
        supplier_only_user_ids = _supplier_only_user_ids(db, org_id)
        owned_files = _eligible_supplier_files(db, org_id, supplier_only_user_ids)
        stage = 'delete_exclusive_tenant_data'

        # These rows belong only to the supplier.  ContactSupplierTrade has no
        # org_id: remove it through its contact/trade foreign keys before either
        # parent table is deleted.
        contact_ids = select(Contact.id).where(Contact.org_id == org_id)
        trade_ids = select(ImportedSupplierTrade.id).where(ImportedSupplierTrade.org_id == org_id)
        db.execute(delete(ContactSupplierTrade).where(or_(
            ContactSupplierTrade.contact_id.in_(contact_ids),
            ContactSupplierTrade.trade_id.in_(trade_ids),
        )))
        db.execute(delete(ContactCapability).where(ContactCapability.contact_id.in_(contact_ids)))
        db.execute(delete(SupplierBrandCategory).where(SupplierBrandCategory.partner_id.in_(
            select(SupplierBrandPartner.id).where(SupplierBrandPartner.org_id == org_id))))
        db.execute(delete(FavoriteSupplier).where(or_(
            FavoriteSupplier.supplier_org_id == org_id,
            FavoriteSupplier.buyer_org_id == org_id,
        )))
        db.execute(delete(RFQMatch).where(RFQMatch.supplier_org_id == org_id))
        db.execute(delete(RFQItemMatch).where(RFQItemMatch.supplier_org_id == org_id))

        # Retain submitted procurement history, but remove draft/pending
        # supplier participation. This keeps buyer RFQs and other suppliers'
        # participation untouched while preventing new supplier access.
        supplier_invitations = list(db.scalars(select(Invitation).where(
            Invitation.supplier_org_id == org_id,
        )).all())
        invitation_ids = [inv.id for inv in supplier_invitations]
        retained_invitation_ids = set(db.scalars(select(Quotation.invitation_id).where(
            Quotation.supplier_org_id == org_id,
            Quotation.status != 'draft',
        )).all()) if invitation_ids else set()
        removable_invitation_ids = [inv.id for inv in supplier_invitations if inv.id not in retained_invitation_ids]
        removable_quote_ids = list(db.scalars(select(Quotation.id).where(
            Quotation.supplier_org_id == org_id,
            Quotation.status == 'draft',
        )).all())
        if removable_quote_ids:
            db.execute(delete(QuoteLine).where(QuoteLine.quotation_id.in_(removable_quote_ids)))
            db.execute(delete(QuotationRevision).where(QuotationRevision.quotation_id.in_(removable_quote_ids)))
            db.execute(delete(Quotation).where(Quotation.id.in_(removable_quote_ids)))
        if removable_invitation_ids:
            db.execute(delete(SupplierPortalSession).where(SupplierPortalSession.invitation_id.in_(removable_invitation_ids)))
            db.execute(delete(SupplierAccessToken).where(SupplierAccessToken.invitation_id.in_(removable_invitation_ids)))
            db.execute(delete(Invitation).where(Invitation.id.in_(removable_invitation_ids)))
        if retained_invitation_ids:
            db.execute(sa_update(Invitation).where(Invitation.id.in_(retained_invitation_ids)).values(
                status='cancelled', cancellation_reason='supplier_permanently_deleted'))
        supplier_outbox_ids = list(db.scalars(select(Outbox.id).where(
            or_(
                Outbox.payload['supplier_org_id'].as_string() == org_id,
                Outbox.payload['org_id'].as_string() == org_id,
                Outbox.payload['context']['org_id'].as_string() == org_id,
                Outbox.payload['invitation_id'].as_string().in_(invitation_ids),
            ),
        )).all()) if invitation_ids else []
        if supplier_outbox_ids:
            db.execute(delete(Notification).where(Notification.delivery_outbox_id.in_(supplier_outbox_ids)))
        if invitation_ids:
            db.execute(sa_update(Outbox).where(
                Outbox.status.in_({'pending', 'retry'}),
                or_(
                    Outbox.payload['supplier_org_id'].as_string() == org_id,
                    Outbox.payload['org_id'].as_string() == org_id,
                    Outbox.payload['context']['org_id'].as_string() == org_id,
                    Outbox.payload['invitation_id'].as_string().in_(invitation_ids),
                ),
            ).values(status='cancelled', last_error='supplier_permanently_deleted'))
        db.execute(delete(SupplierPortalSession).where(SupplierPortalSession.supplier_org_id == org_id))
        db.execute(delete(SupplierAccessToken).where(SupplierAccessToken.supplier_org_id == org_id))
        for model, column in (
            (SupplierBrandPartner, SupplierBrandPartner.org_id),
            (ContactChannel, ContactChannel.org_id),
            (ContactImportSource, ContactImportSource.org_id),
            (Contact, Contact.org_id),
            (Capability, Capability.org_id),
            (SupplierProduct, SupplierProduct.org_id),
            (ImportedSupplierTrade, ImportedSupplierTrade.org_id),
            (OrganizationLocation, OrganizationLocation.org_id),
            (SupplierProfileDetails, SupplierProfileDetails.org_id),
            (PublicProfileConsent, PublicProfileConsent.org_id),
            (PriceBookItem, PriceBookItem.org_id),
            (Subscription, Subscription.org_id),
            (Promotion, Promotion.org_id),
            (DocumentExtraction, DocumentExtraction.org_id),
            (Member, Member.organization_id),
        ):
            db.execute(delete(model).where(column == org_id))
        db.execute(delete(CompanyClaim).where(CompanyClaim.org_id == org_id))
        db.execute(delete(Verification).where(Verification.org_id == org_id))
        db.execute(sa_update(DocumentVerification).where(
            DocumentVerification.issuer_org_id == org_id,
        ).values(issuer_org_id=None))
        db.execute(sa_update(User).where(User.last_org_id == org_id).values(last_org_id=None))
        if supplier_only_user_ids:
            # Remove only credentials and notifications belonging exclusively to
            # this supplier. Shared users keep their accounts and other memberships.
            db.execute(delete(AccountPreference).where(AccountPreference.user_id.in_(supplier_only_user_ids)))
            db.execute(delete(RefreshSession).where(RefreshSession.user_id.in_(supplier_only_user_ids)))
            db.execute(delete(PhoneOTP).where(PhoneOTP.user_id.in_(supplier_only_user_ids)))
            db.execute(delete(EmailOTP).where(EmailOTP.user_id.in_(supplier_only_user_ids)))
            db.execute(delete(Notification).where(Notification.recipient_user_id.in_(supplier_only_user_ids)))
            db.execute(sa_update(StoredFile).where(
                StoredFile.owner_user_id.in_(supplier_only_user_ids),
                StoredFile.organization_id.is_(None),
                StoredFile.deleted_at.is_(None),
            ).values(deleted_at=utcnow(), status='deleted'))
            # Keep historical audit/verification rows valid while removing the
            # account itself. Non-null import ownership is transferred to admin.
            db.execute(sa_update(CompanyClaim).where(CompanyClaim.claimant_id.in_(supplier_only_user_ids)).values(claimant_id=None))
            db.execute(sa_update(CompanyClaim).where(CompanyClaim.reviewer_id.in_(supplier_only_user_ids)).values(reviewer_id=None))
            db.execute(sa_update(Verification).where(Verification.reviewer_id.in_(supplier_only_user_ids)).values(reviewer_id=None))
            db.execute(sa_update(AuditEvent).where(AuditEvent.actor_user_id.in_(supplier_only_user_ids)).values(actor_user_id=None))
            db.execute(sa_update(ImportBatch).where(
                ImportBatch.initiated_by.in_(supplier_only_user_ids),
            ).values(initiated_by=admin.id))
            db.execute(sa_update(StoredFile).where(
                or_(
                    StoredFile.owner_user_id.in_(supplier_only_user_ids),
                    StoredFile.uploaded_by_user_id.in_(supplier_only_user_ids),
                ),
            ).values(owner_user_id=None, uploaded_by_user_id=None))
            db.execute(delete(User).where(User.id.in_(supplier_only_user_ids), User.is_admin.is_(False)))
        db.execute(sa_update(StoredFile).where(
            StoredFile.id.in_([stored.id for stored in owned_files]),
        ).values(deleted_at=utcnow(), status='deleted'))

        # Preserve the historical organization FK without exposing personal or
        # directory data. This is a tombstone, not an archive.
        org.name = f'Deleted organization {org.id[:8]}'
        org.name_normalized = normalize_company_name(org.name)
        org.country = org.city = org.address = org.website = org.trading_name = None
        org.description = org.contact_name = org.designation = org.business_email = org.business_phone = None
        org.cr_number = org.vat_number = org.logo_file_id = None
        org.is_active = False; org.is_supplier = False; org.is_buyer = False
        audit(db, admin, 'organization.permanently_deleted', org.id, org.id, reason=payload.reason, counts=counts,
              retained=['RFQ and quotation history', 'audit events'],
              removed=['exclusive memberships', 'contacts', 'capabilities', 'products', 'branches', 'file metadata'])
        stage = 'commit_database'
        db.commit()
        try:
            from app import catalog_cache
            catalog_cache.invalidate()
        except Exception as exc:
            # The database is authoritative; cache invalidation can be retried
            # without replaying deletion.
            logger.warning('organization_permanent_delete_cache_invalidation_failed request_id=%s organization_id=%s exception=%s',
                           request_id, org_id, type(exc).__name__)
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        logger.exception('organization_permanent_delete_failed request_id=%s organization_id=%s stage=%s exception=%s',
                         request_id, org_id, stage, type(exc).__name__)
        raise HTTPException(409, f'Organization has a dependency that requires review; no changes were saved. Request ID: {request_id}') from exc
    except Exception as exc:
        db.rollback()
        logger.exception('organization_permanent_delete_failed request_id=%s organization_id=%s stage=%s exception=%s',
                         request_id, org_id, stage, type(exc).__name__)
        raise HTTPException(500, f'Permanent deletion failed. Request ID: {request_id}') from exc

    stage = 'cleanup_storage'
    storage = {'attempted': len(owned_files), 'deleted': 0, 'failed': []}
    for stored in owned_files:
        try:
            delete_object(stored.bucket_type, stored.object_key)
            storage['deleted'] += 1
        except Exception as exc:  # file metadata remains retryable after DB success
            logger.warning('organization_permanent_delete_storage_failed request_id=%s organization_id=%s file_id=%s exception=%s',
                           request_id, org_id, stored.id, type(exc).__name__)
            storage['failed'].append({'file_id': stored.id, 'error': type(exc).__name__})
    return {'deleted': True, 'organization_id': org_id, 'status': 'permanently_deleted', 'counts': counts,
            'retained': ['RFQ and quotation history', 'audit events'], 'storage_cleanup': storage,
            'request_id': request_id}

class ContactChannelAdminInput(BaseModel):
    kind: str = Field(pattern='^(email|phone|fax)$')
    value: str = Field(min_length=3, max_length=300)
    label: str = Field(default='other', pattern='^(mobile|office|other|fax)$')

class ContactActionConfirmation(BaseModel):
    confirm: bool

class ContactChannelUpdateInput(BaseModel):
    is_primary: bool | None = None
    needs_review: bool | None = None
    label: str | None = Field(default=None, pattern='^(mobile|office|other|fax)$')

class ContactMergeInput(BaseModel):
    canonical_contact_id: str
    duplicate_contact_ids: list[str] = Field(min_length=1,max_length=30)
    confirm: bool
    reason: str = Field(min_length=4,max_length=1000)

class ContactReviewInput(BaseModel):
    needs_review: bool

class SupplierReviewAction(BaseModel):
    reason: str | None = Field(default=None, min_length=4, max_length=2000)

class SupplierCapabilityAdminInput(BaseModel):
    category_id: str = Field(min_length=1, max_length=36)
    city: str = Field(default='', max_length=100)
    trade_keywords: str = Field(default='', max_length=5000)
    material_ids: list[str] = Field(default_factory=list, max_length=500)

class SupplierContactCapabilityInput(BaseModel):
    category_id: str = Field(min_length=1,max_length=36)
    material_ids: list[str] = Field(default_factory=list,max_length=500)
    is_primary: bool = False

class SupplierArchiveInput(BaseModel):
    confirm: bool
    reason: str = Field(default='',max_length=1000)

def _supplier_org(db, org_id):
    org=db.get(Organization,org_id)
    if not org or not org.is_supplier: raise HTTPException(404,'Supplier not found')
    return org

def _refresh_supplier_profile_status(org,db,finish_draft=False):
    # A draft created by the admin wizard stays a draft until the wizard is finished.
    if org.profile_status=='draft' and not finish_draft: return
    contacts=db.scalars(select(Contact).where(Contact.org_id==org.id,Contact.merged_into_contact_id.is_(None),Contact.deleted_at.is_(None))).all()
    has_contact=bool(org.contact_name or any(c.name for c in contacts))
    has_email=False
    for value in [org.business_email,*[c.email for c in contacts]]:
        if value:
            try: norm_email(value);has_email=True;break
            except ValueError: pass
    has_phone=bool(any(c.phone_normalized for c in contacts))
    if org.business_phone:
        try: normalize_business_phone(org.business_phone);has_phone=True
        except ValueError: pass
    has_real_name=bool(org.name and not org.name.startswith('[Imported supplier placeholder:'))
    org.profile_status='complete' if all((has_real_name,org.city,org.address,org.cr_number,has_contact,has_email,has_phone)) else 'incomplete'

def _line_type(label,normalized):
    """Mobile vs landline for display; fax numbers are a separate channel kind and never reach here."""
    if label in {'mobile','office'}: return 'mobile' if label=='mobile' else 'telephone'
    digits=re.sub(r'\D','',normalized or '')
    if digits.startswith('9665') or (digits.startswith('05') and len(digits)==10) or (digits.startswith('5') and len(digits)==9): return 'mobile'
    return 'telephone'

def _contact_data(contact,db):
    channels=db.scalars(select(ContactChannel).where(ContactChannel.contact_id==contact.id).order_by(ContactChannel.kind,ContactChannel.is_primary.desc(),ContactChannel.created_at)).all()
    emails=[{'id':c.id,'value':c.value,'normalized_value':c.normalized_value,'primary':c.is_primary,'verified':c.is_verified,'needs_review':c.needs_review,'source':c.source_value} for c in channels if c.kind=='email']
    phones=[{'id':c.id,'value':c.value,'normalized_value':c.normalized_value,'label':c.label,'line_type':_line_type(c.label,c.normalized_value),'extension':c.extension,'primary':c.is_primary,'verified':c.is_verified,'needs_review':c.needs_review,'source':c.source_value} for c in channels if c.kind=='phone']
    faxes=[{'id':c.id,'value':c.value,'normalized_value':c.normalized_value,'primary':c.is_primary,'source':c.source_value} for c in channels if c.kind=='fax']
    if not emails and contact.email: emails=[{'id':None,'value':contact.email,'normalized_value':contact.email.casefold(),'primary':True,'verified':False,'needs_review':contact.needs_review,'source':contact.raw_email}]
    if not phones and contact.phone: phones=[{'id':None,'value':contact.phone,'normalized_value':contact.phone_normalized,'label':'other','line_type':_line_type('other',contact.phone_normalized or contact.phone),'extension':None,'primary':True,'verified':False,'needs_review':contact.needs_review,'source':contact.raw_phone}]
    if not faxes and contact.fax: faxes=[{'id':None,'value':contact.fax,'normalized_value':contact.fax,'primary':True,'source':contact.raw_phone}]
    related_ids=[contact.id,*db.scalars(select(Contact.id).where(Contact.merged_into_contact_id==contact.id))]
    sources=db.scalars(select(ContactImportSource).where(ContactImportSource.contact_id.in_(related_ids)).order_by(ContactImportSource.created_at)).all()
    responsibilities = db.scalars(select(ImportedSupplierTrade).join(ContactSupplierTrade,
        ContactSupplierTrade.trade_id == ImportedSupplierTrade.id).where(
            ContactSupplierTrade.contact_id.in_(related_ids), ImportedSupplierTrade.org_id == contact.org_id)).all()
    return {**{key:getattr(contact,key) for key in ('id','name','role','email','raw_email','phone','raw_phone','phone_normalized','fax','needs_review','is_primary','created_at')},'emails':emails,'phones':phones,'faxes':faxes,'import_sources':[{'source_reference':s.source_reference,'raw_name':s.raw_name,'raw_email':s.raw_email,'raw_phone':s.raw_phone} for s in sources],'source':'imported' if sources else 'admin', 'source_responsibilities':[{'id':item.id,'material':item.raw_trade,'brands':item.raw_brands,'category':item.raw_type,'mapping_status':item.mapping_status} for item in responsibilities]}

@router.get('/admin/suppliers')
def admin_supplier_list(q:str='', status_filter:str='all', limit:int=Query(26,ge=1,le=100), offset:int=Query(0,ge=0), admin:User=Depends(admin_user), db:Session=Depends(get_db)):
    if status_filter not in {'all','verified','unverified','incomplete','imported','pending_verification','draft'}: raise HTTPException(422,'Invalid supplier filter')
    missing=missing_profile_columns(db)
    stmt=select(Organization).where(Organization.is_supplier.is_(True))
    stmt=stmt.where(Organization.is_active.is_(True))
    if status_filter=='verified': stmt=stmt.where(Organization.verified_status=='verified')
    elif status_filter=='unverified': stmt=stmt.where(Organization.verified_status=='unverified')
    elif status_filter=='incomplete': stmt=stmt.where(literal(True) if 'profile_status' in missing else Organization.profile_status.in_(['incomplete','pending_onboarding','draft']))
    elif status_filter=='draft': stmt=stmt.where(literal(False) if 'profile_status' in missing else Organization.profile_status=='draft')
    elif status_filter=='imported': stmt=stmt.where(Organization.source=='imported')
    elif status_filter=='pending_verification': stmt=stmt.where(Organization.verified_status=='pending')
    if q.strip():
        needle='%'+q.strip().replace('!','!!').replace('%','!%').replace('_','!_')+'%'
        contact_match=select(Contact.id).where(Contact.org_id==Organization.id,or_(Contact.email.ilike(needle,escape='!'),Contact.phone.ilike(needle,escape='!'))).exists()
        terms=[Organization.name.ilike(needle,escape='!'),Organization.city.ilike(needle,escape='!'),Organization.cr_number.ilike(needle,escape='!'),contact_match]
        if 'business_email' not in missing: terms.append(Organization.business_email.ilike(needle,escape='!'))
        if 'business_phone' not in missing: terms.append(Organization.business_phone.ilike(needle,escape='!'))
        stmt=stmt.where(or_(*terms))
    # Do not use DISTINCT on the full Organization entity: PostgreSQL cannot
    # compare its JSON quote_automation column for DISTINCT. Contact search is
    # correlated with EXISTS above, so a supplier can only appear once.
    stmt=stmt.order_by(Organization.name,Organization.id).offset(offset).limit(limit)
    return [record(org) for org in db.scalars(stmt).all()]

@router.get('/admin/suppliers/{org_id}')
def admin_supplier_details(org_id:str, admin:User=Depends(admin_user), db:Session=Depends(get_db)):
    org=_supplier_org(db,org_id)
    contacts=db.scalars(select(Contact).where(Contact.org_id==org_id,Contact.merged_into_contact_id.is_(None),Contact.deleted_at.is_(None)).order_by(Contact.created_at,Contact.id)).all()
    contact_capabilities={contact.id:[] for contact in contacts}
    caps=db.scalars(select(Capability).where(Capability.org_id==org_id).order_by(Capability.created_at,Capability.id)).all()
    # Bulk-load the taxonomy and materials once (previously one query per capability and link).
    category_map={}
    wanted={cap.category_id for cap in caps}
    while wanted:
        rows=db.scalars(select(Category).where(Category.id.in_(sorted(wanted)))).all()
        category_map.update({row.id:row for row in rows})
        wanted={row.parent_id for row in rows if row.parent_id and row.parent_id not in category_map}
    material_ids=sorted({m for cap in caps for m in (cap.material_ids or []) if isinstance(m,str)})
    material_map={}
    for start in range(0,len(material_ids),900):
        material_map.update({m.id:m for m in db.scalars(select(Material).where(Material.id.in_(material_ids[start:start+900])))})
    cap_map={cap.id:cap for cap in caps}
    if contacts and caps:
        for link in db.scalars(select(ContactCapability).where(ContactCapability.contact_id.in_([c.id for c in contacts]),ContactCapability.capability_id.in_(list(cap_map)))):
            cap=cap_map[link.capability_id];category=category_map.get(cap.category_id)
            if not category: continue
            parent=category_map.get(category.parent_id) if category.parent_id else None
            assigned_material_ids = link.material_ids if link.material_ids is not None else cap.material_ids
            materials=[material_map[m] for m in (assigned_material_ids or []) if m in material_map]
            contact_capabilities[link.contact_id].append({'capability_id':cap.id,'category_id':category.id,
                'category':f'{parent.name_en} / {category.name_en}' if parent else category.name_en,
                'materials':[m.name_en for m in materials], 'material_ids':link.material_ids,
                'is_primary':link.is_primary})
    verifications=db.scalars(select(Verification).where(Verification.org_id==org_id).order_by(Verification.created_at.desc())).all()
    latest=verifications[0] if verifications else None
    cap_items=[]
    for cap in caps:
        category=category_map.get(cap.category_id)
        parent=category_map.get(category.parent_id) if category and category.parent_id else None
        materials=[material_map[m] for m in (cap.material_ids or []) if m in material_map]
        cap_items.append({'id':cap.id,'main_category':parent.name_en if parent else (category.name_en if category else None),'subcategory':category.name_en if parent else None,'category_id':cap.category_id,'materials':[{'id':m.id,'name':m.name_en,'unit':m.unit} for m in materials],'brands':cap.brands or [],'units':sorted({m.unit for m in materials if m.unit}),'trade_keywords':cap.trade_keywords,'confirmed':cap.confirmed,'eligibility_status':cap.eligibility_status,'mapping_source':cap.mapping_source,'created_at':cap.created_at,'city':cap.city})
    trades=db.scalars(select(ImportedSupplierTrade).where(ImportedSupplierTrade.org_id==org_id).order_by(ImportedSupplierTrade.created_at)).all()
    trade_contacts={trade.id:[] for trade in trades}
    if trades and contacts:
        for trade_id, contact_id in db.execute(select(ContactSupplierTrade.trade_id,ContactSupplierTrade.contact_id).where(
            ContactSupplierTrade.trade_id.in_([trade.id for trade in trades]),
            ContactSupplierTrade.contact_id.in_([contact.id for contact in contacts]))):
            trade_contacts[trade_id].append(contact_id)
    inspection=[]
    for trade in trades:
        parts=[part.strip() for part in trade.raw_type.split('/') if part.strip()]
        if parts and parts[0].casefold() in {'civil','electrical','mechanical'}:
            discipline,hierarchy=parts[0].title(),parts[1:]
        else:
            # 'Civil - Infrastructure Interfaces / Covers' -> Civil / Infrastructure Interfaces / Covers
            discipline,root=split_discipline(parts[0] if parts else None)
            hierarchy=[root,*parts[1:]] if discipline else parts
        inspection.append({'id':trade.id,'discipline':discipline,'main_category':hierarchy[0] if hierarchy else None,
            'subcategory':hierarchy[1] if len(hierarchy)>1 else None,'products':trade.raw_products or trade.raw_trade or None,
            'brands':[item.strip() for item in trade.raw_brands.split(';') if item.strip()],
            'contact_ids':list(dict.fromkeys(trade_contacts[trade.id])), 'mapping_status':trade.mapping_status})
    for cap in cap_items:
        if any((item['main_category'] or '').casefold()==(cap['main_category'] or '').casefold() and
               (item['subcategory'] or '').casefold()==(cap['subcategory'] or '').casefold() for item in inspection):
            continue
        inspection.append({'id':cap['id'],'discipline':None,'main_category':cap['main_category'],
            'subcategory':cap['subcategory'],'products':'; '.join(m['name'] for m in cap['materials']) or cap['trade_keywords'] or None,
            'brands':cap['brands'],'contact_ids':list(dict.fromkeys(c.id for c in contacts if any(
                link['capability_id']==cap['id'] for link in contact_capabilities[c.id]))),
            'mapping_status':cap['eligibility_status']})
    files=db.scalars(select(StoredFile).where(StoredFile.organization_id==org_id,StoredFile.status=='available',StoredFile.deleted_at.is_(None))).all()
    docs=[{'id':v.id,'name':v.document_key.rsplit('/',1)[-1] if v.document_key else 'Verification document','status':v.status,'download_url':f'/organizations/admin/review/verification/{v.id}/document-url'} for v in verifications if v.document_key]
    for f in files:
        if not any(x['id']==f.id for x in docs):
            docs.append({'id':f.id,'name':f.safe_filename,'purpose':f.purpose,'status':f.status,'download_url':f'/files/{f.id}/download-url'})
    last_audit=db.scalar(select(func.max(AuditEvent.created_at)).where(AuditEvent.org_id==org_id))
    extensions=detail_extensions(db,org)
    return {**extensions,'company':{**{key:getattr(org,key) for key in ('id','name','trading_name','company_type','country','region','city','address','cr_number','vat_number','website','description','source','created_at','contact_name','designation','business_email','business_phone','logo_file_id')},'logo_url':f'/api/v1/files/public/{org.logo_file_id}' if org.logo_file_id else None},
        'contacts':[{**_contact_data(c,db),'assigned_capabilities':contact_capabilities[c.id]} for c in contacts],
        'status':{'profile_status':org.profile_status,'verification_status':org.verified_status,'onboarding_status':'complete' if db.scalar(select(Member.id).where(Member.organization_id==org_id)) else 'pending_onboarding','source':org.source,'last_updated_at':last_audit or org.created_at,'verified_by':latest.reviewer_id if latest and latest.status=='approved' else None,'verified_at':latest.reviewed_at if latest and latest.status=='approved' else None,'rejected_by':latest.reviewer_id if latest and latest.status=='rejected' else None,'rejected_at':latest.reviewed_at if latest and latest.status=='rejected' else None,'rejection_reason':latest.reviewer_notes if latest and latest.status=='rejected' else None},
        'capabilities':cap_items,'capability_inspection':inspection,'pending_category_mappings':[{'id':x.id,'raw_trade':x.raw_trade,'raw_type':x.raw_type,'raw_location':x.raw_location,'mapping_status':x.mapping_status} for x in trades if x.mapping_status not in {'approved','mapped'}],
        'documents':docs,'verification_history':[{'id':v.id,'status':v.status,'cr_number':v.cr_number,'reviewer_id':v.reviewer_id,'reviewer_notes':v.reviewer_notes,'reviewed_at':v.reviewed_at,'created_at':v.created_at} for v in verifications]}

@router.patch('/admin/suppliers/{org_id}')
def admin_update_supplier(org_id:str,payload:SupplierProfileAdminUpdate,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    org=_supplier_org(db,org_id)
    values=payload.model_dump(exclude_unset=True)
    if 'name' in values and values['name'] is None: raise HTTPException(422,'Company name cannot be cleared')
    for key,value in values.items():
        if value is not None and isinstance(value,str): value=value.strip() or None
        setattr(org,key,value)
    if 'name' in values and org.name: org.name_normalized=normalize_company_name(org.name)
    _refresh_supplier_profile_status(org,db)
    audit(db,admin,'supplier.profile_updated',org_id,org_id,fields=list(values))
    db.commit(); return {'saved':True,'profile_status':org.profile_status}

def _save_admin_contact(org_id,payload,admin,db,contact=None):
    values=payload.model_dump(exclude_unset=True)
    is_new=contact is None
    if contact is None:
        name=(values.get('name') or '').strip().casefold()
        emails=[part.strip().casefold() for part in re.split(r'[,;/]',values.get('email') or '') if part.strip()]
        email=next((part for part in emails if re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',part)),None)
        if name and email and db.scalar(select(Contact.id).where(
            Contact.org_id==org_id, Contact.deleted_at.is_(None),
            Contact.merged_into_contact_id.is_(None),
            func.lower(func.trim(Contact.name))==name,
            func.lower(func.trim(Contact.email))==email)):
            raise HTTPException(409, 'This contact already exists for the supplier')
        contact=Contact(org_id=org_id,permission_to_notify=False);db.add(contact);db.flush()
    if 'name' in values: contact.name=(values['name'] or '').strip() or None
    if 'role' in values: contact.role=(values['role'] or '').strip() or None
    if values.get('is_primary'):
        db.query(Contact).filter(Contact.org_id==org_id,Contact.id!=contact.id,Contact.deleted_at.is_(None)).update({Contact.is_primary:False},synchronize_session=False)
    if 'is_primary' in values:contact.is_primary=bool(values['is_primary'])
    if 'fax' in values: contact.fax=(values['fax'] or '').strip() or None
    review=False
    if 'email' in values:
        raw=(values['email'] or '').strip()
        contact.raw_email=raw or None
        emails=[part.strip() for part in re.split(r'[,;/]',raw) if part.strip()]
        valid=next((e.casefold() for e in emails if re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+',e)),None)
        contact.email=valid
        review=bool(raw and not valid)
    if 'phone' in values:
        raw=(values['phone'] or '').strip();contact.raw_phone=raw or None;contact.phone=raw or None;contact.phone_normalized=None
        if raw:
            try: contact.phone_normalized=normalize_business_phone(raw);contact.phone=contact.phone_normalized
            except ValueError: review=True
    if 'email' in values:
        parsed,invalid=parse_emails(values['email'])
        review=review or invalid
        for email in parsed: _add_channel(db,contact,'email',email,email,'other',values['email'] or '',None)
    if 'phone' in values or 'fax' in values:
        parsed,invalid=parse_phones(values.get('phone') or values.get('fax'), 'SA')
        review=review or invalid
        for item in parsed:
            kind='fax' if 'fax' in values and not values.get('phone') else item['kind']
            _add_channel(db,contact,kind,item['value'],item['normalized'],'fax' if kind=='fax' else item['label'],values.get('phone') or values.get('fax') or '',None,item['extension'])
    contact.needs_review=contact.needs_review or review
    db.add(contact);db.flush();_refresh_supplier_profile_status(db.get(Organization,org_id),db);audit(db,admin,'supplier.contact_added' if is_new else 'supplier.contact_updated',org_id,contact.id)
    db.commit();db.refresh(contact);return _contact_data(contact,db)

@router.post('/admin/suppliers/{org_id}/contacts',status_code=201)
def admin_add_supplier_contact(org_id:str,payload:SupplierContactAdminInput,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    _supplier_org(db,org_id);return _save_admin_contact(org_id,payload,admin,db)

@router.patch('/admin/suppliers/{org_id}/contacts/{contact_id}')
def admin_edit_supplier_contact(org_id:str,contact_id:str,payload:SupplierContactAdminInput,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    _supplier_org(db,org_id);contact=db.get(Contact,contact_id)
    if not contact or contact.org_id!=org_id:raise HTTPException(404,'Supplier contact not found')
    return _save_admin_contact(org_id,payload,admin,db,contact)

def _contact_duplicate_preview(db,org_id):
    contacts=db.scalars(select(Contact).where(Contact.org_id==org_id,Contact.merged_into_contact_id.is_(None),Contact.deleted_at.is_(None)).order_by(Contact.created_at,Contact.id)).all()
    channels=db.scalars(select(ContactChannel).where(ContactChannel.org_id==org_id)).all()
    by_contact={c.id:[] for c in contacts}
    for channel in channels:
        if channel.contact_id in by_contact: by_contact[channel.contact_id].append(channel)
    def identities(contact):
        rows=list(by_contact[contact.id])
        raw_emails,_=parse_emails(contact.raw_email)
        for value in set(raw_emails + ([contact.email.strip().casefold()] if contact.email else [])):
            if not any(c.kind=='email' and c.normalized_value==value for c in rows): rows.append(SimpleNamespace(kind='email',normalized_value=value,label='other'))
        raw_phones,_=parse_phones(contact.raw_phone,'SA')
        phone_ids={p['normalized'] for p in raw_phones}
        if contact.phone:
            phone_ids.add(contact.phone_normalized or re.sub(r'[^0-9+]', '', contact.phone))
        for value in phone_ids:
            if value and not any(c.kind=='phone' and c.normalized_value==value for c in rows): rows.append(SimpleNamespace(kind='phone',normalized_value=value,label='other'))
        if contact.fax:
            value=re.sub(r'[^0-9+]', '', contact.fax)
            if value and not any(c.kind=='fax' and c.normalized_value==value for c in rows): rows.append(SimpleNamespace(kind='fax',normalized_value=value,label='fax'))
        return rows
    for contact in contacts: by_contact[contact.id]=identities(contact)
    safe_edges=[]; review_edges=[]
    for i,left in enumerate(contacts):
        for right in contacts[i+1:]:
            emails={c.normalized_value for c in by_contact[left.id]+by_contact[right.id] if c.kind=='email'}
            shared_email=bool({c.normalized_value for c in by_contact[left.id] if c.kind=='email'} & {c.normalized_value for c in by_contact[right.id] if c.kind=='email'})
            left_name,right_name=norm_name(left.name),norm_name(right.name)
            conflict=bool(left_name and right_name and left_name!=right_name)
            overlapping = bool({(c.kind,c.normalized_value) for c in by_contact[left.id]} & {(c.kind,c.normalized_value) for c in by_contact[right.id]})
            mobile_overlap=bool({c.normalized_value for c in by_contact[left.id] if c.kind=='phone' and c.label=='mobile'} & {c.normalized_value for c in by_contact[right.id] if c.kind=='phone' and c.label=='mobile'})
            if shared_email or (overlapping and left_name and left_name==right_name) or (mobile_overlap and not conflict):
                group={'contact_ids':[left.id,right.id],'names':[left.name,right.name],'shared_emails':sorted(emails)}
                (review_edges if conflict else safe_edges).append(group)
    parent={c.id:c.id for c in contacts}
    def find(value):
        while parent[value]!=value:
            parent[value]=parent[parent[value]];value=parent[value]
        return value
    for edge in safe_edges+review_edges:
        a,b=edge['contact_ids'];parent[find(b)]=find(a)
    clusters={}
    for edge in safe_edges+review_edges:
        root=find(edge['contact_ids'][0]);clusters.setdefault(root,{'ids':set(),'manual':False,'emails':set()})
        clusters[root]['ids'].update(edge['contact_ids']);clusters[root]['manual']|=edge in review_edges
        clusters[root]['emails'].update(edge['shared_emails'])
    safe=[];review=[]
    contacts_by_id={c.id:c for c in contacts}
    for cluster in clusters.values():
        ids=sorted(cluster['ids']);names=[contacts_by_id[cid].name for cid in ids]
        unique_names={norm_name(name) for name in names if norm_name(name)}
        group={'contact_ids':ids,'names':names,'shared_emails':sorted(cluster['emails'])}
        (review if cluster['manual'] or len(unique_names)>1 else safe).append(group)
    involved={cid for group in safe+review for cid in group['contact_ids']}
    return {'existing_contact_count':len(contacts),'duplicate_groups_detected':len(safe)+len(review),'safe_groups':safe,
        'contacts_requiring_manual_review':review,'records_remaining_separate':[{'id':c.id,'name':c.name} for c in contacts if c.id not in involved],
        'expected_contact_count_after_cleanup':len(contacts)-sum(len(group['contact_ids'])-1 for group in safe)}

def _merge_contact_capabilities(db,source_id,target_id):
    for link in db.scalars(select(ContactCapability).where(ContactCapability.contact_id==source_id)).all():
        existing=db.scalar(select(ContactCapability).where(ContactCapability.contact_id==target_id,ContactCapability.capability_id==link.capability_id))
        if existing:
            existing.is_primary=existing.is_primary or link.is_primary;db.delete(link)
        else:link.contact_id=target_id

@router.get('/admin/suppliers/{org_id}/contacts/deduplication-preview')
def admin_preview_supplier_contact_deduplication(org_id:str,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    _supplier_org(db,org_id)
    return _contact_duplicate_preview(db,org_id)

@router.post('/admin/suppliers/{org_id}/contacts/deduplication')
def admin_execute_supplier_contact_deduplication(org_id:str,payload:ContactActionConfirmation,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    org=_supplier_org(db,org_id)
    if not payload.confirm: raise HTTPException(422,'Explicit confirmation is required')
    preview=_contact_duplicate_preview(db,org_id)
    merged=[]
    try:
        for group in preview['safe_groups']:
            contacts=[db.get(Contact,cid) for cid in group['contact_ids']]
            contacts=[c for c in contacts if c and c.deleted_at is None and c.merged_into_contact_id is None]
            if len(contacts)<2: continue
            canonical=min(contacts,key=lambda c:(c.created_at,c.id))
            for duplicate in contacts:
                if duplicate.id==canonical.id: continue
                # Recover valid addresses and numbers that older imports left only in raw cells.
                emails=set(parse_emails(canonical.raw_email)[0]+parse_emails(duplicate.raw_email)[0])
                emails.update(value for value in (canonical.email,duplicate.email) if value)
                for email in emails:
                    _add_channel(db,canonical,'email',email,email,'other',duplicate.raw_email or canonical.raw_email or '',None)
                for source_contact in (canonical,duplicate):
                    recovered,_=parse_phones(source_contact.raw_phone,'SA')
                    if source_contact.phone:
                        scalar,_=parse_phones(source_contact.phone,'SA');recovered.extend(scalar)
                        if source_contact.phone_normalized and not any(item['normalized']==source_contact.phone_normalized for item in recovered):
                            recovered.append({'value':source_contact.phone,'normalized':source_contact.phone_normalized,'kind':'phone','label':'other','extension':None})
                    if source_contact.fax:
                        fax_numbers,_=parse_phones(source_contact.fax,'SA')
                        recovered.extend({**item,'kind':'fax','label':'fax'} for item in fax_numbers)
                    for item in recovered:
                        _add_channel(db,canonical,item['kind'],item['value'],item['normalized'],item['label'],source_contact.raw_phone or '',None,item['extension'])
                channels=db.scalars(select(ContactChannel).where(ContactChannel.contact_id==duplicate.id)).all()
                for channel in channels:
                    existing=db.scalar(select(ContactChannel).where(ContactChannel.contact_id==canonical.id,
                        ContactChannel.kind==channel.kind,ContactChannel.normalized_value==channel.normalized_value))
                    if existing:
                        if channel.source_value and channel.source_value not in (existing.source_value or ''):
                            existing.source_value=((existing.source_value or '')+' | '+channel.source_value)[:500]
                        db.delete(channel)
                    else: channel.contact_id=canonical.id
                _merge_contact_capabilities(db,duplicate.id,canonical.id)
                canonical.name=canonical.name or duplicate.name
                canonical.role=canonical.role or duplicate.role
                canonical.raw_email=canonical.raw_email or duplicate.raw_email
                canonical.raw_phone=canonical.raw_phone or duplicate.raw_phone
                canonical.needs_review=canonical.needs_review or duplicate.needs_review
                duplicate.merged_into_contact_id=canonical.id
                merged.append({'from':duplicate.id,'to':canonical.id})
        if merged:
            audit(db,admin,'supplier.contacts_deduplicated',org_id,org_id,merged=merged,preview=preview)
        db.commit()
    except Exception:
        db.rollback();raise
    return {'merged_contacts':merged,'contacts_merged':len(merged),'preview':_contact_duplicate_preview(db,org_id)}

@router.post('/admin/suppliers/{org_id}/contacts/{contact_id}/channels',status_code=201)
def admin_add_supplier_contact_channel(org_id:str,contact_id:str,payload:ContactChannelAdminInput,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    _supplier_org(db,org_id);contact=db.get(Contact,contact_id)
    if not contact or contact.org_id!=org_id or contact.deleted_at or contact.merged_into_contact_id: raise HTTPException(404,'Supplier contact not found')
    if payload.kind=='email':
        emails,invalid=parse_emails(payload.value)
        if invalid or len(emails)!=1: raise HTTPException(422,'Enter one valid email address')
        value=normalized=emails[0]
    else:
        phones,invalid=parse_phones(payload.value,'SA')
        if invalid or len(phones)!=1: raise HTTPException(422,'Enter one valid phone or fax number')
        item=phones[0];value=item['value'];normalized=item['normalized']
    if db.scalar(select(ContactChannel.id).where(ContactChannel.contact_id==contact.id,ContactChannel.kind==payload.kind,ContactChannel.normalized_value==normalized)):
        return _contact_data(contact,db)
    db.add(ContactChannel(contact_id=contact.id,org_id=org_id,kind=payload.kind,value=value,normalized_value=normalized,
        label='fax' if payload.kind=='fax' else payload.label,is_primary=False,source_value='Admin added'))
    audit(db,admin,'supplier.contact_channel_added',org_id,contact.id,kind=payload.kind,normalized_value=normalized)
    db.commit();return _contact_data(contact,db)

@router.delete('/admin/suppliers/{org_id}/contacts/{contact_id}/channels/{channel_id}')
def admin_remove_supplier_contact_channel(org_id:str,contact_id:str,channel_id:str,payload:ContactActionConfirmation,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    _supplier_org(db,org_id);contact=db.get(Contact,contact_id);channel=db.get(ContactChannel,channel_id)
    if not payload.confirm: raise HTTPException(422,'Explicit confirmation is required')
    if not contact or contact.org_id!=org_id or not channel or channel.contact_id!=contact_id: raise HTTPException(404,'Contact channel not found')
    was_primary=channel.is_primary;kind=channel.kind
    audit(db,admin,'supplier.contact_channel_removed',org_id,contact.id,channel={k:getattr(channel,k) for k in ('kind','value','normalized_value','label','source_value')})
    db.delete(channel);db.flush()
    if was_primary:
        replacement=db.scalar(select(ContactChannel).where(ContactChannel.contact_id==contact.id,ContactChannel.kind==kind).order_by(ContactChannel.created_at,ContactChannel.id).limit(1))
        if replacement:replacement.is_primary=True
    db.commit();return {'deleted':True}

@router.patch('/admin/suppliers/{org_id}/contacts/{contact_id}/channels/{channel_id}')
def admin_update_supplier_contact_channel(org_id:str,contact_id:str,channel_id:str,payload:ContactChannelUpdateInput,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    _supplier_org(db,org_id);contact=db.get(Contact,contact_id);channel=db.get(ContactChannel,channel_id)
    if not contact or contact.org_id!=org_id or not channel or channel.contact_id!=contact_id: raise HTTPException(404,'Contact channel not found')
    fields=payload.model_dump(exclude_unset=True)
    if fields.get('is_primary'):
        db.query(ContactChannel).filter(ContactChannel.contact_id==contact_id,ContactChannel.kind==channel.kind).update({ContactChannel.is_primary:False},synchronize_session=False)
    for key,value in fields.items():setattr(channel,key,value)
    audit(db,admin,'supplier.contact_channel_updated',org_id,contact.id,channel_id=channel_id,fields=fields)
    db.commit();return _contact_data(contact,db)

@router.patch('/admin/suppliers/{org_id}/contacts/{contact_id}/review')
def admin_mark_supplier_contact_review(org_id:str,contact_id:str,payload:ContactReviewInput,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    _supplier_org(db,org_id);contact=db.get(Contact,contact_id)
    if not contact or contact.org_id!=org_id or contact.deleted_at or contact.merged_into_contact_id:raise HTTPException(404,'Supplier contact not found')
    contact.needs_review=payload.needs_review
    audit(db,admin,'supplier.contact_review_status_updated',org_id,contact.id,needs_review=payload.needs_review)
    db.commit();return _contact_data(contact,db)

@router.post('/admin/suppliers/{org_id}/contacts/merge')
def admin_merge_supplier_contacts(org_id:str,payload:ContactMergeInput,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    _supplier_org(db,org_id)
    if not payload.confirm:raise HTTPException(422,'Explicit confirmation is required')
    if payload.canonical_contact_id in payload.duplicate_contact_ids or len(set(payload.duplicate_contact_ids))!=len(payload.duplicate_contact_ids):raise HTTPException(422,'Choose distinct contacts')
    contacts=[db.get(Contact,cid) for cid in [payload.canonical_contact_id,*payload.duplicate_contact_ids]]
    if any(not c or c.org_id!=org_id or c.deleted_at or c.merged_into_contact_id for c in contacts):raise HTTPException(404,'Supplier contact not found')
    canonical=contacts[0];merged=[]
    try:
        for duplicate in contacts[1:]:
            for channel in db.scalars(select(ContactChannel).where(ContactChannel.contact_id==duplicate.id)).all():
                existing=db.scalar(select(ContactChannel).where(ContactChannel.contact_id==canonical.id,ContactChannel.kind==channel.kind,ContactChannel.normalized_value==channel.normalized_value))
                if existing:
                    if channel.source_value and channel.source_value not in (existing.source_value or ''):existing.source_value=((existing.source_value or '')+' | '+channel.source_value)[:500]
                    db.delete(channel)
                else:channel.contact_id=canonical.id
            _merge_contact_capabilities(db,duplicate.id,canonical.id)
            canonical.name=canonical.name or duplicate.name;canonical.role=canonical.role or duplicate.role
            canonical.raw_email=canonical.raw_email or duplicate.raw_email;canonical.raw_phone=canonical.raw_phone or duplicate.raw_phone
            canonical.needs_review=canonical.needs_review or duplicate.needs_review
            duplicate.merged_into_contact_id=canonical.id;merged.append(duplicate.id)
        audit(db,admin,'supplier.contacts_manually_merged',org_id,canonical.id,merged_contact_ids=merged,reason=payload.reason)
        db.commit()
    except Exception:db.rollback();raise
    return _contact_data(canonical,db)

@router.delete('/admin/suppliers/{org_id}/contacts/{contact_id}')
def admin_delete_supplier_contact(org_id:str,contact_id:str,payload:ContactActionConfirmation,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    _supplier_org(db,org_id);contact=db.get(Contact,contact_id)
    if not payload.confirm: raise HTTPException(422,'Explicit confirmation is required')
    if not contact or contact.org_id!=org_id or contact.deleted_at or contact.merged_into_contact_id: raise HTTPException(404,'Supplier contact not found')
    contact.deleted_at=utcnow();audit(db,admin,'supplier.contact_deleted',org_id,contact.id,name=contact.name,email=contact.email,phone=contact.phone)
    db.commit();return {'deleted':True}

@router.post('/admin/suppliers/{org_id}/contacts/{contact_id}/capabilities',status_code=201)
def admin_assign_contact_capability(org_id:str,contact_id:str,payload:SupplierContactCapabilityInput,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    org=_supplier_org(db,org_id);contact=db.get(Contact,contact_id)
    if not contact or contact.org_id!=org_id or contact.deleted_at or contact.merged_into_contact_id:raise HTTPException(404,'Supplier contact not found')
    category,material_ids,city=_admin_capability_values(org_id,SupplierCapabilityAdminInput(category_id=payload.category_id,city=org.city or '',material_ids=payload.material_ids),db)
    capability=db.scalar(select(Capability).where(Capability.org_id==org_id,Capability.category_id==category.id,
        func.lower(func.trim(Capability.city))==city.casefold()).with_for_update())
    if capability is None:
        # Delivery coverage may be stored as one row per served city; reuse the category's
        # existing capability instead of creating a duplicate area from the office city.
        capability=db.scalar(select(Capability).where(Capability.org_id==org_id,Capability.category_id==category.id)
            .order_by(Capability.confirmed.desc(),Capability.created_at).limit(1).with_for_update())
    created=capability is None
    if capability is None:
        capability=Capability(org_id=org_id,category_id=category.id,city=city,material_ids=[],trade_keywords='',confirmed=True,
            accepts_rfqs=True,eligibility_status='enabled',mapping_source='admin');db.add(capability);db.flush()
    capability.material_ids=sorted(set([*(capability.material_ids or []),*material_ids]))
    relation=db.scalar(select(ContactCapability).where(ContactCapability.contact_id==contact.id,ContactCapability.capability_id==capability.id))
    if relation is None:
        relation=ContactCapability(contact_id=contact.id,capability_id=capability.id,is_primary=payload.is_primary,
            material_ids=material_ids or None);db.add(relation)
    elif payload.is_primary:relation.is_primary=True
    relation.material_ids=material_ids or None
    if payload.is_primary:
        db.query(ContactCapability).filter(ContactCapability.capability_id==capability.id,ContactCapability.contact_id!=contact.id).update({ContactCapability.is_primary:False},synchronize_session=False)
    audit(db,admin,'supplier.contact_capability_assigned',org_id,contact.id,capability_id=capability.id,category_id=category.id,created=created)
    db.commit();return {'capability_id':capability.id,'created':created,'assigned':True}

@router.delete('/admin/suppliers/{org_id}/contacts/{contact_id}/capabilities/{capability_id}')
def admin_unassign_contact_capability(org_id:str,contact_id:str,capability_id:str,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    _supplier_org(db,org_id)
    relation=db.scalar(select(ContactCapability).where(ContactCapability.contact_id==contact_id,ContactCapability.capability_id==capability_id))
    if not relation or not db.scalar(select(Contact.id).where(Contact.id==contact_id,Contact.org_id==org_id)):raise HTTPException(404,'Contact capability assignment not found')
    db.delete(relation);audit(db,admin,'supplier.contact_capability_unassigned',org_id,contact_id,capability_id=capability_id);db.commit();return {'unassigned':True}

@router.post('/admin/suppliers/{org_id}/archive')
def admin_archive_supplier(org_id:str,payload:SupplierArchiveInput,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    org=_supplier_org(db,org_id)
    if not payload.confirm:raise HTTPException(422,'Explicit confirmation is required')
    org.is_active=False
    audit(db,admin,'supplier.archived',org_id,org_id,reason=payload.reason,preserved_contacts=True,preserved_capabilities=True)
    db.commit();return {'archived':True,'supplier_id':org.id}

def _admin_capability_values(org_id,payload,db):
    category=db.scalar(select(Category).where(Category.id==payload.category_id,Category.active.is_(True)))
    if not category:raise HTTPException(422,'Choose an active category')
    material_ids=sorted(set(payload.material_ids))
    materials=db.scalars(select(Material).where(Material.id.in_(material_ids),Material.active.is_(True))).all() if material_ids else []
    if len(materials)!=len(material_ids):raise HTTPException(422,'Every selected material must be active')
    if any(category.id not in {m.category_id,m.main_category_id,m.subcategory_id} for m in materials):
        raise HTTPException(422,'Selected materials must belong to the capability category')
    return category,material_ids,' '.join(payload.city.split())

@router.post('/admin/suppliers/{org_id}/capabilities',status_code=201)
def admin_add_supplier_capability(org_id:str,payload:SupplierCapabilityAdminInput,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    _supplier_org(db,org_id);category,material_ids,city=_admin_capability_values(org_id,payload,db)
    cap=db.scalar(select(Capability).where(Capability.org_id==org_id,Capability.category_id==category.id,
        func.lower(func.trim(Capability.city))==city.casefold()).with_for_update())
    created=cap is None
    if cap is None:
        cap=Capability(org_id=org_id,category_id=category.id,city=city,material_ids=[],trade_keywords='',
            confirmed=True,accepts_rfqs=True,eligibility_status='enabled',mapping_source='admin')
        db.add(cap)
    cap.material_ids=sorted(set((cap.material_ids or [])+material_ids))
    existing=[part.strip() for part in (cap.trade_keywords or '').split(' | ') if part.strip()]
    for part in payload.trade_keywords.split('|'):
        value=part.strip()
        if value and value not in existing:existing.append(value)
    cap.trade_keywords=' | '.join(existing)[:5000]
    if cap.eligibility_status not in {'rejected','revoked','suspended'}:
        cap.confirmed=True;cap.accepts_rfqs=True;cap.eligibility_status='enabled'
    db.flush();audit(db,admin,'supplier.capability_admin_added',org_id,cap.id,category_id=category.id,created=created)
    db.commit();return {'id':cap.id,'category_id':cap.category_id,'city':cap.city,'trade_keywords':cap.trade_keywords,
        'material_ids':cap.material_ids,'confirmed':cap.confirmed,'eligibility_status':cap.eligibility_status,'created':created}

@router.patch('/admin/suppliers/{org_id}/capabilities/{capability_id}')
def admin_edit_supplier_capability(org_id:str,capability_id:str,payload:SupplierCapabilityAdminInput,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    _supplier_org(db,org_id);cap=db.get(Capability,capability_id)
    if not cap or cap.org_id!=org_id:raise HTTPException(404,'Supplier capability not found')
    category,material_ids,city=_admin_capability_values(org_id,payload,db)
    duplicate=db.scalar(select(Capability.id).where(Capability.org_id==org_id,Capability.category_id==category.id,
        func.lower(func.trim(Capability.city))==city.casefold(),Capability.id!=cap.id))
    if duplicate:raise HTTPException(409,'This supplier capability already exists')
    before={'category_id':cap.category_id,'city':cap.city,'trade_keywords':cap.trade_keywords,'material_ids':cap.material_ids}
    cap.category_id=category.id;cap.city=city;cap.trade_keywords=payload.trade_keywords.strip()
    cap.material_ids=material_ids;cap.mapping_source='admin';cap.confirmed=True;cap.accepts_rfqs=True
    if cap.eligibility_status not in {'rejected','revoked','suspended'}:cap.eligibility_status='enabled'
    audit(db,admin,'supplier.capability_admin_updated',org_id,cap.id,before=before,after={'category_id':category.id,'city':city})
    db.commit();return {'id':cap.id,'category_id':cap.category_id,'city':cap.city,'trade_keywords':cap.trade_keywords,
        'material_ids':cap.material_ids,'confirmed':cap.confirmed,'eligibility_status':cap.eligibility_status}

@router.delete('/admin/suppliers/{org_id}/capabilities/{capability_id}',status_code=204)
def admin_delete_supplier_capability(org_id:str,capability_id:str,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    _supplier_org(db,org_id);cap=db.get(Capability,capability_id)
    if not cap or cap.org_id!=org_id:raise HTTPException(404,'Supplier capability not found')
    audit(db,admin,'supplier.capability_admin_removed',org_id,cap.id,category_id=cap.category_id)
    db.delete(cap);db.commit()

def _supplier_review(org_id,admin,db,status,reason=None):
    org=_supplier_org(db,org_id)
    if status=='approved' and org.verified_status=='verified': raise HTTPException(409,'Supplier is already verified')
    if status=='approved' and db.scalar(select(Verification.id).where(Verification.org_id==org_id,Verification.document_key.is_not(None),Verification.status.in_(['pending','needs_information']))):
        raise HTTPException(409,'Uploaded verification evidence requires the existing document scanner review before approval')
    if status=='approved' and org.cr_number and db.scalar(select(Organization.id).where(Organization.id!=org.id,Organization.cr_number==org.cr_number,Organization.verified_status=='verified')):
        raise HTTPException(409,'A verified company already uses this CR')
    now=__import__('datetime').datetime.now(__import__('datetime').UTC)
    item=Verification(org_id=org.id,cr_number=org.cr_number,status=status,reviewer_id=admin.id,reviewer_notes=reason,reviewed_at=now)
    db.add(item);db.flush();org.verified_status={'approved':'verified','needs_information':'pending','rejected':'rejected'}[status]
    db.add(Outbox(event='company.verification_updated',payload={'org_id':org.id,'status':org.verified_status},dedupe_key=f'company-verification:{item.id}'))
    audit(db,admin,{'approved':'supplier.verified','needs_information':'supplier.information_requested','rejected':'supplier.rejected'}[status],org.id,item.id,reason=reason)
    db.commit();db.refresh(item);return {'id':item.id,'status':item.status,'verified_status':org.verified_status,'reviewed_at':item.reviewed_at}

@router.post('/admin/suppliers/{org_id}/verify')
def admin_verify_supplier(org_id:str,payload:SupplierReviewAction,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    return _supplier_review(org_id,admin,db,'approved',payload.reason)

@router.post('/admin/suppliers/{org_id}/request-information')
def admin_request_supplier_information(org_id:str,payload:SupplierReviewAction,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    if not payload.reason:raise HTTPException(422,'Request details are required')
    return _supplier_review(org_id,admin,db,'needs_information',payload.reason)

@router.post('/admin/suppliers/{org_id}/reject')
def admin_reject_supplier(org_id:str,payload:SupplierReviewAction,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    if not payload.reason:raise HTTPException(422,'A rejection reason is required')
    return _supplier_review(org_id,admin,db,'rejected',payload.reason)
# Publication preferences reuse the organization authorization boundary.
router.include_router(public_profile_router)
router.include_router(supplier_admin_router)
from app.modules.supplier_catalog.router import router as supplier_catalog_router  # noqa: E402
router.include_router(supplier_catalog_router)

def business_records(db,organizations):
    """Keep pre-existing administrator/import contacts visible in the profile."""
    contacts={}
    ids=[org.id for org in organizations]
    if ids:
        for contact in db.scalars(select(Contact).where(Contact.org_id.in_(ids)).order_by(Contact.created_at,Contact.id)).all():
            contacts.setdefault(contact.org_id,contact)
    result=[]
    for org in organizations:
        data=record(org);contact=contacts.get(org.id)
        if contact:
            for field,source in [('contact_name','name'),('business_email','email'),('business_phone','phone')]:
                if data[field] is None:data[field]=getattr(contact,source)
        result.append(data)
    return result

@router.post('',status_code=201,response_model=OrganizationOut)
def create(payload:OrgCreate,user:User=Depends(current_user),db:Session=Depends(get_db)):
    if missing_profile_columns(db):
        raise HTTPException(503,'Company creation requires the pending supplier profile database migration. Existing accounts can still sign in.')
    if payload.cr_number and db.scalar(select(Organization.id).where(Organization.cr_number==payload.cr_number,Organization.verified_status=='verified')):
        raise HTTPException(409,'A verified company already uses this CR')
    if payload.is_supplier and payload.cr_number:
        clean_cr=re.sub(r'[\s\-_]+','',payload.cr_number).strip()
        if db.scalar(select(Organization.id).where(Organization.is_supplier.is_(True),Organization.is_active.is_(True),or_(Organization.cr_number==payload.cr_number,Organization.cr_number==clean_cr))):
            raise HTTPException(409,'A supplier organization with this Commercial Registration already exists. Please search and claim it instead.')
    org=Organization(**payload.model_dump(),name_normalized=payload.name.strip().casefold(),source='registered',pending_approval_since=datetime.now(UTC))
    db.add(org);db.flush()
    db.add(Member(user_id=user.id,organization_id=org.id,role='owner'))
    user.onboarding_completed=True
    user.last_org_id=org.id
    if org.is_supplier and not org.is_buyer:
        user.last_workspace_role='supplier'
        if not user.preferred_role:user.preferred_role='supplier'
    elif org.is_buyer and not org.is_supplier:
        user.last_workspace_role='buyer'
        if not user.preferred_role:user.preferred_role='buyer'
    elif not user.last_workspace_role:
        user.last_workspace_role=user.preferred_role or 'buyer'
    from sqlalchemy import update as sql_update
    db.execute(
        sql_update(User)
        .where(User.id==user.id)
        .values(
            onboarding_completed=True,
            last_org_id=org.id,
            last_workspace_role=user.last_workspace_role,
            preferred_role=user.preferred_role,
        )
    )
    audit(db,user,'organization.created',org.id,org.id)
    db.commit();db.refresh(org)
    return record(org)

@router.get('',response_model=list[OrganizationOut])
def mine(company_role:str|None=None,search:ListSearch=Depends(),user:User=Depends(current_user),db:Session=Depends(get_db)):
    statement=select(Organization)
    if not user.is_admin:statement=statement.join(Member,Member.organization_id==Organization.id).where(Member.user_id==user.id)
    if company_role is not None:
        if company_role not in {'buyer','supplier'}:raise HTTPException(422,'Invalid company role')
        statement=statement.where(Organization.is_supplier.is_(True) if company_role=='supplier' else Organization.is_buyer.is_(True))
    objs=db.scalars(search.apply(statement,Organization.name,Organization.city,Organization.cr_number,order=(Organization.name,Organization.id))).all()
    return business_records(db,objs)

@router.post('/admin/suppliers',status_code=201,response_model=OrganizationOut)
def create_supplier(payload:AdminSupplierCreate,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    normalized=normalize_company_name(payload.name)
    # The endpoint below is advisory, but creation is guarded by the same
    # deterministic check so clients cannot bypass duplicate protection.
    candidates = []
    for existing in db.scalars(select(Organization).where(Organization.is_supplier.is_(True), Organization.is_active.is_(True))).all():
        score, signals = match_organization(existing, payload)
        if is_candidate(score, signals):
            candidates.append((existing, score, signals))
    if candidates and not (payload.separate_legal_entity and payload.override_reason and (payload.cr_number or payload.vat_number)):
        existing, score, signals = max(candidates, key=lambda item: (item[1], item[0].created_at, item[0].id))
        raise HTTPException(409, {'code':'supplier_duplicate_candidate', 'message':'An existing supplier may match this company.',
            'supplier': _duplicate_supplier_summary(db, existing, score, signals)})
    org=Organization(name=payload.name.strip(),name_normalized=normalized,country=payload.country,address=payload.address,
                     description=payload.description,cr_number=payload.cr_number,vat_number=payload.vat_number,city=payload.city,website=payload.website,
                     is_buyer=False,is_supplier=True,source='admin_created',verified_status='verified',profile_status='draft' if payload.draft else 'incomplete')
    for key in ('business_email','business_phone','contact_name','designation'):
        value=getattr(payload,key,None)
        if isinstance(value,str) and value.strip(): setattr(org,key,value.strip())
    if org.business_email:
        try: norm_email(org.business_email)
        except ValueError as exc: raise HTTPException(422,'Enter a valid business email') from exc
    db.add(org)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, 'A supplier with these company details already exists') from exc
    contact_inputs=list(payload.contacts)
    if not contact_inputs and (payload.contact_name or payload.email or payload.phone):
        contact_inputs=[{'name':payload.contact_name,'email':payload.email,'phone':payload.phone}]
    seen_primary=False
    for index,contact_payload in enumerate(contact_inputs):
        item=contact_payload.model_dump() if hasattr(contact_payload,'model_dump') else dict(contact_payload)
        if not any(item.get(key) for key in ('name','email','phone')):continue
        _,_,contact_ids,_=import_contact_row(db,org.id,item.get('name'),item.get('email'),item.get('phone'),org.country or 'SA',f'admin-create:{admin.id}:{index}',return_ids=True)
        for contact_id in contact_ids:
            contact=db.get(Contact,contact_id)
            contact.role=(item.get('designation') or '').strip() or None
            contact.is_primary=bool(item.get('is_primary') and not seen_primary)
            seen_primary|=contact.is_primary
            category_ids=list(dict.fromkeys(item.get('category_ids') or []))
            requested_material_ids=sorted(set(item.get('material_ids') or []))
            requested_materials=db.scalars(select(Material).where(Material.id.in_(requested_material_ids),Material.active.is_(True))).all() if requested_material_ids else []
            if len(requested_materials)!=len(requested_material_ids) or (requested_materials and not category_ids):
                raise HTTPException(422,'Assigned materials must be active and have an assigned category')
            if any(not any(category_id in {material.category_id,material.main_category_id,material.subcategory_id} for category_id in category_ids) for material in requested_materials):
                raise HTTPException(422,'Every assigned material must belong to one of the contact categories')
            for category_id in category_ids:
                category=db.scalar(select(Category).where(Category.id==category_id,Category.active.is_(True)))
                if not category:raise HTTPException(422,'A contact category is not active or does not exist')
                capability=db.scalar(select(Capability).where(Capability.org_id==org.id,Capability.category_id==category.id,
                    func.lower(func.trim(Capability.city))==(org.city or '').casefold()).with_for_update())
                if capability is None:
                    capability=Capability(org_id=org.id,category_id=category.id,city=org.city or '',material_ids=[],trade_keywords='',
                        confirmed=True,accepts_rfqs=True,eligibility_status='enabled',mapping_source='admin')
                    db.add(capability);db.flush()
                materials=[m for m in requested_materials if category.id in {m.category_id,m.main_category_id,m.subcategory_id}]
                capability.material_ids=sorted(set([*(capability.material_ids or []),*[m.id for m in materials]]))
                relation=db.scalar(select(ContactCapability.id).where(ContactCapability.contact_id==contact.id,ContactCapability.capability_id==capability.id))
                if not relation:db.add(ContactCapability(contact_id=contact.id,capability_id=capability.id,is_primary=contact.is_primary))
    verification=Verification(org_id=org.id,cr_number=org.cr_number,status='approved',reviewer_id=admin.id,
        reviewer_notes='Automatically verified when created by an authenticated administrator.',reviewed_at=__import__('datetime').datetime.now(__import__('datetime').UTC))
    db.add(verification);db.flush()
    audit(db,admin,'supplier.created_by_admin',org.id,org.id)
    if payload.separate_legal_entity:
        audit(db,admin,'supplier.separate_legal_entity_override',org.id,org.id,reason=payload.override_reason,
              unique_identifiers={'cr_number':payload.cr_number,'vat_number':payload.vat_number})
    audit(db,admin,'supplier.automatically_verified',org.id,verification.id,source='admin_created')
    audit(db,admin,'supplier.contacts_and_categories_created',org.id,org.id,contacts=len(contact_inputs))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, 'A supplier with these company details already exists') from exc
    db.refresh(org)
    return record(org)

def _duplicate_supplier_summary(db, org, score: int, signals: list[str]) -> dict:
    return {'id':org.id, 'company_name':org.name, 'city':org.city, 'country':org.country,
        'cr_number':org.cr_number, 'vat_number':org.vat_number, 'verification_status':org.verified_status,
        'products_count':db.scalar(select(func.count(SupplierProduct.id)).where(SupplierProduct.org_id==org.id)) or 0,
        'capabilities_count':db.scalar(select(func.count(Capability.id)).where(Capability.org_id==org.id)) or 0,
        'contacts_count':db.scalar(select(func.count(Contact.id)).where(Contact.org_id==org.id, Contact.deleted_at.is_(None), Contact.merged_into_contact_id.is_(None))) or 0,
        'confidence_score':score, 'match_signals':signals}

@router.post('/admin/suppliers/duplicate-check')
def duplicate_supplier_check(payload: AdminSupplierCreate, admin: User = Depends(admin_user), db: Session = Depends(get_db)):
    """Return deterministic candidates without creating a draft or changing state."""
    results=[]
    for org in db.scalars(select(Organization).where(Organization.is_supplier.is_(True), Organization.is_active.is_(True))).all():
        score, signals = match_organization(org, payload)
        if is_candidate(score, signals): results.append(_duplicate_supplier_summary(db, org, score, signals))
    results.sort(key=lambda item: (-item['confidence_score'], item['company_name'] or '', item['id']))
    return {'matches':results, 'can_create_separate':True if not results else False}

@router.post('/admin/suppliers/{org_id}/finish-draft')
def finish_supplier_draft(org_id:str,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    """Finish the admin creation wizard: the supplier becomes eligible for future RFQ matching.

    Does not rematch existing RFQs; the supplier is evaluated by the next RFQ matching run.
    """
    org=_supplier_org(db,org_id)
    was_draft=org.profile_status=='draft'
    _refresh_supplier_profile_status(org,db,finish_draft=True)
    audit(db,admin,'supplier.draft_finished',org_id,org_id,was_draft=was_draft,profile_status=org.profile_status)
    db.commit()
    return {'saved':True,'profile_status':org.profile_status,'was_draft':was_draft}

@router.get('/claims/mine',response_model=list[ClaimDetailsOut])
def my_claims(user:User=Depends(current_user),db:Session=Depends(get_db)):
    """Return only the authenticated claimant's records; grants no organization access."""
    items=db.scalars(select(CompanyClaim).where(CompanyClaim.claimant_id==user.id).order_by(CompanyClaim.created_at.desc())).all()
    return serialize_claim_details(db,items,include_claimant=False,include_org_cr=False)

@router.get('/claimable/search',response_model=list[ClaimableSupplierMatch])
def search_claimable(
    q:str=Query(default='',max_length=200),
    cr_number:str=Query(default='',max_length=80),
    limit:int=Query(default=20,ge=1,le=50),
    user:User=Depends(current_user),
    db:Session=Depends(get_db),
):
    """Search existing supplier organizations using safe public company details only."""
    return search_claimable_suppliers(db,user,q=q,cr_number=cr_number,limit=limit)

@router.get('/claimable/suppliers',response_model=list[ClaimableSupplierMatch])
def claimable_suppliers(
    q:str=Query(default='',max_length=200),
    cr_number:str=Query(default='',max_length=80),
    user:User=Depends(current_user),
    db:Session=Depends(get_db),
):
    claimed=select(Member.id).where(Member.organization_id==Organization.id)
    query=select(Organization).where(
        Organization.is_supplier.is_(True),
        Organization.is_active.is_(True),
        Organization.source.in_(['admin_created','imported']),
        ~claimed.exists(),
    )
    if q.strip():
        term='%'+q.strip()[:100]+'%'
        query=query.where(or_(Organization.name.ilike(term),Organization.trading_name.ilike(term)))
    if cr_number.strip():
        query=query.where(Organization.cr_number==cr_number.strip())
    return [
        {
            'id': org.id,
            'name': org.name,
            'trading_name': org.trading_name,
            'city': org.city,
            'region': org.region,
            'verified_status': org.verified_status,
            'has_owner': False,
            'match_reasons': [],
        }
        for org in db.scalars(query.order_by(Organization.name).limit(200)).all()
    ]

@router.get('/{org_id}',response_model=OrganizationOut)
def details(org_id:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    org_member(db,user,org_id)
    obj=db.get(Organization,org_id)
    if not obj:raise HTTPException(404,'Organization not found')
    return business_records(db,[obj])[0]

@router.patch('/{org_id}',response_model=OrganizationOut)
def update(org_id:str,payload:OrgUpdate,user:User=Depends(current_user),db:Session=Depends(get_db)):
    org_member(db,user,org_id,{'owner','manager'})
    org=db.get(Organization,org_id)
    if not org: raise HTTPException(404,'Organization not found')
    missing=missing_profile_columns(db)
    if any(value is not None and key in missing for key,value in payload.model_dump(exclude_unset=True).items()):
        raise HTTPException(503,'Saving extended company details requires the pending supplier profile database migration. No changes were saved.')
    for key,value in payload.model_dump(exclude_unset=True).items():
        if key in missing:continue
        if value is not None or key in {'trading_name','company_type','description','contact_name','designation','business_email','business_phone','country','region','address','vat_number','website'}: setattr(org,key,value)
    if payload.name:org.name_normalized=payload.name.strip().casefold()
    if org.source=='imported' and org.verified_status!='verified':
        org.profile_status='complete' if (not org.name.startswith('[Imported supplier placeholder:') and
            all((org.business_email,org.business_phone,org.city,org.address,org.contact_name))) else 'incomplete'
    audit(db,user,'organization.updated',org_id,org_id)
    db.commit();return record(org)


@router.post('/{org_id}/logo',response_model=OrganizationOut)
def upload_logo(org_id:str,request:Request,file:UploadFile=File(...),user:User=Depends(current_user),db:Session=Depends(get_db)):
    import io
    from datetime import UTC, datetime
    from hashlib import sha256
    from app.rate_limit import enforce_rate_limit
    from app.storage import (
        ALLOWED_IMAGE_TYPES,
        StorageUnavailable,
        StorageValidationError,
        build_object_key,
        cleanup_object_best_effort,
        optimize_image_variant,
        safe_filename,
        upload_file as r2_upload,
        validate_file_content,
    )

    if not user.is_admin:
        org_member(db,user,org_id,{'owner','manager'})
    target_org=db.get(Organization,org_id)
    if not target_org:
        raise HTTPException(404,'Organization not found')
    enforce_rate_limit(request,scope='api-r2-upload',identity=user.id,limit=10,window_seconds=60)
    settings=get_settings()
    if settings.is_production and not settings.r2_enabled:
        raise HTTPException(503,'Logo storage is not configured')
    max_bytes=min(5_000_000,settings.r2_max_image_bytes)
    raw=file.file.read(max_bytes+1)
    try:
        validate_file_content(file.filename,file.content_type,raw,ALLOWED_IMAGE_TYPES,max_bytes)
        optimized,out_ct,out_ext=optimize_image_variant(raw,max_dim=600,square_crop=False)
    except StorageValidationError as exc:
        raise HTTPException(exc.status_code,exc.message) from exc

    from uuid import uuid4
    prefix=f'suppliers/{org_id}/branding/logo' if target_org.is_supplier else f'organizations/{org_id}/branding/logo'
    key=f'{prefix}/{uuid4()}{out_ext}'
    safe_name=safe_filename(file.filename,out_ext)
    stored=StoredFile(
        bucket_type='public',object_key=key,original_filename=safe_name,safe_filename=safe_name,
        content_type=out_ct,file_extension=out_ext,size_bytes=len(optimized),visibility='public',
        purpose='organization_logo',status='pending_upload',owner_user_id=user.id,
        uploaded_by_user_id=user.id,organization_id=org_id,entity_type='organization',entity_id=org_id,
    )
    uploaded_to_r2=False
    local_target:Path|None=None
    if settings.r2_enabled:
        try:
            meta=r2_upload('public',key,io.BytesIO(optimized),out_ct,cache_control='public, max-age=31536000, immutable',max_bytes=max_bytes)
            stored.size_bytes=meta['size_bytes'];stored.etag=meta['etag'];stored.checksum_sha256=meta['checksum_sha256']
            uploaded_to_r2=True
        except StorageUnavailable as exc:
            raise HTTPException(503,'File storage is temporarily unavailable') from exc
    else:
        root=(Path(settings.upload_dir).resolve()/'public').resolve()
        local_target=(root/key).resolve()
        local_target.parent.mkdir(parents=True,exist_ok=True)
        local_target.write_bytes(optimized)
        stored.checksum_sha256=sha256(optimized).hexdigest()

    old_file:StoredFile|None=None
    try:
        org=db.scalar(select(Organization).where(Organization.id==org_id).with_for_update())
        if not org:raise HTTPException(404,'Organization not found')
        old_file=db.get(StoredFile,org.logo_file_id) if org.logo_file_id else None
        stored.status='available'
        db.add(stored);db.flush()
        org.logo_file_id=stored.id
        if old_file and old_file.deleted_at is None:
            old_file.status='deleted';old_file.deleted_at=datetime.now(UTC)
        audit(db,user,'organization.logo_updated',org_id,org_id,file_id=stored.id)
        db.commit()
    except Exception:
        db.rollback()
        if uploaded_to_r2:cleanup_object_best_effort('public',key)
        if local_target and local_target.exists():local_target.unlink(missing_ok=True)
        raise

    if old_file and not db.scalar(select(Organization.id).where(Organization.logo_file_id==old_file.id,Organization.id!=org.id).limit(1)):
        if settings.r2_enabled:cleanup_object_best_effort('public',old_file.object_key)
        else:
            old_local=(Path(settings.upload_dir).resolve()/'public'/old_file.object_key).resolve()
            if old_local.is_file():old_local.unlink(missing_ok=True)
    return record(org)


@router.delete('/{org_id}/logo',response_model=OrganizationOut)
def delete_logo(org_id:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from datetime import UTC, datetime
    from app.storage import cleanup_object_best_effort

    if not user.is_admin:
        org_member(db,user,org_id,{'owner','manager'})
    target_org=db.get(Organization,org_id)
    if not target_org:
        raise HTTPException(404,'Organization not found')
    org=db.scalar(select(Organization).where(Organization.id==org_id).with_for_update())
    if not org:raise HTTPException(404,'Organization not found')
    old_file=db.get(StoredFile,org.logo_file_id) if org.logo_file_id else None
    org.logo_file_id=None
    if old_file and old_file.deleted_at is None:
        old_file.status='deleted';old_file.deleted_at=datetime.now(UTC)
    audit(db,user,'organization.logo_removed',org_id,org_id)
    db.commit()
    if old_file and not db.scalar(select(Organization.id).where(Organization.logo_file_id==old_file.id,Organization.id!=org.id).limit(1)):
        if get_settings().r2_enabled:cleanup_object_best_effort('public',old_file.object_key)
        else:
            old_local=(Path(get_settings().upload_dir).resolve()/'public'/old_file.object_key).resolve()
            if old_local.is_file():old_local.unlink(missing_ok=True)
    return record(org)

@router.post('/{org_id}/verification',response_model=VerificationOut)
def request_verification(org_id:str,payload:VerifyCreate,user:User=Depends(current_user),db:Session=Depends(get_db)):
    org_member(db,user,org_id,{'owner','manager'})
    org=db.get(Organization,org_id)
    if not org:raise HTTPException(404,'Organization not found')
    if org.verified_status=='verified':raise HTTPException(409,'Already verified')
    if db.scalar(select(Verification.id).where(Verification.org_id==org_id,Verification.status=='pending')):
        raise HTTPException(409,'A verification request is already pending')
    if payload.document_key:
        if get_settings().r2_enabled:
            stored=db.scalar(select(StoredFile).where(StoredFile.id==payload.document_key,
                StoredFile.purpose=='verification_document',StoredFile.organization_id==org_id,
                StoredFile.owner_user_id==user.id,StoredFile.status=='available',StoredFile.deleted_at.is_(None)))
            if not stored:raise HTTPException(422,'Document must be uploaded for this organization')
        elif not payload.document_key.startswith(org_id+'/') or '/' in payload.document_key[len(org_id)+1:] or not os.path.isfile(os.path.join(get_settings().upload_dir,payload.document_key)):
            raise HTTPException(422,'Document must be uploaded for this organization')
    ver=Verification(org_id=org_id,cr_number=payload.cr_number,document_key=payload.document_key)
    org.verified_status='pending';db.add(ver);audit(db,user,'verification.requested',org_id)
    db.commit();return record(ver)

@router.get('/{org_id}/verification',response_model=list[VerificationOut])
def verification_history(org_id:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    org_member(db,user,org_id)
    return [record(v) for v in db.scalars(select(Verification).where(Verification.org_id==org_id).order_by(Verification.created_at.desc())).all()]

@router.post('/{org_id}/documents')
def upload_document(org_id:str,file:UploadFile=File(...),user:User=Depends(current_user),db:Session=Depends(get_db)):
    from app.storage import ALLOWED_IMAGE_TYPES, StorageValidationError, cleanup_object_best_effort, safe_filename, validate_file_content
    org_member(db,user,org_id,{'owner','manager'})
    settings=get_settings()
    allowed={**ALLOWED_IMAGE_TYPES,'.pdf':('application/pdf',)}
    content=file.file.read(settings.max_upload_bytes+1)
    try:
        suffix,ct=validate_file_content(file.filename,file.content_type,content,allowed,settings.max_upload_bytes)
    except StorageValidationError as exc:
        raise HTTPException(exc.status_code,exc.message) from exc
    if settings.r2_enabled:
        from hashlib import sha256
        from app.storage import StorageUnavailable,upload_file as r2_upload
        safe_name=safe_filename(file.filename,suffix)
        stored=StoredFile(bucket_type='private',object_key=f'private/verification/{org_id}/{uuid.uuid4()}{suffix}',
            original_filename=safe_name,safe_filename=safe_name,
            content_type=ct,file_extension=suffix,size_bytes=len(content),visibility='private',
            purpose='verification_document',status='available',owner_user_id=user.id,uploaded_by_user_id=user.id,
            organization_id=org_id,entity_type='organization',entity_id=org_id,checksum_sha256=sha256(content).hexdigest())
        db.add(stored)
        uploaded=False
        try:
            meta=r2_upload('private',stored.object_key,__import__('io').BytesIO(content),ct,
                max_bytes=settings.r2_max_document_bytes)
            uploaded=True
            stored.size_bytes=meta['size_bytes'];stored.etag=meta['etag']
            audit(db,user,'verification.document_uploaded',org_id,file_id=stored.id)
            db.commit()
        except StorageUnavailable as exc:
            db.rollback();raise HTTPException(503,'File storage is temporarily unavailable') from exc
        except Exception:
            db.rollback()
            if uploaded:cleanup_object_best_effort('private',stored.object_key)
            raise
        return {'document_key':stored.id,'scan_status':'not_scanned'}
    if settings.is_production: raise HTTPException(503,'Production document storage is not configured')
    os.makedirs(get_settings().upload_dir,exist_ok=True)
    key=f'{org_id}/{uuid.uuid4().hex}'
    os.makedirs(os.path.join(get_settings().upload_dir,org_id),exist_ok=True)
    with open(os.path.join(get_settings().upload_dir,key),'xb') as f:f.write(content)
    audit(db,user,'verification.document_uploaded',org_id,document_key=key)
    db.commit()
    return {'document_key':key,'scan_status':'not_scanned_development_only'}


@router.get('/{org_id}/documents')
def list_documents(org_id:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    if not user.is_admin:
        org_member(db,user,org_id,{'owner','manager'})
    target_org=db.get(Organization,org_id)
    if not target_org:
        raise HTTPException(404,'Organization not found')
    files=db.scalars(select(StoredFile).where(
        StoredFile.organization_id==org_id,
        StoredFile.purpose.in_(['verification_document','claim_document']),
        StoredFile.status=='available',
        StoredFile.deleted_at.is_(None),
    ).order_by(StoredFile.created_at.desc())).all()
    return [{'id':f.id,'filename':f.safe_filename,'content_type':f.content_type,'size_bytes':f.size_bytes,'purpose':f.purpose,'created_at':f.created_at} for f in files]


@router.get('/{org_id}/documents/{file_id}')
def download_org_document(org_id:str,file_id:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    if not user.is_admin:
        org_member(db,user,org_id,{'owner','manager'})
    target_org=db.get(Organization,org_id)
    if not target_org:
        raise HTTPException(404,'Organization not found')
    stored=db.scalar(select(StoredFile).where(
        StoredFile.id==file_id,
        StoredFile.organization_id==org_id,
        StoredFile.purpose.in_(['verification_document','claim_document']),
        StoredFile.status=='available',
        StoredFile.deleted_at.is_(None),
    ))
    if not stored:raise HTTPException(404,'Document not found')
    from app.storage import StorageUnavailable,generate_download_url
    try:url=generate_download_url('private',stored.object_key,stored.safe_filename,stored.content_type)
    except StorageUnavailable as exc:raise HTTPException(503,'File storage is temporarily unavailable') from exc
    audit(db,user,'verification.document_download_authorized',org_id,stored.id)
    db.commit()
    return RedirectResponse(url,status_code=307,headers={'Cache-Control':'private, no-store','X-Robots-Tag':'noindex, nofollow'})

@router.get('/admin/review/verification/{verification_id}/document-url')
def verification_document_url(verification_id:str,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    item=db.get(Verification,verification_id)
    if not item or not item.document_key:raise HTTPException(404,'Verification document not found')
    settings=get_settings()
    if settings.r2_enabled:
        stored=db.scalar(select(StoredFile).where(StoredFile.id==item.document_key,
            StoredFile.purpose=='verification_document',StoredFile.organization_id==item.org_id,
            StoredFile.status=='available',StoredFile.deleted_at.is_(None)))
        if stored:
            from app.storage import StorageUnavailable,generate_download_url
            try:url=generate_download_url('private',stored.object_key,stored.safe_filename,stored.content_type)
            except StorageUnavailable as exc:raise HTTPException(503,'File storage is temporarily unavailable') from exc
            audit(db,admin,'verification.document_download_authorized',item.org_id,item.id)
            db.commit()
            return RedirectResponse(url,status_code=307,headers={'Cache-Control':'private, no-store'})
    # Existing local evidence remains available to admins while old records are retained.
    key=item.document_key
    if not key.startswith(item.org_id+'/') or '/' in key[len(item.org_id)+1:]:
        raise HTTPException(404,'Verification document not found')
    root=Path(settings.upload_dir).resolve()
    target=(root/key).resolve()
    if root not in target.parents or not target.is_file():
        raise HTTPException(404,'Verification document not found')
    audit(db,admin,'verification.document_download_authorized',item.org_id,item.id)
    db.commit()
    return FileResponse(target,filename=target.name,media_type='application/octet-stream',
        headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})

@router.post('/{org_id}/claims/documents')
def upload_claim_document(org_id:str,file:UploadFile=File(...),user:User=Depends(current_user),db:Session=Depends(get_db)):
    if not user.phone_verified:
        raise HTTPException(403,'Mobile verification is required before uploading claim documents')
    org=db.get(Organization,org_id)
    if not org or not org.is_active or not org.is_supplier:
        raise HTTPException(404,'Claimable supplier organization not found')
    if db.scalar(select(Member.id).where(Member.organization_id==org_id,Member.user_id==user.id)):
        raise HTTPException(409,'Already a member of this organization')
    if file.content_type not in {'application/pdf','image/jpeg','image/png'}:
        raise HTTPException(415,'Unsupported document type')
    content=file.file.read(get_settings().max_upload_bytes+1)
    if len(content)>get_settings().max_upload_bytes:raise HTTPException(413,'Document too large')
    signatures={'application/pdf':content.startswith(b'%PDF'), 'image/jpeg':content.startswith(b'\xff\xd8\xff'), 'image/png':content.startswith(b'\x89PNG\r\n\x1a\n')}
    if not signatures[file.content_type]:raise HTTPException(422,'File content does not match declared type')
    settings=get_settings()
    if settings.r2_enabled:
        from hashlib import sha256
        from pathlib import PurePath
        from app.storage import StorageUnavailable,upload_file as r2_upload
        suffix=PurePath((file.filename or '').replace('\\','/')).suffix.lower()
        if suffix not in {'.pdf','.png','.jpg','.jpeg'}:raise HTTPException(415,'Unsupported document type')
        stored=StoredFile(bucket_type='private',object_key=f'private/claims/{org_id}/{user.id}/{uuid.uuid4()}',
            original_filename=PurePath((file.filename or 'document').replace('\\','/')).name[:200],
            safe_filename=PurePath((file.filename or 'document').replace('\\','/')).name[:200],
            content_type=file.content_type,file_extension=suffix,size_bytes=len(content),visibility='private',
            purpose='claim_document',status='available',owner_user_id=user.id,uploaded_by_user_id=user.id,
            organization_id=org_id,entity_type='organization_claim',entity_id=org_id,checksum_sha256=sha256(content).hexdigest())
        db.add(stored)
        try:
            meta=r2_upload('private',stored.object_key,__import__('io').BytesIO(content),file.content_type,
                max_bytes=settings.r2_max_document_bytes)
            stored.size_bytes=meta['size_bytes'];stored.etag=meta['etag']
            audit(db,user,'organization.claim_document_uploaded',org_id,file_id=stored.id)
            db.commit()
        except StorageUnavailable as exc:
            db.rollback();raise HTTPException(503,'File storage is temporarily unavailable') from exc
        return {'document_key':stored.id,'scan_status':'not_scanned'}
    if settings.is_production: raise HTTPException(503,'Production document storage is not configured')
    key=f'claims/{org_id}/{user.id}/{uuid.uuid4().hex}'
    target_dir=os.path.join(settings.upload_dir,'claims',org_id,user.id)
    os.makedirs(target_dir,exist_ok=True)
    with open(os.path.join(settings.upload_dir,key),'xb') as f:f.write(content)
    audit(db,user,'organization.claim_document_uploaded',org_id,document_key=key)
    db.commit()
    return {'document_key':key,'scan_status':'not_scanned_development_only'}

@router.post('/{org_id}/claims',response_model=ClaimOut)
def claim(org_id:str,payload:ClaimCreate,user:User=Depends(current_user),db:Session=Depends(get_db)):
    if not user.phone_verified:
        raise HTTPException(403,'Mobile verification is required before claiming a supplier')
    org=db.get(Organization,org_id)
    if not org or not org.is_active or not org.is_supplier:
        raise HTTPException(404,'Claimable organization not found')
    if db.scalar(select(Member.id).where(Member.organization_id==org_id,Member.user_id==user.id)):
        raise HTTPException(409,'Already a member of this organization')
    existing=db.scalar(select(CompanyClaim).where(CompanyClaim.org_id==org_id,CompanyClaim.claimant_id==user.id,CompanyClaim.status=='pending'))
    if existing:raise HTTPException(409,'Claim already pending')

    if payload.document_key:
        if get_settings().r2_enabled:
            stored=db.scalar(select(StoredFile).where(
                StoredFile.id==payload.document_key,
                StoredFile.purpose=='claim_document',
                StoredFile.organization_id==org_id,
                StoredFile.owner_user_id==user.id,
                StoredFile.status=='available',
                StoredFile.deleted_at.is_(None),
            ))
            if not stored:raise HTTPException(422,'Claim document must be uploaded for this organization')
        else:
            expected_prefix=f'claims/{org_id}/{user.id}/'
            if not payload.document_key.startswith(expected_prefix) or '/' in payload.document_key[len(expected_prefix):] or not os.path.isfile(os.path.join(get_settings().upload_dir,payload.document_key)):
                raise HTTPException(422,'Claim document must be uploaded for this organization')

    owner_ids=db.scalars(select(Member.user_id).where(Member.organization_id==org_id,Member.role=='owner')).all()
    has_existing_owner=len(owner_ids)>0
    signals=detect_claim_match_signals(db,user,org,cr_number=payload.cr_number)
    matched_by=','.join(signals) if signals else 'manual'

    c=CompanyClaim(
        org_id=org_id,
        claimant_id=user.id,
        evidence=payload.evidence.strip(),
        document_key=payload.document_key,
        matched_by=matched_by,
        requested_cr_number=payload.cr_number.strip() if payload.cr_number else None,
        assigned_role='manager' if has_existing_owner else 'owner',
        has_existing_owner=has_existing_owner,
    )
    db.add(c)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409,'Claim already pending') from exc

    if has_existing_owner:
        for owner_id in owner_ids:
            db.add(Notification(
                recipient_user_id=owner_id,
                event='organization.competing_claim_received',
                message=f'A new ownership/access claim was submitted for {org.name} and requires owner or administrator review.'[:500],
                channel='in_app',
                status='sent',
            ))

    audit(db,user,'organization.claim_requested',org_id,c.id,matched_by=matched_by,has_existing_owner=has_existing_owner)
    db.commit();db.refresh(c)
    return record(c)

@router.get('/admin/claims',response_model=list[ClaimDetailsOut])
def admin_list_claims(status:str=Query(default='pending',pattern='^(pending|approved|rejected|all)$'),admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    query=select(CompanyClaim).order_by(CompanyClaim.created_at.desc())
    if status!='all':
        query=query.where(CompanyClaim.status==status)
    items=db.scalars(query.limit(200)).all()
    return serialize_claim_details(db,items,include_claimant=True,include_org_cr=True)

@router.get('/{org_id}/claims',response_model=list[ClaimDetailsOut])
def org_claims(org_id:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    """Allow an existing organization owner to view claims submitted for their company."""
    org_member(db,user,org_id,{'owner'})
    items=db.scalars(select(CompanyClaim).where(CompanyClaim.org_id==org_id).order_by(CompanyClaim.created_at.desc())).all()
    return serialize_claim_details(db,items,include_claimant=True,include_org_cr=True)

@router.post('/{org_id}/claims/{claim_id}/decision',response_model=ClaimOut)
def owner_claim_decision(org_id:str,claim_id:str,payload:Decision,user:User=Depends(current_user),db:Session=Depends(get_db)):
    """Allow an existing organization owner to approve or reject a claim for their own company."""
    org_member(db,user,org_id,{'owner'})
    item=decide_claim(
        db,
        user,
        claim_id,
        approve=payload.approve,
        notes=payload.notes,
        assigned_role=payload.assigned_role,
        require_org_id=org_id,
    )
    return record(item)

@router.get('/admin/review/queue',response_model=ReviewQueue)
def review_queue(admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    verifications=[record(x) for x in db.scalars(select(Verification).where(Verification.status=='pending')).all()]
    pending_claims=db.scalars(select(CompanyClaim).where(CompanyClaim.status=='pending').order_by(CompanyClaim.created_at.desc())).all()
    return {'verifications':verifications,'claims':serialize_claim_details(db,pending_claims,include_claimant=True,include_org_cr=True)}

@router.get('/admin/review/claim/{claim_id}/document-url')
def claim_document_url(claim_id:str,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    item=db.get(CompanyClaim,claim_id)
    if not item or not item.document_key:raise HTTPException(404,'Claim document not found')
    settings=get_settings()
    if settings.r2_enabled:
        stored=db.scalar(select(StoredFile).where(
            StoredFile.id==item.document_key,
            StoredFile.purpose=='claim_document',
            StoredFile.organization_id==item.org_id,
            StoredFile.status=='available',
            StoredFile.deleted_at.is_(None),
        ))
        if stored:
            from app.storage import StorageUnavailable,generate_download_url
            try:url=generate_download_url('private',stored.object_key,stored.safe_filename,stored.content_type)
            except StorageUnavailable as exc:raise HTTPException(503,'File storage is temporarily unavailable') from exc
            audit(db,admin,'organization.claim_document_download_authorized',item.org_id,item.id)
            db.commit()
            return RedirectResponse(url,status_code=307,headers={'Cache-Control':'private, no-store'})
    key=item.document_key
    expected_prefix=f'claims/{item.org_id}/{item.claimant_id}/'
    if not key.startswith(expected_prefix) or '/' in key[len(expected_prefix):]:
        raise HTTPException(404,'Claim document not found')
    root=Path(settings.upload_dir).resolve()
    target=(root/key).resolve()
    if root not in target.parents or not target.is_file():
        raise HTTPException(404,'Claim document not found')
    audit(db,admin,'organization.claim_document_download_authorized',item.org_id,item.id)
    db.commit()
    return FileResponse(target,filename=target.name,media_type='application/octet-stream',
        headers={'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})

@router.post('/admin/review/verification/{verification_id}',response_model=VerificationOut)
def verification_decision(verification_id:str,payload:Decision,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    item=db.get(Verification,verification_id)
    if not item or item.status!='pending':raise HTTPException(404,'Pending verification not found')
    if payload.approve and item.document_key:
        raise HTTPException(409,'Document scanner integration required before approving uploaded evidence')
    if payload.approve and db.scalar(select(Organization.id).where(
        Organization.id!=item.org_id,
        Organization.cr_number==item.cr_number,
        Organization.verified_status=='verified',
    )):
        raise HTTPException(409,'A verified company already uses this CR')
    # Without documents, verification is still a manual attestation recorded by the admin.
    item.status='approved' if payload.approve else 'rejected';item.reviewer_id=admin.id;item.reviewer_notes=payload.notes;item.reviewed_at=__import__('datetime').datetime.now(__import__('datetime').UTC)
    org=db.get(Organization,item.org_id)
    org.verified_status='verified' if payload.approve else 'rejected'
    org.cr_number=item.cr_number
    db.add(Outbox(
        event='company.verification_updated',
        payload={'org_id':org.id,'status':org.verified_status},
        dedupe_key=f'company-verification:{item.id}',
    ))
    audit(db,admin,'verification.decision',org.id,item.id,approved=payload.approve)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409,'A verified company already uses this CR') from exc
    return record(item)

@router.post('/admin/review/claim/{claim_id}',response_model=ClaimOut)
def claim_decision(claim_id:str,payload:Decision,admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    item=decide_claim(
        db,
        admin,
        claim_id,
        approve=payload.approve,
        notes=payload.notes,
        assigned_role=payload.assigned_role,
    )
    return record(item)

from pydantic import BaseModel
class MemberAdd(BaseModel):
    phone:str
    phone_country:str|None=None
    role:str='viewer'

@router.get('/{org_id}/members',response_model=list[MemberOut])
def list_members(org_id:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    org_member(db,user,org_id)
    return [record(m) for m in db.scalars(select(Member).where(Member.organization_id==org_id)).all()]

@router.post('/{org_id}/members',response_model=MemberOut)
def add_existing_verified_member(org_id:str,payload:MemberAdd,user:User=Depends(current_user),db:Session=Depends(get_db)):
    org_member(db,user,org_id,{'owner','manager'})
    if payload.role not in {'buyer','supplier','viewer'}:raise HTTPException(422,'Invalid invited role')
    from app.modules.auth.router import norm_phone
    canonical=norm_phone(payload.phone,payload.phone_country)
    candidate=db.scalar(select(User).where(User.phone_e164==canonical,User.phone_verified==True))
    if not candidate:raise HTTPException(404,'Verified user not found')
    if db.scalar(select(Member.id).where(Member.user_id==candidate.id,Member.organization_id==org_id)):
        raise HTTPException(409,'Already a member')
    # Direct add is a simplified pilot operation; require verified invitations/consent in production.
    if get_settings().is_production:raise HTTPException(503,'Member-invitation acceptance workflow required for production')
    m=Member(user_id=candidate.id,organization_id=org_id,role=payload.role)
    db.add(m);db.flush();audit(db,user,'organization.member_added',org_id,m.id);db.commit()
    return record(m)

@router.get('/admin/directory/unclaimed',response_model=list[OrganizationOut])
def unclaimed_companies(q:str='',admin:User=Depends(admin_user),db:Session=Depends(get_db)):
    query=select(Organization).where(Organization.source=='imported',Organization.verified_status=='unverified')
    if q:query=query.where(Organization.name.ilike('%'+q[:100]+'%'))
    return [record(o) for o in db.scalars(query.limit(100)).all()]


class FavoriteSupplierOut(BaseModel):
    supplier_org_id:str
    name:str
    # Null when the supplier is no longer listed in the public directory (inactive,
    # unverified, suspended): the public profile would return 404, so no link is shown.
    profile_url:str|None=None


class FavoriteStateOut(BaseModel):
    supplier_org_id:str
    favorite:bool


@router.get('/{org_id}/favorites',response_model=list[FavoriteSupplierOut])
def favorites(org_id:str,limit:int=Query(25,ge=1,le=100),offset:int=Query(0,ge=0),user:User=Depends(current_user),db:Session=Depends(get_db)):
    from app.models import FavoriteSupplier
    org_member(db,user,org_id,{'owner','manager','buyer'})
    return [{'supplier_org_id':favorite.supplier_org_id,'name':company.name,
             'profile_url':f'/suppliers/{company.id}' if company.is_supplier and company.is_active and company.verified_status=='verified' else None}
            for favorite,company in db.execute(
        select(FavoriteSupplier,Organization).join(Organization,Organization.id==FavoriteSupplier.supplier_org_id)
        .where(FavoriteSupplier.buyer_org_id==org_id).order_by(Organization.name,FavoriteSupplier.id).limit(limit).offset(offset)).all()]


@router.put('/{org_id}/favorites/{supplier_id}',response_model=FavoriteStateOut)
def favorite(org_id:str,supplier_id:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from app.models import FavoriteSupplier
    org_member(db,user,org_id,{'owner','manager','buyer'})
    buyer=db.scalar(select(Organization).where(Organization.id==org_id).with_for_update())
    company=db.get(Organization,supplier_id)
    if not buyer or not buyer.is_buyer:raise HTTPException(422,'Select a buyer organization')
    if not company or not company.is_supplier or not company.is_active or company.verified_status!='verified' or company.id==org_id:
        raise HTTPException(422,'Select an active verified supplier')
    if not db.scalar(select(FavoriteSupplier.id).where(FavoriteSupplier.buyer_org_id==org_id,FavoriteSupplier.supplier_org_id==supplier_id)):
        db.add(FavoriteSupplier(buyer_org_id=org_id,supplier_org_id=supplier_id));audit(db,user,'supplier.favorited',org_id,supplier_id)
    db.commit();return {'supplier_org_id':supplier_id,'favorite':True}


@router.delete('/{org_id}/favorites/{supplier_id}',response_model=FavoriteStateOut)
def unfavorite(org_id:str,supplier_id:str,user:User=Depends(current_user),db:Session=Depends(get_db)):
    from app.models import FavoriteSupplier
    org_member(db,user,org_id,{'owner','manager','buyer'})
    db.scalar(select(Organization.id).where(Organization.id==org_id).with_for_update())
    favorite=db.scalar(select(FavoriteSupplier).where(FavoriteSupplier.buyer_org_id==org_id,FavoriteSupplier.supplier_org_id==supplier_id))
    if favorite:db.delete(favorite);audit(db,user,'supplier.unfavorited',org_id,supplier_id)
    db.commit();return {'supplier_org_id':supplier_id,'favorite':False}
