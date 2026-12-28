"""Creator-to-creator Collaboration (Partnerships) ORM models.

Dedicated relational tables for the `Collaborate` module:
- `creator_collaborations`: shared partnership workspace linked to a single shared `ProjectModel`
- `collaboration_messages`: private creator-to-creator chat (separate from client `direct_messages`)
- `collaboration_files`: assigned uploads stored in Storage Vault with lead-creator approval & client release gate
- `collaboration_payments`: deposits, partial payments, and balances synced to Billing & Reports
- `collaboration_activities`: immutable audit trail for every workspace event
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database import Base


class CreatorCollaborationModel(Base):
    __tablename__ = "creator_collaborations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    lead_creator_id: Mapped[str] = mapped_column(String(64), index=True)
    collaborator_id: Mapped[str] = mapped_column(String(64), index=True)
    initiated_by_id: Mapped[str] = mapped_column(String(64), index=True)

    title: Mapped[str] = mapped_column(String(240))
    job_type: Mapped[str] = mapped_column(String(120), default="Photography & Videography")
    description: Mapped[str] = mapped_column(Text, default="")
    lead_role: Mapped[str] = mapped_column(String(120), default="Lead Creator")
    collaborator_role: Mapped[str] = mapped_column(String(120), default="Second Shooter")
    responsibilities_json: Mapped[str] = mapped_column(Text, default="[]")

    shoot_date: Mapped[str] = mapped_column(String(64), default="")
    shoot_time: Mapped[str] = mapped_column(String(64), default="")
    location: Mapped[str] = mapped_column(String(240), default="")
    cover_storage_key: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # pending_request | accepted | in_progress | awaiting_review | completed | cancelled
    status: Mapped[str] = mapped_column(String(32), default="pending_request", index=True)

    agreed_fee_minor: Mapped[int] = mapped_column(Integer, default=0)
    deposit_amount_minor: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(10), default="GBP")
    # unpaid | deposit_paid | partially_paid | paid
    payment_status: Mapped[str] = mapped_column(String(32), default="unpaid", index=True)

    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CollaborationMessageModel(Base):
    __tablename__ = "collaboration_messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    collaboration_id: Mapped[str] = mapped_column(String(64), index=True)
    sender_id: Mapped[str] = mapped_column(String(64), index=True)
    sender_name: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    attachment_storage_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    attachment_filename: Mapped[str | None] = mapped_column(String(260), nullable=True)
    read_by_lead: Mapped[bool] = mapped_column(Boolean, default=False)
    read_by_collaborator: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class CollaborationFileModel(Base):
    __tablename__ = "collaboration_files"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    collaboration_id: Mapped[str] = mapped_column(String(64), index=True)
    project_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    uploader_id: Mapped[str] = mapped_column(String(64), index=True)
    uploader_name: Mapped[str] = mapped_column(String(200))
    uploader_role: Mapped[str] = mapped_column(String(32), default="collaborator")

    filename: Mapped[str] = mapped_column(String(260))
    content_type: Mapped[str] = mapped_column(String(120), default="application/octet-stream")
    byte_size: Mapped[int] = mapped_column(Integer, default=0)
    storage_key: Mapped[str] = mapped_column(String(500))
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    assigned_category: Mapped[str] = mapped_column(String(120), default="Deliverables")

    # pending_review | approved | revision_requested
    approval_status: Mapped[str] = mapped_column(String(32), default="pending_review", index=True)
    review_note: Mapped[str] = mapped_column(Text, default="")
    reviewed_by_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    released_to_client: Mapped[bool] = mapped_column(Boolean, default=False)
    released_asset_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class CollaborationPaymentModel(Base):
    __tablename__ = "collaboration_payments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    collaboration_id: Mapped[str] = mapped_column(String(64), index=True)
    payer_id: Mapped[str] = mapped_column(String(64), index=True)
    payee_id: Mapped[str] = mapped_column(String(64), index=True)

    # deposit | balance | partial | full
    kind: Mapped[str] = mapped_column(String(32), default="deposit")
    amount_minor: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(10), default="GBP")
    method: Mapped[str] = mapped_column(String(40), default="bank_transfer")
    # recorded | confirmed
    status: Mapped[str] = mapped_column(String(32), default="recorded", index=True)
    reference: Mapped[str] = mapped_column(String(160), default="")
    note: Mapped[str] = mapped_column(Text, default="")

    recorded_by_id: Mapped[str] = mapped_column(String(64))
    accepted_by_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expense_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    paid_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CollaborationActivityModel(Base):
    __tablename__ = "collaboration_activities"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    collaboration_id: Mapped[str] = mapped_column(String(64), index=True)
    actor_id: Mapped[str] = mapped_column(String(64))
    actor_name: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(48))
    summary: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
