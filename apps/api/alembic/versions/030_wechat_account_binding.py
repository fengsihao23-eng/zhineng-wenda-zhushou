"""Store WeChat account bindings and the issued roster password hash."""
from alembic import op
import sqlalchemy as sa

revision = "030_wechat_account_binding"
down_revision = "029_staged_report_pdfs"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("initial_password_hash", sa.String(255), nullable=True,
                                    comment="档案导入时发放的初始密码哈希"))
    op.create_table(
        "wechat_bindings",
        sa.Column("app_id", sa.String(32), primary_key=True),
        sa.Column("user_id", sa.Uuid(), primary_key=True),
        sa.Column("school_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("wechat_key", sa.String(64), nullable=False),
        sa.Column("phone_key", sa.String(64), nullable=False),
        sa.Column("phone_mask", sa.String(11), nullable=False),
        sa.Column("privacy_version", sa.String(20), nullable=False),
        sa.Column("password_version", sa.Integer(), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["school_id", "user_id"], ["users.school_id", "users.id"],
                                name="fk_wechat_binding_user", ondelete="CASCADE"),
    )
    op.create_index("ix_wechat_bindings_owner", "wechat_bindings", ["app_id", "wechat_key"])


def downgrade():
    op.drop_table("wechat_bindings")
    op.drop_column("users", "initial_password_hash")
