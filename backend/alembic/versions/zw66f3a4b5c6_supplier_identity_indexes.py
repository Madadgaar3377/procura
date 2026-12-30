"""Indexes for deterministic supplier identity lookup."""
from alembic import op
import sqlalchemy as sa

revision = 'zw66f3a4b5c6'
down_revision = 'zv65f2a3b4c5'
branch_labels = None
depends_on = None

def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    indexes = {x['name'] for x in inspector.get_indexes('organizations')}
    if 'ix_organizations_supplier_cr_lookup' not in indexes:
        op.create_index('ix_organizations_supplier_cr_lookup', 'organizations', ['is_supplier', 'cr_number'])
    if 'ix_organizations_supplier_vat_lookup' not in indexes:
        op.create_index('ix_organizations_supplier_vat_lookup', 'organizations', ['is_supplier', 'vat_number'])
    if 'ix_organizations_supplier_name_country_lookup' not in indexes:
        op.create_index('ix_organizations_supplier_name_country_lookup', 'organizations', ['is_supplier', 'name_normalized', 'country'])

def downgrade():
    op.drop_index('ix_organizations_supplier_name_country_lookup', table_name='organizations')
    op.drop_index('ix_organizations_supplier_vat_lookup', table_name='organizations')
    op.drop_index('ix_organizations_supplier_cr_lookup', table_name='organizations')
