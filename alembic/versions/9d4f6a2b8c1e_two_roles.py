"""two roles: owner and worker

Revision ID: 9d4f6a2b8c1e
Revises: 7a1d3c9e2b4f
Create Date: 2026-12-24 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '9d4f6a2b8c1e'
down_revision: Union[str, Sequence[str], None] = '7a1d3c9e2b4f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("UPDATE users SET role = 'owner' WHERE role = 'inspector'")
    op.drop_constraint(op.f('ck_users_role'), 'users', type_='check')
    op.create_check_constraint(
        op.f('ck_users_role'),
        'users',
        "role IN ('owner', 'worker')",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f('ck_users_role'), 'users', type_='check')
    op.create_check_constraint(
        op.f('ck_users_role'),
        'users',
        "role IN ('owner', 'inspector', 'worker')",
    )
