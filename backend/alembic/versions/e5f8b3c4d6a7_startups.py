"""startups: young Indian startups found in YC's directory and in funding news

Revision ID: e5f8b3c4d6a7
Revises: d4e7a1b2c3f5
Create Date: 2026-11-11 16:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e5f8b3c4d6a7"
down_revision: Union[str, None] = "d4e7a1b2c3f5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "startups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("normalized_name", sa.String(255), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id", ondelete="SET NULL"), nullable=True),
        sa.Column("website", sa.String(512)),
        sa.Column("logo_url", sa.String(512)),
        sa.Column("one_liner", sa.String(500)),
        sa.Column("description", sa.Text()),
        sa.Column("city", sa.String(100)),
        sa.Column("sector", sa.String(100)),
        sa.Column("tags", sa.JSON(), nullable=False),
        sa.Column("team_size", sa.Integer()),
        sa.Column("stage", sa.String(50)),
        sa.Column("batch", sa.String(50)),
        sa.Column("founded_year", sa.Integer()),
        sa.Column("is_hiring", sa.Boolean()),
        sa.Column("funding_round", sa.String(50)),
        sa.Column("funding_amount", sa.String(50)),
        sa.Column("funding_date", sa.DateTime(timezone=True)),
        sa.Column("news_title", sa.String(500)),
        sa.Column("news_url", sa.String(1024)),
        sa.Column("profile_url", sa.String(1024)),
        sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("careers_url", sa.String(512)),
        sa.Column("careers_checked_at", sa.DateTime(timezone=True)),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_startups_normalized_name", "startups", ["normalized_name"], unique=True)
    op.create_index("ix_startups_company_id", "startups", ["company_id"])
    op.create_index("ix_startups_city", "startups", ["city"])
    op.create_index("ix_startups_first_seen_at", "startups", ["first_seen_at"])


def downgrade() -> None:
    op.drop_table("startups")
