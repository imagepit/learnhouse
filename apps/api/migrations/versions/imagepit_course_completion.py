"""Store required assignment identifiers independently of the assignment rows."""
from alembic import op
import sqlalchemy as sa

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


def downgrade() -> None:
    op.drop_table("imagepit_course_completion")
