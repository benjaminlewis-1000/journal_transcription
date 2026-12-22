"""page_pictures (boxes drawn on a page's picture, shown alongside its
text) and entries.pictures (where stitch puts each one in an entry's text)

Revision ID: f6c8e0a2b4d7
Revises: e5b7d9f1a3c5
Create Date: 2026-12-21 16:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'f6c8e0a2b4d7'
down_revision: Union[str, None] = 'e5b7d9f1a3c5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'page_pictures',
        sa.Column('id', sa.String(), nullable=False),
        sa.Column('page_id', sa.String(), nullable=False),
        sa.Column('x0', sa.Integer(), nullable=False),
        sa.Column('y0', sa.Integer(), nullable=False),
        sa.Column('x1', sa.Integer(), nullable=False),
        sa.Column('y1', sa.Integer(), nullable=False),
        sa.Column('created_by', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.Column('updated_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['page_id'], ['pages.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['created_by'], ['users.id']),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(op.f('ix_page_pictures_page_id'), 'page_pictures', ['page_id'], unique=False)
    with op.batch_alter_table('entries', schema=None) as batch_op:
        batch_op.add_column(sa.Column('pictures', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('entries', schema=None) as batch_op:
        batch_op.drop_column('pictures')
    op.drop_index(op.f('ix_page_pictures_page_id'), table_name='page_pictures')
    op.drop_table('page_pictures')
