from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database import Base


class CreatorWatermarkSettingModel(Base):
    """Per-creator persisted watermark & branding defaults."""

    __tablename__ = "creator_watermark_settings"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class GalleryFavoriteModel(Base):
    """Client/guest photo favorites synced in PostgreSQL across devices and visible to creators."""

    __tablename__ = "gallery_favorites"
    __table_args__ = (
        UniqueConstraint("project_id", "asset_id", "actor_key", name="uq_gallery_fav_project_asset_actor"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    asset_id: Mapped[str] = mapped_column(String(64), index=True)
    actor_key: Mapped[str] = mapped_column(String(120), index=True)  # "user:<uuid>" or "guest:<id>"
    actor_name: Mapped[str] = mapped_column(String(160), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
