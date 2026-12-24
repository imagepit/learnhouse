"""Add study records, journals and their comments."""
import sqlalchemy as sa
from alembic import op

revision = "imagepit_study_journal"
down_revision = "imagepit_study_plan"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "imagepit_study_record",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("activity_uuid", sa.String(), nullable=False),
        sa.Column("section_id", sa.String(), nullable=False),
        sa.Column("study_date", sa.Date(), nullable=False),
        sa.Column("finished", sa.Boolean(), nullable=False),
        sa.Column("course_name", sa.String(), nullable=False),
        sa.Column("chapter_name", sa.String(), nullable=False),
        sa.Column("activity_name", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.UniqueConstraint(
            "user_id", "activity_uuid", "section_id", "study_date", name="uq_imagepit_study_record_section_day",
        ),
    )
    op.create_index("ix_imagepit_study_record_org_id", "imagepit_study_record", ["org_id"])
    op.create_table(
        "imagepit_study_journal",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), nullable=False),
        sa.Column("plan_id", sa.Integer(), sa.ForeignKey("imagepit_study_plan.id", ondelete="SET NULL")),
        sa.Column("plan_ref", sa.Integer(), nullable=False),
        sa.Column("plan_name", sa.String(200), nullable=False),
        sa.Column("study_date", sa.Date(), nullable=False),
        sa.Column("draft", sa.JSON(), nullable=False),
        sa.Column("shared", sa.JSON(none_as_null=True)),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("shared_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("user_id", "plan_ref", "study_date", name="uq_imagepit_study_journal_day"),
    )
    op.create_index("ix_imagepit_study_journal_org_id", "imagepit_study_journal", ["org_id"])
    op.create_index("ix_imagepit_study_journal_plan_id", "imagepit_study_journal", ["plan_id"])
    op.create_table(
        "imagepit_study_comment",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "journal_id", sa.Integer(), sa.ForeignKey("imagepit_study_journal.id", ondelete="CASCADE"), nullable=False,
        ),
        sa.Column("author_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="SET NULL")),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_imagepit_study_comment_journal_id", "imagepit_study_comment", ["journal_id"])
    op.create_index("ix_imagepit_study_comment_author_id", "imagepit_study_comment", ["author_id"])


def downgrade() -> None:
    op.drop_table("imagepit_study_comment")
    op.drop_table("imagepit_study_journal")
    op.drop_table("imagepit_study_record")
