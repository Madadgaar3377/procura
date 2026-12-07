"""Public document authenticity verification.

Adds document_verifications (one row per officially issued RFQ/quotation revision with a
random public code), document_fingerprints (append-only SHA-256 of exact issued PDFs) and
document_verification_events (lifecycle activity). Purely additive: no existing table or
row is modified. Historical documents are registered separately by the idempotent
`python -m app.cli backfill-document-verifications` command.

Revision ID: zu64e1f2a3b4
Revises: zt63d0e1f2a3
"""
from alembic import op
import sqlalchemy as sa

revision = 'zu64e1f2a3b4'
down_revision = 'zt63d0e1f2a3'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'document_verifications',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True)),
        sa.Column('verification_code', sa.String(32), nullable=False),
        sa.Column('document_type', sa.String(30), nullable=False),
        sa.Column('document_id', sa.String(36), nullable=False),
        sa.Column('public_reference', sa.String(80), nullable=False),
        sa.Column('revision', sa.Integer(), nullable=False),
        sa.Column('source_revision', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('content_digest', sa.String(64), nullable=False),
        sa.Column('document_sha256', sa.String(64), nullable=True),
        sa.Column('issuer_org_id', sa.String(36), sa.ForeignKey('organizations.id'), nullable=True),
        sa.Column('issued_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('status', sa.String(20), nullable=False, server_default='valid'),
        sa.Column('superseded_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('superseded_by_id', sa.String(36), nullable=True),
        sa.Column('revoked_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('revoked_by_user_id', sa.String(36), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('revocation_reason', sa.String(500), nullable=True),
        sa.Column('backfilled', sa.Boolean(), nullable=False, server_default=sa.text('false')),
        sa.Column('verification_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('last_verified_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('integrity_check_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('last_integrity_check_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False, server_default=sa.text('CURRENT_TIMESTAMP')),
        sa.UniqueConstraint('verification_code', name='uq_document_verifications_code'),
        sa.UniqueConstraint('document_type', 'document_id', 'revision', name='uq_document_verifications_revision'),
        sa.CheckConstraint("status IN ('valid', 'superseded', 'revoked')", name='ck_document_verifications_status'),
        sa.CheckConstraint("document_type IN ('rfq', 'quotation')", name='ck_document_verifications_type'),
    )
    op.create_index('uq_document_verifications_valid', 'document_verifications', ['document_type', 'document_id'], unique=True,
                    sqlite_where=sa.text("status = 'valid'"), postgresql_where=sa.text("status = 'valid'"))
    op.create_index('ix_document_verifications_status_created', 'document_verifications', ['status', 'created_at'])
    op.create_index('ix_document_verifications_public_reference', 'document_verifications', ['public_reference'])
    op.create_index('ix_document_verifications_issuer_org_id', 'document_verifications', ['issuer_org_id'])

    op.create_table(
        'document_fingerprints',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True)),
        sa.Column('verification_id', sa.String(36), sa.ForeignKey('document_verifications.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('sha256', sa.String(64), nullable=False),
        sa.Column('variant', sa.String(60), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=False),
        sa.UniqueConstraint('verification_id', 'sha256', name='uq_document_fingerprints_hash'),
    )
    op.create_index('ix_document_fingerprints_sha256', 'document_fingerprints', ['sha256'])
    op.create_index('ix_document_fingerprints_verification_id', 'document_fingerprints', ['verification_id'])

    op.create_table(
        'document_verification_events',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True)),
        sa.Column('verification_id', sa.String(36), sa.ForeignKey('document_verifications.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('event', sa.String(40), nullable=False),
        sa.Column('actor_user_id', sa.String(36), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('detail', sa.JSON(), nullable=True),
    )
    op.create_index('ix_document_verification_events_record', 'document_verification_events', ['verification_id', 'created_at'])


def downgrade() -> None:
    op.drop_index('ix_document_verification_events_record', table_name='document_verification_events')
    op.drop_table('document_verification_events')
    op.drop_index('ix_document_fingerprints_verification_id', table_name='document_fingerprints')
    op.drop_index('ix_document_fingerprints_sha256', table_name='document_fingerprints')
    op.drop_table('document_fingerprints')
    for name in ('ix_document_verifications_issuer_org_id', 'ix_document_verifications_public_reference',
                 'ix_document_verifications_status_created', 'uq_document_verifications_valid'):
        op.drop_index(name, table_name='document_verifications')
    op.drop_table('document_verifications')
