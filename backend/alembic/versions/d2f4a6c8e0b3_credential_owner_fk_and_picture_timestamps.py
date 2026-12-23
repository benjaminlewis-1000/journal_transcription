"""projects.credential_owner_id gets its foreign key to users.id, and
page_pictures' timestamps become required, as models.py has always said

Revision ID: d2f4a6c8e0b3
Revises: c9e1a3b5d7f2
Create Date: 2026-12-22 20:00:00.000000

b28e71c93a01 added credential_owner_id with a plain ADD COLUMN, which in
SQLite can't carry a foreign key, so the live table never had one (audit F;
`alembic check` reported it). f6c8e0a2b4d7 made page_pictures.created_at
and updated_at nullable, though the model always fills both. SQLite can
add either rule only by rebuilding the table (batch mode: a new table with
the rule, the rows copied in, then swapped for the old one).

Dropping the old projects table during the rebuild is only safe with
foreign keys off: with them on, SQLite empties a table before dropping it,
and every notebook and member row points at a project. Alembic's own
connection (alembic/env.py) leaves them off, as SQLite does by default;
the app's turns them on (app/db.py).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd2f4a6c8e0b3'
down_revision: Union[str, None] = 'c9e1a3b5d7f2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

FK_NAME = 'fk_projects_credential_owner_id_users'


def upgrade() -> None:
    conn = op.get_bind()
    if conn.execute(sa.text('PRAGMA foreign_keys')).scalar():
        raise RuntimeError(
            'This migration rebuilds the projects table, which needs foreign keys '
            'off (SQLite would empty the table first). Run it through alembic, '
            'whose connection leaves them off.'
        )
    # A project whose credential owner isn't a user can't get the rule.
    # Never happened (nothing deletes users), but an old backup being
    # restored is migrated too, so say which and stop, before changing
    # anything. Clearing it isn't a fix: NULL means "predates the column"
    # and lets every admin in.
    orphans = conn.execute(sa.text(
        'SELECT p.id, p.name, p.credential_owner_id FROM projects p '
        'LEFT JOIN users u ON u.id = p.credential_owner_id '
        'WHERE p.credential_owner_id IS NOT NULL AND u.id IS NULL'
    )).fetchall()
    if orphans:
        listed = '; '.join(f'{name!r} ({pid}) has {owner!r}' for pid, name, owner in orphans)
        raise RuntimeError(
            f"These projects' credential owner isn't a user in this database: {listed}. "
            "Set each one's credential_owner_id to the users.id of the admin whose "
            "credentials it uses, then migrate again. Don't set it to NULL: that means "
            "'predates this column' and lets every admin in."
        )
    # Rows written through models.py always have both. Fill any that don't
    # (a hand-written row) so copying them into the rebuilt table works.
    conn.execute(sa.text(
        'UPDATE page_pictures SET created_at = COALESCE(updated_at, CURRENT_TIMESTAMP) '
        'WHERE created_at IS NULL'
    ))
    conn.execute(sa.text('UPDATE page_pictures SET updated_at = created_at WHERE updated_at IS NULL'))

    with op.batch_alter_table('projects', schema=None) as batch_op:
        batch_op.create_foreign_key(FK_NAME, 'users', ['credential_owner_id'], ['id'])
    with op.batch_alter_table('page_pictures', schema=None) as batch_op:
        batch_op.alter_column('created_at', existing_type=sa.DateTime(), nullable=False)
        batch_op.alter_column('updated_at', existing_type=sa.DateTime(), nullable=False)


def downgrade() -> None:
    with op.batch_alter_table('page_pictures', schema=None) as batch_op:
        batch_op.alter_column('updated_at', existing_type=sa.DateTime(), nullable=True)
        batch_op.alter_column('created_at', existing_type=sa.DateTime(), nullable=True)
    with op.batch_alter_table('projects', schema=None) as batch_op:
        batch_op.drop_constraint(FK_NAME, type_='foreignkey')
