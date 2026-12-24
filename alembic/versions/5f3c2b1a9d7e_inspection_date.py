"""inspection_date

Revision ID: 5f3c2b1a9d7e
Revises: 88ae6ab33f13
Create Date: 2026-12-24 10:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5f3c2b1a9d7e'
down_revision: Union[str, Sequence[str], None] = '88ae6ab33f13'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'inspections',
        sa.Column(
            'inspection_date',
            sa.Date(),
            server_default=sa.text('CURRENT_DATE'),
            nullable=False,
        ),
    )
    op.execute(
        "UPDATE inspections "
        "SET inspection_date = "
        "((COALESCE(completed_at, started_at) AT TIME ZONE 'Europe/Moscow')::date)"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('inspections', 'inspection_date')
