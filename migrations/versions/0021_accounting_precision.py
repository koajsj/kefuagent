"""Fit validated multi-step usage and single-step cost overruns without clipping."""

import sqlalchemy as sa
from alembic import op

revision = "0021_accounting_precision"
down_revision = "0020_conversation_idempotency"
branch_labels = None
depends_on = None


def upgrade():
    # Group the type changes so PostgreSQL can rewrite the table in one pass.
    op.execute(
        "ALTER TABLE model_calls "
        "ALTER COLUMN input_tokens TYPE BIGINT, "
        "ALTER COLUMN output_tokens TYPE BIGINT, "
        "ALTER COLUMN reserved_tokens TYPE BIGINT"
    )
    op.alter_column(
        "cost_reservations",
        "charged",
        existing_type=sa.Numeric(24, 12),
        type_=sa.Numeric(25, 12),
    )


def downgrade():
    raise RuntimeError("Narrowing accounting fields requires a separately reviewed rollback")
