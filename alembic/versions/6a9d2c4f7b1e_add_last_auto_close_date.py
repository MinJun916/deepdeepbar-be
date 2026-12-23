"""add last auto close date

Revision ID: 6a9d2c4f7b1e
Revises: b2e8f0a4d3c6
"""

import sqlalchemy as sa

from alembic import op

revision = "6a9d2c4f7b1e"
down_revision = "b2e8f0a4d3c6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "store_settings", sa.Column("last_auto_close_date", sa.Date(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("store_settings", "last_auto_close_date")
