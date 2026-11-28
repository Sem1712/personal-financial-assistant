"""Add durable AI classification work and attempts.

Revision ID: 0009_ai_classification
Revises: 0008_outcome_explanations
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0009_ai_classification"
down_revision = "0008_outcome_explanations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_classification_work",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("occurrence_id", sa.BigInteger(), nullable=False),
        sa.Column("origin", sa.String(10), nullable=False),
        sa.Column("import_correlation_id", sa.Uuid()),
        sa.Column("request_id", sa.Uuid()),
        sa.Column("state", sa.String(14), nullable=False),
        sa.Column("current_attempt_id", sa.Uuid()),
        sa.Column("last_error_code", sa.String(64)),
        sa.CheckConstraint(
            "(origin = 'new_import' AND import_correlation_id IS NOT NULL AND request_id IS NULL) "
            "OR (origin = 'explicit' AND import_correlation_id IS NULL AND request_id IS NOT NULL)",
            name="ck_ai_work_origin",
        ),
        sa.CheckConstraint(
            "state IN ('awaiting_rules', 'ready', 'running', 'completed', 'failed')",
            name="ck_ai_work_state",
        ),
        sa.CheckConstraint(
            "last_error_code IS NULL OR last_error_code ~ '^[a-z][a-z0-9_]{0,63}$'",
            name="ck_ai_work_error",
        ),
        sa.ForeignKeyConstraint(
            ["occurrence_id"], ["transaction_occurrence.id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("occurrence_id", "request_id", name="uq_ai_work_request"),
        sa.UniqueConstraint("id", "occurrence_id", name="uq_ai_work_id_occurrence"),
    )
    op.create_index(
        "uq_ai_work_new_occurrence",
        "ai_classification_work",
        ["occurrence_id"],
        unique=True,
        postgresql_where=sa.text("origin = 'new_import'"),
    )
    op.create_index(
        "ix_ai_work_correlation", "ai_classification_work", ["import_correlation_id"]
    )
    op.create_table(
        "ai_classification_attempt",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("work_id", sa.Uuid(), nullable=False),
        sa.Column("occurrence_id", sa.BigInteger(), nullable=False),
        sa.Column("lease_token", sa.Uuid(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("disposition", sa.String(24)),
        sa.Column("confidence", sa.Numeric()),
        sa.Column("outcome", postgresql.JSONB(none_as_null=True)),
        sa.CheckConstraint(
            "disposition IS NULL OR disposition IN ('confirmed', 'provisional', "
            "'clarification_required', 'review_required', 'rejected', 'failed', 'not_eligible')",
            name="ck_ai_attempt_disposition",
        ),
        sa.CheckConstraint(
            "(disposition IS NULL AND finished_at IS NULL AND outcome IS NULL) OR "
            "(disposition IS NOT NULL AND finished_at IS NOT NULL AND outcome IS NOT NULL)",
            name="ck_ai_attempt_terminal",
        ),
        sa.CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 100 "
            "AND scale(confidence) <= 2)",
            name="ck_ai_attempt_confidence",
        ),
        sa.CheckConstraint(
            "outcome IS NULL OR jsonb_typeof(outcome) = 'object'",
            name="ck_ai_attempt_outcome",
        ),
        sa.ForeignKeyConstraint(
            ["work_id", "occurrence_id"],
            ["ai_classification_work.id", "ai_classification_work.occurrence_id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "work_id", name="uq_ai_attempt_id_work"),
    )
    op.create_index("ix_ai_attempt_work", "ai_classification_attempt", ["work_id"])
    op.create_foreign_key(
        "fk_ai_work_current_attempt",
        "ai_classification_work",
        "ai_classification_attempt",
        ["current_attempt_id", "id"],
        ["id", "work_id"],
        deferrable=True,
        initially="DEFERRED",
    )


def downgrade() -> None:
    connection = op.get_bind()
    if connection.execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM ai_classification_work) "
            "OR EXISTS (SELECT 1 FROM ai_classification_attempt)"
        )
    ).scalar_one():
        raise RuntimeError("Cannot downgrade while AI classification records exist")
    op.drop_constraint(
        "fk_ai_work_current_attempt", "ai_classification_work", type_="foreignkey"
    )
    op.drop_index("ix_ai_attempt_work", table_name="ai_classification_attempt")
    op.drop_table("ai_classification_attempt")
    op.drop_index("ix_ai_work_correlation", table_name="ai_classification_work")
    op.drop_index("uq_ai_work_new_occurrence", table_name="ai_classification_work")
    op.drop_table("ai_classification_work")
