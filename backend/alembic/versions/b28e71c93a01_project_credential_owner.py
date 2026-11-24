"""project credential_owner_id

Revision ID: b28e71c93a01
Revises: a17c50410796
Create Date: 2026-11-23 14:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b28e71c93a01"
down_revision: Union[str, None] = "a17c50410796"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("credential_owner_id", sa.String(), nullable=True))
    # Backfill existing projects to whichever admin already exists, so a
    # project created before this migration doesn't silently fall back to
    # the legacy global/bootstrap credential -- if there's exactly one
    # admin (the common case for an existing single-admin install), assign
    # it directly; with zero or multiple admins there's no unambiguous
    # choice, so leave it NULL (get_settings(None) still works, just
    # un-scoped) rather than guessing wrong.
    conn = op.get_bind()
    admins = conn.execute(sa.text("SELECT id FROM users WHERE is_admin = 1")).fetchall()
    if len(admins) == 1:
        conn.execute(
            sa.text("UPDATE projects SET credential_owner_id = :admin_id WHERE credential_owner_id IS NULL"),
            {"admin_id": admins[0][0]},
        )


def downgrade() -> None:
    op.drop_column("projects", "credential_owner_id")
