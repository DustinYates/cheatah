"""One sms_opt_ins row per (tenant_id, phone_number)

Revision ID: add_sms_opt_ins_unique_phone
Revises: add_lead_custom_tags
Create Date: 2026-12-01 22:50:00.000000

A drip and a follow-up opting in the same new lead ~50 ms apart each inserted a
row (check-then-insert race); every later lookup raised MultipleResultsFound,
crashing drip enrollment 985 and silently failing any STOP from those phones.

Already applied to production by hand on 2026-12-01 (prod's alembic_version,
'add_sms_templates', is not in this repo, so alembic can't be run there). Both
steps are idempotent, so running this anywhere is safe.
"""
from alembic import op


revision = "add_sms_opt_ins_unique_phone"
down_revision = "add_lead_custom_tags"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Remove exact duplicates only (same opt-in state), keeping the oldest row.
    # Conflicting duplicates are left in place so the index creation below fails
    # loudly: which state is true is a human decision, not a migration's.
    op.execute(
        """
        DELETE FROM sms_opt_ins newer USING sms_opt_ins older
        WHERE newer.tenant_id = older.tenant_id
          AND newer.phone_number = older.phone_number
          AND newer.id > older.id
          AND newer.is_opted_in = older.is_opted_in
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_sms_opt_ins_tenant_phone "
        "ON sms_opt_ins (tenant_id, phone_number)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_sms_opt_ins_tenant_phone")
