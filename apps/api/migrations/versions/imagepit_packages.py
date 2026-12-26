"""Add private teaching package configuration, snapshots and operation history."""

import sqlalchemy as sa
from alembic import op

revision = "imagepit_packages"
down_revision = "imagepit_study_journal"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "imagepit_package_settings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False),
        sa.Column("destination", sa.String()),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("approved_by", sa.Integer(), nullable=False),
        sa.Column("approved_at", sa.Double(), nullable=False),
        sa.UniqueConstraint("org_id", name="uq_imagepit_package_settings_org"),
    )
    op.create_table(
        "imagepit_package_classification",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False),
        sa.Column("course_uuid", sa.String(), nullable=False),
        sa.Column("category", sa.String(), nullable=False),
        sa.Column("year", sa.Integer()),
        sa.UniqueConstraint("org_id", "course_uuid", name="uq_imagepit_package_classification_course"),
    )
    op.create_table(
        "imagepit_package_version",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False),
        sa.Column("org_uuid", sa.String(), nullable=False),
        sa.Column("course_uuid", sa.String(), nullable=False),
        sa.Column("course_name", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("revision", sa.String(), nullable=False),
        sa.Column("created_at", sa.Double(), nullable=False),
        sa.Column("origin", sa.String(), nullable=False),
        sa.Column("category", sa.String()),
        sa.Column("year", sa.Integer()),
        sa.Column("destination", sa.String()),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("content_sha256", sa.String(), nullable=False),
        sa.Column("sha256", sa.String(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("payload", sa.LargeBinary()),
        sa.Column("drive_file_id", sa.String()),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("reason", sa.String()),
        sa.Column("ready_at", sa.Double(), nullable=False),
        sa.Column("actor_id", sa.Integer()),
        sa.UniqueConstraint("org_id", "version", name="uq_imagepit_package_version_org"),
    )
    op.create_index("ix_imagepit_package_version_course", "imagepit_package_version", ["org_id", "course_uuid", "id"])
    op.create_index("ix_imagepit_package_version_ready", "imagepit_package_version", ["status", "ready_at"])
    op.create_index(
        "uq_imagepit_package_version_candidate", "imagepit_package_version", ["org_id", "course_uuid"],
        unique=True, sqlite_where=sa.text("status = 'candidate'"), postgresql_where=sa.text("status = 'candidate'"),
    )
    op.create_table(
        "imagepit_package_job",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("org_id", sa.Integer(), sa.ForeignKey("organization.id", ondelete="CASCADE"), nullable=False),
        sa.Column("operation_id", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("version", sa.String()),
        sa.Column("actor_id", sa.Integer()),
        sa.Column("arguments_sha256", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("reason", sa.String()),
        sa.Column("created_at", sa.Double(), nullable=False),
        sa.Column("updated_at", sa.Double(), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("lease", sa.String()),
        sa.Column("lease_until", sa.Double()),
        sa.Column("check_id", sa.String()),
        sa.Column("expires_at", sa.Double()),
        sa.Column("draft_name", sa.String()),
        sa.Column("course_uuid", sa.String()),
        sa.Column("summary", sa.JSON(none_as_null=True)),
        sa.Column("events", sa.JSON(), nullable=False),
        sa.UniqueConstraint("org_id", "operation_id", name="uq_imagepit_package_job_operation"),
        sa.ForeignKeyConstraint(
            ["org_id", "version"], ["imagepit_package_version.org_id", "imagepit_package_version.version"],
            name="fk_imagepit_package_job_version", ondelete="CASCADE",
        ),
    )
    op.create_index("ix_imagepit_package_job_version", "imagepit_package_job", ["org_id", "version"])
    op.create_index("ix_imagepit_package_job_status_lease", "imagepit_package_job", ["status", "lease_until"])
    op.create_index(
        "uq_imagepit_package_job_save", "imagepit_package_job", ["org_id", "version"],
        unique=True, sqlite_where=sa.text("kind = 'save'"), postgresql_where=sa.text("kind = 'save'"),
    )


def downgrade() -> None:
    op.drop_table("imagepit_package_job")
    op.drop_table("imagepit_package_version")
    op.drop_table("imagepit_package_classification")
    op.drop_table("imagepit_package_settings")
