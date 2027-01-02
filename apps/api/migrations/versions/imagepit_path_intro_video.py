"""Add an optional introduction video and its captions to learning paths."""

import sqlalchemy as sa
from alembic import op

revision = "imagepit_path_intro_video"
down_revision = "imagepit_retry_keeps_pass"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("path", sa.Column("intro_video", sa.String(), nullable=True))
    op.add_column("path", sa.Column("intro_video_captions", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("path", "intro_video_captions")
    op.drop_column("path", "intro_video")
