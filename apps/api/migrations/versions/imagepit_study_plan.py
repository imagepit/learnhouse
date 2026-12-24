"""Add study plans: dated chapters per user group and learning path."""
import sqlalchemy as sa
from alembic import op

revision = "imagepit_study_plan"
down_revision = "imagepit_course_completion"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "imagepit_study_plan",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False),
        sa.Column("usergroup_id", sa.Integer(), sa.ForeignKey("usergroup.id", ondelete="CASCADE"), nullable=False),
        sa.Column("path_id", sa.Integer(), sa.ForeignKey("path.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("holidays", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("usergroup_id", "path_id", name="uq_imagepit_study_plan_group_path"),
    )
    op.create_index("ix_imagepit_study_plan_org_id", "imagepit_study_plan", ["org_id"])
    op.create_index("ix_imagepit_study_plan_path_id", "imagepit_study_plan", ["path_id"])
    op.create_table(
        "imagepit_study_day",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("plan_id", sa.Integer(), sa.ForeignKey("imagepit_study_plan.id", ondelete="CASCADE"), nullable=False),
        sa.Column("study_date", sa.Date(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("course_id", sa.Integer(), sa.ForeignKey("course.id", ondelete="SET NULL")),
        sa.Column("chapter_id", sa.Integer(), sa.ForeignKey("chapter.id", ondelete="SET NULL")),
        sa.Column("course_name", sa.String(), nullable=False),
        sa.Column("chapter_name", sa.String(), nullable=False),
        sa.Column("theme", sa.String(200), nullable=False),
        sa.Column("sections", sa.JSON(), nullable=False),
    )
    op.create_index("ix_imagepit_study_day_plan_date", "imagepit_study_day", ["plan_id", "study_date"])
    op.create_index("ix_imagepit_study_day_course_id", "imagepit_study_day", ["course_id"])
    op.create_index("ix_imagepit_study_day_chapter_id", "imagepit_study_day", ["chapter_id"])


def downgrade() -> None:
    op.drop_table("imagepit_study_day")
    op.drop_table("imagepit_study_plan")
