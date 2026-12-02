"""job alerts inbox: alerts are stored in-app (is_read), email is optional

Revision ID: d4e7a1b2c3f5
Revises: c3d9e8f1a2b4
Create Date: 2026-11-10 20:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4e7a1b2c3f5"
down_revision: Union[str, None] = "c3d9e8f1a2b4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("job_alert_emails") as b:
        b.add_column(sa.Column("is_read", sa.Boolean(), nullable=False, server_default=sa.false()))
        b.alter_column("recipient_email", existing_type=sa.String(320), nullable=True)
        b.alter_column("status", existing_type=sa.String(20), server_default="stored")
    op.create_index("ix_job_alert_emails_user_unread", "job_alert_emails", ["user_id", "is_read"])


def downgrade() -> None:
    op.drop_index("ix_job_alert_emails_user_unread", table_name="job_alert_emails")
    with op.batch_alter_table("job_alert_emails") as b:
        b.alter_column("status", existing_type=sa.String(20), server_default="sending")
        b.alter_column("recipient_email", existing_type=sa.String(320), nullable=False)
        b.drop_column("is_read")
