"""Baseline: an empty starting point for the schema history.

It creates no tables. Its purpose is to prove the migration toolchain end to end
(async driver, settings-sourced URL, upgrade and downgrade) before the first real
tables arrive in step 2.1. Applying it creates only Alembic's `alembic_version`
bookkeeping table.

Revision ID: 0001
Revises:
Create Date: 2026-12-20
"""

from collections.abc import Sequence

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
