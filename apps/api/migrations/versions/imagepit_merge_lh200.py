"""Join the deployed IMAGEPIT Markdown revision with LearnHouse 2.0.0.

Keep both histories intact so existing installations still run the upstream
migrations that branched from the 1.4.5 schema.
"""

revision = "imagepit_merge_lh200"
down_revision = ("core220_rich_text_formats", "a7w5m1k2t3p4")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
