from datetime import datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.entities.collaboration import (
    CallStatus,
    ProjectCall,
    ProjectTask,
    TaskPriority,
    TaskStatus,
)
from app.infrastructure.database import Base


class ProjectTaskModel(Base):
    __tablename__ = "project_tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    title: Mapped[str] = mapped_column(String(240))
    description: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default=TaskStatus.TODO.value, index=True)
    priority: Mapped[str] = mapped_column(String(20), default=TaskPriority.MEDIUM.value)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    assignee_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    def to_entity(self) -> ProjectTask:
        return ProjectTask(
            id=UUID(self.id),
            project_id=UUID(self.project_id),
            title=self.title,
            description=self.description,
            status=TaskStatus(self.status),
            priority=TaskPriority(self.priority),
            due_at=self.due_at,
            assignee_id=UUID(self.assignee_id) if self.assignee_id else None,
            created_by=UUID(self.created_by),
            created_at=self.created_at,
        )

    @classmethod
    def from_entity(cls, t: ProjectTask) -> "ProjectTaskModel":
        return cls(
            id=str(t.id),
            project_id=str(t.project_id),
            title=t.title,
            description=t.description,
            status=t.status.value,
            priority=t.priority.value,
            due_at=t.due_at,
            assignee_id=str(t.assignee_id) if t.assignee_id else None,
            created_by=str(t.created_by),
            created_at=t.created_at,
        )


class ProjectCallModel(Base):
    __tablename__ = "project_calls"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    requester_id: Mapped[str] = mapped_column(String(36), index=True)
    recipient_id: Mapped[str] = mapped_column(String(36), index=True)
    title: Mapped[str] = mapped_column(String(200))
    notes: Mapped[str] = mapped_column(Text, default="")
    proposed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    duration_minutes: Mapped[int] = mapped_column(Integer, default=30)
    status: Mapped[str] = mapped_column(
        String(20), default=CallStatus.PENDING.value, index=True
    )
    meeting_room_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    meeting_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    responded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    reminder_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    def to_entity(self) -> ProjectCall:
        return ProjectCall(
            id=UUID(self.id),
            project_id=UUID(self.project_id),
            requester_id=UUID(self.requester_id),
            recipient_id=UUID(self.recipient_id),
            title=self.title,
            notes=self.notes,
            proposed_at=self.proposed_at,
            duration_minutes=self.duration_minutes,
            status=CallStatus(self.status),
            meeting_room_id=self.meeting_room_id,
            meeting_url=self.meeting_url,
            responded_at=self.responded_at,
            reminder_sent_at=self.reminder_sent_at,
            created_at=self.created_at,
        )

    @classmethod
    def from_entity(cls, c: ProjectCall) -> "ProjectCallModel":
        return cls(
            id=str(c.id),
            project_id=str(c.project_id),
            requester_id=str(c.requester_id),
            recipient_id=str(c.recipient_id),
            title=c.title,
            notes=c.notes,
            proposed_at=c.proposed_at,
            duration_minutes=c.duration_minutes,
            status=c.status.value,
            meeting_room_id=c.meeting_room_id,
            meeting_url=c.meeting_url,
            responded_at=c.responded_at,
            reminder_sent_at=c.reminder_sent_at,
            created_at=c.created_at,
        )


class StudioTeamMemberModel(Base):
    __tablename__ = "studio_team_members"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    first_name: Mapped[str] = mapped_column(String(120))
    last_name: Mapped[str] = mapped_column(String(120))
    full_name: Mapped[str] = mapped_column(String(240))
    email: Mapped[str] = mapped_column(String(255), index=True)
    role: Mapped[str] = mapped_column(String(32), default="coordinator", index=True)
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    joined: Mapped[str] = mapped_column(String(64), default="")
    avatar_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ProjectSettingsModel(Base):
    __tablename__ = "project_settings"

    project_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    privacy_level: Mapped[str] = mapped_column(String(64), default="Client & Team Only")
    access_password: Mapped[str] = mapped_column(String(120), default="")
    expiration_date: Mapped[str] = mapped_column(String(64), default="")
    disable_screenshots: Mapped[bool] = mapped_column(Boolean, default=True)
    enable_watermarks: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_downloads: Mapped[bool] = mapped_column(Boolean, default=True)
    download_quality: Mapped[str] = mapped_column(String(64), default="Original High-Res")
    pin_protected: Mapped[bool] = mapped_column(Boolean, default=False)
    pin_code: Mapped[str] = mapped_column(String(32), default="")
    allow_commenting: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_proofing_notes: Mapped[bool] = mapped_column(Boolean, default=True)
    require_client_auth: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_sharing: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_guest_reshare: Mapped[bool] = mapped_column(Boolean, default=True)
    show_social_share: Mapped[bool] = mapped_column(Boolean, default=False)
    assigned_team_member_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    team_stage_assignments_json: Mapped[str] = mapped_column(Text, default="[]")
    gallery_design_json: Mapped[str] = mapped_column(Text, default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CommunityPostModel(Base):
    __tablename__ = "community_posts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    project_title: Mapped[str] = mapped_column(String(240))
    project_type: Mapped[str] = mapped_column(String(80), default="Wedding")
    client_name: Mapped[str] = mapped_column(String(200), default="Studio Client")
    location: Mapped[str] = mapped_column(String(200), default="")
    venue_distance_km: Mapped[float] = mapped_column(Float, default=0.0)
    completed_date: Mapped[str] = mapped_column(String(120), default="Completed & Delivered")
    deliverables_summary: Mapped[str] = mapped_column(String(300), default="")
    creator_id: Mapped[str] = mapped_column(String(64), index=True)
    creator_name: Mapped[str] = mapped_column(String(200))
    creator_handle: Mapped[str] = mapped_column(String(120))
    creator_specialization: Mapped[str] = mapped_column(String(240), default="")
    creator_avatar: Mapped[str] = mapped_column(String(500), default="")
    caption: Mapped[str] = mapped_column(Text, default="")
    media_urls_json: Mapped[str] = mapped_column(Text, default="[]")
    likes_count: Mapped[int] = mapped_column(Integer, default=0)
    liked_by_me: Mapped[bool] = mapped_column(Boolean, default=False)
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at_label: Mapped[str] = mapped_column(String(64), default="Just now")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CommunityCommentModel(Base):
    __tablename__ = "community_comments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    post_id: Mapped[str] = mapped_column(String(64), index=True)
    author_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    author_name: Mapped[str] = mapped_column(String(200))
    author_role: Mapped[str] = mapped_column(String(32), default="creator")
    author_avatar: Mapped[str] = mapped_column(String(500), default="")
    text: Mapped[str] = mapped_column(Text)
    created_at_label: Mapped[str] = mapped_column(String(64), default="Just now")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CommunityFollowerModel(Base):
    __tablename__ = "community_followers"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    creator_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    name: Mapped[str] = mapped_column(String(200))
    handle: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(32), default="creator")
    specialization: Mapped[str] = mapped_column(String(240), default="")
    avatar: Mapped[str] = mapped_column(String(500), default="")
    followed_at: Mapped[str] = mapped_column(String(64), default="Just now")
    auto_followed_via_like: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CommunityAutoFollowModel(Base):
    __tablename__ = "community_auto_follows"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    follower_user_id: Mapped[str] = mapped_column(String(64), index=True)
    target_creator_id: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CommunityCollaborationModel(Base):
    __tablename__ = "community_collaborations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    post_id: Mapped[str] = mapped_column(String(64), index=True)
    project_title: Mapped[str] = mapped_column(String(240))
    requester_name: Mapped[str] = mapped_column(String(200))
    requester_role: Mapped[str] = mapped_column(String(32), default="creator")
    requester_avatar: Mapped[str] = mapped_column(String(500), default="")
    target_creator_id: Mapped[str] = mapped_column(String(64), index=True)
    target_creator_name: Mapped[str] = mapped_column(String(200))
    proposed_role: Mapped[str] = mapped_column(String(200))
    proposed_date: Mapped[str] = mapped_column(String(100))
    budget_or_split: Mapped[str] = mapped_column(String(140))
    message: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    direction: Mapped[str] = mapped_column(String(32), default="incoming")
    created_at_label: Mapped[str] = mapped_column(String(64), default="Just now")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DirectMessageModel(Base):
    __tablename__ = "direct_messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(String(64), index=True)
    project_title: Mapped[str] = mapped_column(String(240), default="")
    customer_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    customer_name: Mapped[str] = mapped_column(String(200), default="")
    customer_email: Mapped[str] = mapped_column(String(255), default="")
    sender_id: Mapped[str] = mapped_column(String(64), index=True)
    sender_role: Mapped[str] = mapped_column(String(32), default="customer")
    sender_name: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    attachment_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    read_by_creator: Mapped[bool] = mapped_column(Boolean, default=False)
    read_by_customer: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class CreatorReferralModel(Base):
    __tablename__ = "creator_referrals"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    creator_id: Mapped[str] = mapped_column(String(64), index=True)
    referred_name: Mapped[str] = mapped_column(String(200))
    referred_email: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(32), default="creator")
    status: Mapped[str] = mapped_column(String(64), default="Invited")
    reward_amount: Mapped[int] = mapped_column(Integer, default=350)
    bonus_storage_gb: Mapped[int] = mapped_column(Integer, default=250)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AiConversationModel(Base):
    """Per-user persistent Claude AI Assistant conversation thread."""

    __tablename__ = "ai_conversations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(240), default="New conversation")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AiMessageModel(Base):
    """Individual user/assistant message inside an AiConversationModel."""

    __tablename__ = "ai_messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(String(64), index=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    sender: Mapped[str] = mapped_column(String(16), default="user")  # 'user' | 'ai'
    body: Mapped[str] = mapped_column(Text)
    metadata_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class MessageAutoReplySettingModel(Base):
    """Per-creator toggle controlling whether Claude auto-replies to incoming client messages."""

    __tablename__ = "message_auto_reply_settings"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
