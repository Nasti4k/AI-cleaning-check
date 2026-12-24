"""period_days

Revision ID: 7a1d3c9e2b4f
Revises: 5f3c2b1a9d7e
Create Date: 2026-12-24 11:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7a1d3c9e2b4f'
down_revision: Union[str, Sequence[str], None] = '5f3c2b1a9d7e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'inspections',
        sa.Column(
            'period_days',
            sa.Integer(),
            server_default=sa.text('7'),
            nullable=False,
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('inspections', 'period_days')
