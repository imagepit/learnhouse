"""Save the grade awarded to a versioned assignment attempt."""

import sqlalchemy as sa
from alembic import op

revision = "lh45_assignment_grade_snapshot"
down_revision = "core220_rich_text_formats"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assignmentusersubmission", sa.Column("grade_snapshot", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("assignmentusersubmission", "grade_snapshot")
