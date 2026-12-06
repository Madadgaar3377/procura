"""Per RFQ line supplier match evidence.

rfq_item_matches records, for every RFQ line, which suppliers matched at which stage
(exact/fuzzy product, subcategory or main-category fallback) and on which product record.

Revision ID: zt63d0e1f2a3
Revises: zs62c9d0e1f2
"""
from alembic import op
import sqlalchemy as sa

revision = 'zt63d0e1f2a3'
down_revision = 'zs62c9d0e1f2'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'rfq_item_matches',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('created_at', sa.DateTime(timezone=True)),
        sa.Column('rfq_id', sa.String(36), sa.ForeignKey('rfqs.id', ondelete='CASCADE'), nullable=False),
        sa.Column('rfq_item_id', sa.String(36), sa.ForeignKey('rfq_items.id', ondelete='CASCADE'), nullable=False),
        sa.Column('supplier_org_id', sa.String(36), sa.ForeignKey('organizations.id', ondelete='CASCADE'), nullable=False),
        sa.Column('rfq_revision', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('stage', sa.Integer(), nullable=False),
        sa.Column('match_type', sa.String(20), nullable=False),
        sa.Column('evidence_source', sa.String(30), nullable=False),
        sa.Column('evidence_id', sa.String(64), nullable=True),
        sa.Column('evidence_text', sa.Text(), nullable=False, server_default=''),
        sa.Column('coverage', sa.Float(), nullable=True),
        sa.Column('rank_score', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('category_id', sa.String(36), nullable=True),
        sa.Column('signals', sa.JSON(), nullable=True),
        sa.UniqueConstraint('rfq_id', 'rfq_item_id', 'supplier_org_id', name='uq_rfq_item_match'),
    )
    op.create_index('ix_rfq_item_matches_rfq_supplier', 'rfq_item_matches', ['rfq_id', 'supplier_org_id'])
    op.create_index('ix_rfq_item_matches_rfq_type', 'rfq_item_matches', ['rfq_id', 'match_type'])


def downgrade() -> None:
    op.drop_index('ix_rfq_item_matches_rfq_type', table_name='rfq_item_matches')
    op.drop_index('ix_rfq_item_matches_rfq_supplier', table_name='rfq_item_matches')
    op.drop_table('rfq_item_matches')
