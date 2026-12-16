"""Store course completion requirements and earned legacy credits in mixed paths."""
import sqlalchemy as sa
from alembic import op

revision = "imagepit_course_completion"
down_revision = "imagepit_merge_lh45_lh200"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "imagepit_course_completion",
        sa.Column("course_id", sa.Integer(), sa.ForeignKey("course.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("required_assignment_uuids", sa.JSON(), nullable=False),
        sa.Column("locked_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "imagepit_path_legacy_credit",
        sa.Column("path_id", sa.Integer(), sa.ForeignKey("path.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("user.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("course_id", sa.Integer(), sa.ForeignKey("course.id", ondelete="CASCADE"), primary_key=True),
    )


def downgrade() -> None:
    op.drop_table("imagepit_path_legacy_credit")
    op.drop_table("imagepit_course_completion")
