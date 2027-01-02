"""学習パスのコースごとに使う章を保存する。既存の行は全章のまま。"""

import sqlalchemy as sa
from alembic import op

revision = "imagepit_path_chapters"
down_revision = "imagepit_merge_lh201"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pathcourse", sa.Column("chapter_uuids", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    op.drop_column("pathcourse", "chapter_uuids")
