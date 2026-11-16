from sqlalchemy import Column, DateTime, ForeignKeyConstraint, Index, Integer, String, func

from app.db.base import Base
from app.db.types import UUID


class WeChatBinding(Base):
    __tablename__ = "wechat_bindings"

    app_id = Column(String(32), primary_key=True)
    user_id = Column(UUID(as_uuid=True), primary_key=True)
    school_id = Column(UUID(as_uuid=True), nullable=False)
    role = Column(String(10), nullable=False)
    wechat_key = Column(String(64), nullable=False)
    phone_key = Column(String(64), nullable=False)
    phone_mask = Column(String(11), nullable=False)
    privacy_version = Column(String(20), nullable=False)
    password_version = Column(Integer, nullable=False)
    verified_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(["school_id", "user_id"], ["users.school_id", "users.id"],
                             name="fk_wechat_binding_user", ondelete="CASCADE"),
        Index("ix_wechat_bindings_owner", "app_id", "wechat_key"),
    )
