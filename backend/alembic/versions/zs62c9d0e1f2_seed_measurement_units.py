"""Seed missing canonical units in the existing master without changing existing records.

Revision ID: zs62c9d0e1f2
Revises: zr61b8c9d0e1
"""
from datetime import datetime, timezone
from uuid import uuid4

from alembic import op
import sqlalchemy as sa

revision = 'zs62c9d0e1f2'
down_revision = 'zr61b8c9d0e1'
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    new_column = 'line_number' not in {column['name'] for column in sa.inspect(bind).get_columns('rfq_items')}
    if new_column:
        op.add_column('rfq_items', sa.Column('line_number', sa.Integer(), nullable=True))
    items = sa.table('rfq_items', sa.column('id', sa.String), sa.column('rfq_id', sa.String),
        sa.column('created_at', sa.DateTime(timezone=True)), sa.column('line_number', sa.Integer))
    if new_column:
        previous = None
        position = 0
        for rfq_id, item_id in bind.execute(sa.select(items.c.rfq_id, items.c.id)
                .order_by(items.c.rfq_id, items.c.created_at, items.c.id)):
            position = position + 1 if rfq_id == previous else 1
            previous = rfq_id
            bind.execute(items.update().where(items.c.id == item_id).values(line_number=position))
    units = sa.table('measurement_units', sa.column('id', sa.String), sa.column('code', sa.String),
        sa.column('name_en', sa.String), sa.column('active', sa.Boolean),
        sa.column('sort_order', sa.Integer), sa.column('created_at', sa.DateTime(timezone=True)))
    existing = set(bind.execute(sa.select(units.c.code)).scalars())
    # This is the existing canonical bootstrap set from app.modules.materials.service.
    # Existing unit IDs, labels, statuses, and technically distinct codes remain intact.
    defaults = {
        'PCS': 'Pieces', 'EA': 'Each', 'KG': 'Kilogram', 'G': 'Gram', 'M': 'Meter',
        'M2': 'Square meter', 'M3': 'Cubic meter', 'SET': 'Set', 'NO.': 'Number',
        'L': 'Liter', 'LTR': 'Liter', 'TON': 'Metric ton', 'MT': 'Metric ton',
        'BOX': 'Box', 'ROLL': 'Roll', 'BAG': 'Bag', 'PAIR': 'Pair', 'LOT': 'Lot',
        'DAY': 'Day', 'HR': 'Hour', 'FT': 'Foot', 'IN': 'Inch',
    }
    for code, name in defaults.items():
        if code not in existing:
            bind.execute(units.insert().values(id=str(uuid4()), code=code, name_en=name,
                active=True, sort_order=0, created_at=datetime.now(timezone.utc)))


def downgrade() -> None:
    # Preserve unit IDs and line positions. Downgrade intentionally leaves this
    # additive column intact because removing it would discard buyer line order.
    pass
