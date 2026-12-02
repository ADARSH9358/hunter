"""job alerts: job_alert_emails, alerted_jobs

Revision ID: c3d9e8f1a2b4
Revises: b7e1c2d4f9a0
Create Date: 2026-11-10 18:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c3d9e8f1a2b4"
down_revision: Union[str, None] = "b7e1c2d4f9a0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def upgrade() -> None:
    op.create_table(
        "job_alert_emails",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("session_id", sa.Integer(), sa.ForeignKey("search_sessions.id", ondelete="SET NULL")),
        sa.Column("recipient_email", sa.String(320), nullable=False),
        sa.Column("channel", sa.String(10)),
        sa.Column("sender_email", sa.String(320)),
        sa.Column("subject", sa.String(300), nullable=False, server_default=""),
        sa.Column("job_ids", JSONType, nullable=False),
        sa.Column("job_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("status", sa.String(20), nullable=False, server_default="sending"),
        sa.Column("message_id", sa.String(200)),
        sa.Column("error_message", sa.String(1000)),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_job_alert_emails_user_id", "job_alert_emails", ["user_id"])
    op.create_index("ix_job_alert_emails_user_created", "job_alert_emails", ["user_id", "created_at"])

    op.create_table(
        "alerted_jobs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("job_id", sa.Integer(), sa.ForeignKey("jobs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("alert_id", sa.Integer(), sa.ForeignKey("job_alert_emails.id", ondelete="CASCADE")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "job_id", name="uq_alerted_user_job"),
    )
    op.create_index("ix_alerted_jobs_user_id", "alerted_jobs", ["user_id"])
    op.create_index("ix_alerted_jobs_alert_id", "alerted_jobs", ["alert_id"])


def downgrade() -> None:
    op.drop_index("ix_alerted_jobs_alert_id", table_name="alerted_jobs")
    op.drop_index("ix_alerted_jobs_user_id", table_name="alerted_jobs")
    op.drop_table("alerted_jobs")
    op.drop_index("ix_job_alert_emails_user_created", table_name="job_alert_emails")
    op.drop_index("ix_job_alert_emails_user_id", table_name="job_alert_emails")
    op.drop_table("job_alert_emails")
