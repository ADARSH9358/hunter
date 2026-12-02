"""hiring feed: live LinkedIn hiring posts in India, author contact status, fetch runs

Revision ID: f6a9c4d5e7b8
Revises: e5f8b3c4d6a7
Create Date: 2026-11-12 12:00:00.000000

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f6a9c4d5e7b8"
down_revision: Union[str, None] = "e5f8b3c4d6a7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "hiring_posts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("post_key", sa.String(255), nullable=False),
        sa.Column("post_url", sa.String(1024), nullable=False),
        sa.Column("author_key", sa.String(512), nullable=False),
        sa.Column("author_name", sa.String(255)),
        sa.Column("author_headline", sa.String(500)),
        sa.Column("author_url", sa.String(1024)),
        sa.Column("author_avatar", sa.String(1024)),
        sa.Column("author_type", sa.String(20)),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("company", sa.String(255)),
        sa.Column("location", sa.String(100)),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("emails", sa.JSON(), nullable=False),
        sa.Column("links", sa.JSON(), nullable=False),
        sa.Column("query", sa.String(255)),
        sa.Column("posted_at", sa.DateTime(timezone=True)),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "post_key", name="uq_hiring_post_user_key"),
    )
    op.create_index("ix_hiring_posts_user_id", "hiring_posts", ["user_id"])
    op.create_index("ix_hiring_posts_author_key", "hiring_posts", ["author_key"])
    op.create_index("ix_hiring_posts_posted_at", "hiring_posts", ["posted_at"])
    op.create_index("ix_hiring_posts_first_seen_at", "hiring_posts", ["first_seen_at"])
    op.create_table(
        "hiring_contacts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("author_key", sa.String(512), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_id", "author_key", name="uq_hiring_contact_user_author"),
    )
    op.create_index("ix_hiring_contacts_user_id", "hiring_contacts", ["user_id"])
    op.create_table(
        "hiring_feed_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("query", sa.String(255), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("fetched", sa.Integer(), nullable=False),
        sa.Column("kept", sa.Integer(), nullable=False),
        sa.Column("new_posts", sa.Integer(), nullable=False),
        sa.Column("error", sa.String(500)),
    )
    op.create_index("ix_hiring_feed_runs_user_id", "hiring_feed_runs", ["user_id"])
    op.create_index("ix_hiring_feed_runs_started_at", "hiring_feed_runs", ["started_at"])


def downgrade() -> None:
    op.drop_table("hiring_feed_runs")
    op.drop_table("hiring_contacts")
    op.drop_table("hiring_posts")
