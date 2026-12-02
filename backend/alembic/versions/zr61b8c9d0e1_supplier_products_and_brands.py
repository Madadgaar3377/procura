"""Supplier products, brand registry and brand partners; derived capability keywords.

Additive only: no existing row is changed or deleted. Every object is created only when it is
missing so the migration is safe to re-run against a partially upgraded database.

Revision ID: zr61b8c9d0e1
Revises: zq60a7b8c9d0
"""
from alembic import op
import sqlalchemy as sa

revision = 'zr61b8c9d0e1'
down_revision = 'zq60a7b8c9d0'
branch_labels = None
depends_on = None


def _tables(bind) -> set[str]:
    return set(sa.inspect(bind).get_table_names())


def _has_column(bind, table: str, column: str) -> bool:
    return any(col['name'] == column for col in sa.inspect(bind).get_columns(table))


def _ts(name: str = 'created_at'):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.text('CURRENT_TIMESTAMP'))


def upgrade():
    bind = op.get_bind()
    is_pg = bind.dialect.name == 'postgresql'
    if is_pg:
        op.execute("SET LOCAL lock_timeout = '5s'")
    tables = _tables(bind)

    if not _has_column(bind, 'supplier_capabilities', 'auto_keywords'):
        op.add_column('supplier_capabilities', sa.Column('auto_keywords', sa.Text(), nullable=False, server_default=''))

    if 'brands' not in tables:
        op.create_table(
            'brands',
            sa.Column('id', sa.String(36), primary_key=True),
            _ts(),
            sa.Column('name', sa.String(150), nullable=False),
            sa.Column('normalized_name', sa.String(150), nullable=False),
            sa.Column('active', sa.Boolean(), nullable=False, server_default=sa.text('true')),
            sa.Column('created_by', sa.String(36), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
            _ts('updated_at'),
            sa.UniqueConstraint('normalized_name', name='uq_brand_normalized_name'),
        )
        op.create_index('ix_brands_normalized_name', 'brands', ['normalized_name'])

    if 'brand_aliases' not in tables:
        op.create_table(
            'brand_aliases',
            sa.Column('id', sa.String(36), primary_key=True),
            _ts(),
            sa.Column('brand_id', sa.String(36), sa.ForeignKey('brands.id', ondelete='CASCADE'), nullable=False),
            sa.Column('alias', sa.String(150), nullable=False),
            sa.Column('normalized_alias', sa.String(150), nullable=False),
            sa.UniqueConstraint('normalized_alias', name='uq_brand_alias_normalized'),
        )
        op.create_index('ix_brand_aliases_brand_id', 'brand_aliases', ['brand_id'])

    if 'supplier_brand_partners' not in tables:
        op.create_table(
            'supplier_brand_partners',
            sa.Column('id', sa.String(36), primary_key=True),
            _ts(),
            sa.Column('org_id', sa.String(36), sa.ForeignKey('organizations.id', ondelete='CASCADE'), nullable=False),
            sa.Column('brand_id', sa.String(36), sa.ForeignKey('brands.id', ondelete='CASCADE'), nullable=False),
            sa.Column('relationship_type', sa.String(30), nullable=False, server_default='brand_partner'),
            sa.Column('authorization_status', sa.String(20), nullable=False, server_default='unconfirmed'),
            sa.Column('authorization_confirmed_at', sa.DateTime(timezone=True), nullable=True),
            sa.Column('authorization_confirmed_by', sa.String(36), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
            sa.Column('notes', sa.Text(), nullable=False, server_default=''),
            sa.Column('source', sa.String(20), nullable=False, server_default='admin'),
            _ts('updated_at'),
            sa.UniqueConstraint('org_id', 'brand_id', name='uq_supplier_brand_partner'),
            sa.CheckConstraint("authorization_status IN ('unconfirmed','confirmed')", name='ck_brand_partner_authorization'),
        )
        op.create_index('ix_supplier_brand_partners_org_id', 'supplier_brand_partners', ['org_id'])
        op.create_index('ix_supplier_brand_partners_brand_org', 'supplier_brand_partners', ['brand_id', 'org_id'])

    if 'supplier_brand_categories' not in tables:
        op.create_table(
            'supplier_brand_categories',
            sa.Column('id', sa.String(36), primary_key=True),
            _ts(),
            sa.Column('partner_id', sa.String(36), sa.ForeignKey('supplier_brand_partners.id', ondelete='CASCADE'), nullable=False),
            sa.Column('category_id', sa.String(36), sa.ForeignKey('categories.id', ondelete='CASCADE'), nullable=False),
            sa.UniqueConstraint('partner_id', 'category_id', name='uq_supplier_brand_category'),
        )
        op.create_index('ix_supplier_brand_categories_partner_id', 'supplier_brand_categories', ['partner_id'])
        op.create_index('ix_supplier_brand_categories_category', 'supplier_brand_categories', ['category_id', 'partner_id'])

    if 'supplier_products' not in tables:
        op.create_table(
            'supplier_products',
            sa.Column('id', sa.String(36), primary_key=True),
            _ts(),
            sa.Column('org_id', sa.String(36), sa.ForeignKey('organizations.id', ondelete='CASCADE'), nullable=False),
            sa.Column('material_id', sa.String(36), sa.ForeignKey('materials.id'), nullable=False),
            sa.Column('category_id', sa.String(36), sa.ForeignKey('categories.id'), nullable=False),
            sa.Column('brand_id', sa.String(36), sa.ForeignKey('brands.id', ondelete='SET NULL'), nullable=True),
            sa.Column('brand_key', sa.String(36), nullable=False, server_default=''),
            sa.Column('model', sa.String(150), nullable=False, server_default=''),
            sa.Column('model_key', sa.String(150), nullable=False, server_default=''),
            sa.Column('unit', sa.String(30), nullable=False, server_default=''),
            sa.Column('specification', sa.Text(), nullable=False, server_default=''),
            sa.Column('keywords', sa.Text(), nullable=False, server_default=''),
            sa.Column('status', sa.String(20), nullable=False, server_default='active'),
            sa.Column('source', sa.String(20), nullable=False, server_default='material_master'),
            sa.Column('import_batch_id', sa.String(36), sa.ForeignKey('import_batches.id', ondelete='SET NULL'), nullable=True),
            sa.Column('created_by', sa.String(36), sa.ForeignKey('users.id', ondelete='SET NULL'), nullable=True),
            _ts('updated_at'),
            sa.UniqueConstraint('org_id', 'material_id', 'brand_key', 'model_key', name='uq_supplier_product_offering'),
            sa.CheckConstraint("status IN ('active','inactive')", name='ck_supplier_product_status'),
        )
        op.create_index('ix_supplier_products_org_category', 'supplier_products', ['org_id', 'category_id'])
        op.create_index('ix_supplier_products_org_status', 'supplier_products', ['org_id', 'status'])
        op.create_index('ix_supplier_products_material_org', 'supplier_products', ['material_id', 'org_id'])
        op.create_index('ix_supplier_products_brand', 'supplier_products', ['brand_id'])

    if is_pg:
        # Trigram lookups for brand search and duplicate detection (pg_trgm is already installed
        # by earlier search migrations; IF NOT EXISTS keeps this idempotent).
        op.execute('CREATE INDEX IF NOT EXISTS ix_brands_name_trgm ON brands USING gin (normalized_name gin_trgm_ops)')
        op.execute(
            'CREATE INDEX IF NOT EXISTS ix_capability_auto_keywords_trgm '
            "ON supplier_capabilities USING gin (auto_keywords gin_trgm_ops) WHERE auto_keywords <> ''"
        )
        op.execute(
            'CREATE INDEX IF NOT EXISTS ix_import_batches_supplier_products '
            "ON import_batches (status, created_at) WHERE kind = 'supplier_products'"
        )


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        op.execute('DROP INDEX IF EXISTS ix_import_batches_supplier_products')
        op.execute('DROP INDEX IF EXISTS ix_capability_auto_keywords_trgm')
        op.execute('DROP INDEX IF EXISTS ix_brands_name_trgm')
    tables = _tables(bind)
    for table in ('supplier_products', 'supplier_brand_categories', 'supplier_brand_partners', 'brand_aliases', 'brands'):
        if table in tables:
            op.drop_table(table)
    if _has_column(bind, 'supplier_capabilities', 'auto_keywords'):
        op.drop_column('supplier_capabilities', 'auto_keywords')
