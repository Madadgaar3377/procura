"""RFQ reopen tracking fields.

Adds reopened_at, reopened_by_user_id, reopen_reason, and reopen_count to rfqs
for administrator lifecycle management and audit traceability.

Revision ID: zv65f2a3b4c5
Revises: zu64e1f2a3b4
"""
from alembic import op
import sqlalchemy as sa

revision = 'zv65f2a3b4c5'
down_revision = 'zu64e1f2a3b4'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('rfqs', sa.Column('reopened_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('rfqs', sa.Column('reopened_by_user_id', sa.String(36), sa.ForeignKey('users.id'), nullable=True))
    op.add_column('rfqs', sa.Column('reopen_reason', sa.Text(), nullable=True))
    op.add_column('rfqs', sa.Column('reopen_count', sa.Integer(), nullable=False, server_default='0'))


def downgrade() -> None:
    op.drop_column('rfqs', 'reopen_count')
    op.drop_column('rfqs', 'reopen_reason')
    op.drop_column('rfqs', 'reopened_by_user_id')
    op.drop_column('rfqs', 'reopened_at')
