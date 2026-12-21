"""Encrypted provider keys and the credential audit trail (step 4.2, ADR-006).

- provider_connections gains the EncryptedCredential columns, all NOT NULL.
  No code path has ever written a connection (they were metadata-only until
  now), so the table is expected to be empty. If it isn't, ADD COLUMN ... NOT
  NULL fails and the migration stops, rather than inventing key material or
  deleting user rows.
- credential_audit_events is append-only: a trigger rejects UPDATE. DELETE stays
  possible so that deleting a user cascades.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    for column in ("ciphertext", "nonce", "wrapped_data_key"):
        op.add_column("provider_connections", sa.Column(column, sa.LargeBinary(), nullable=False))
    op.add_column("provider_connections", sa.Column("key_version", sa.Integer(), nullable=False))
    op.create_check_constraint(
        op.f("ck_provider_connections_nonce_length"),
        "provider_connections",
        "octet_length(nonce) = 12",
    )
    op.create_check_constraint(
        op.f("ck_provider_connections_ciphertext_length"),
        "provider_connections",
        "octet_length(ciphertext) > 16",
    )
    op.create_check_constraint(
        op.f("ck_provider_connections_wrapped_data_key_present"),
        "provider_connections",
        "octet_length(wrapped_data_key) > 0",
    )
    op.create_check_constraint(
        op.f("ck_provider_connections_key_version_positive"),
        "provider_connections",
        "key_version >= 1",
    )

    op.create_table(
        "credential_audit_events",
        sa.Column("id", sa.Uuid(), server_default=sa.text("uuidv7()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("key_hint", sa.String(length=16), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "provider IN ('openai', 'anthropic', 'google', 'mock')",
            name=op.f("ck_credential_audit_events_provider_valid"),
        ),
        sa.CheckConstraint(
            "action IN ('connected', 'replaced', 'validation_failed', 'disconnected')",
            name=op.f("ck_credential_audit_events_action_valid"),
        ),
        sa.CheckConstraint(
            "error_code ~ '^[a-z_]{1,64}$'",
            name=op.f("ck_credential_audit_events_error_code_format"),
        ),
        sa.CheckConstraint(
            "(action = 'validation_failed') = (error_code IS NOT NULL)",
            name=op.f("ck_credential_audit_events_error_code_only_on_failure"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_credential_audit_events_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_credential_audit_events")),
    )
    op.create_index(
        "ix_credential_audit_events_user_id_occurred_at",
        "credential_audit_events",
        ["user_id", "occurred_at"],
    )
    op.execute(
        """
        CREATE FUNCTION credential_audit_events_append_only() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'credential_audit_events is append-only'
                USING ERRCODE = 'restrict_violation';
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER credential_audit_events_no_update
        BEFORE UPDATE ON credential_audit_events
        FOR EACH ROW EXECUTE FUNCTION credential_audit_events_append_only()
        """
    )


def downgrade() -> None:
    op.drop_table("credential_audit_events")  # drops its trigger too
    op.execute("DROP FUNCTION credential_audit_events_append_only()")
    for name in (
        "key_version_positive",
        "wrapped_data_key_present",
        "ciphertext_length",
        "nonce_length",
    ):
        op.drop_constraint(
            op.f(f"ck_provider_connections_{name}"), "provider_connections", type_="check"
        )
    for column in ("key_version", "wrapped_data_key", "nonce", "ciphertext"):
        op.drop_column("provider_connections", column)
