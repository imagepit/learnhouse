"""Remember that an assignment was passed before its current attempt."""

import sqlalchemy as sa
from alembic import op

revision = "imagepit_retry_keeps_pass"
down_revision = "imagepit_packages"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "assignmentusersubmission",
        sa.Column("imagepit_passed", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("assignmentusersubmission", "imagepit_passed")
