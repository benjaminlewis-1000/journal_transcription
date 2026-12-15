"""add page review lease (leased_by, leased_at)

Revision ID: c4d6e8f0a2b4
Revises: b3c5d7e9f1a2
Create Date: 2026-12-15 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c4d6e8f0a2b4'
down_revision: Union[str, None] = 'b3c5d7e9f1a2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('pages', schema=None) as batch_op:
        batch_op.add_column(sa.Column('leased_by', sa.String(), nullable=True))
        batch_op.add_column(sa.Column('leased_at', sa.DateTime(), nullable=True))
        batch_op.create_foreign_key('fk_pages_leased_by_users', 'users', ['leased_by'], ['id'])


def downgrade() -> None:
    with op.batch_alter_table('pages', schema=None) as batch_op:
        batch_op.drop_constraint('fk_pages_leased_by_users', type_='foreignkey')
        batch_op.drop_column('leased_at')
        batch_op.drop_column('leased_by')
