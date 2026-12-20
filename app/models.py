from sqlmodel import SQLModel, Field, Relationship
from sqlalchemy import JSON, Column, ForeignKey, Integer
from sqlalchemy.dialects.postgresql import JSONB
from typing import Optional, List, TYPE_CHECKING
from datetime import datetime

if TYPE_CHECKING:
    from .models import User
    from .project_models import Project

class User(SQLModel, table=True):
    __tablename__ = "users"  # Plural table name (migrated from 'user')
    __table_args__ = {'quote': False}  # No longer needed with plural name

    id: Optional[int] = Field(default=None, primary_key=True)
    username: str = Field(index=True, unique=True)
    firstname: str
    lastname: str
    date_of_birth: Optional[datetime] = None
    email: str = Field(index=True, unique=True)
    status: str = Field(default="active")  # active or inactive
    hashed_password: str
    type: int = Field(default=0)  # 0=regular user, 1=admin
    force_password_reset: bool = Field(default=False)  # Force user to reset password on next login
    password_reset_code: Optional[str] = None  # One-time code for password reset
    code_expires_at: Optional[datetime] = None  # Expiration time for reset code
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)
    last_login: Optional[datetime] = None  # Track last login time for engagement metrics

    # Profile fields (Issue #44)
    profile_picture: Optional[str] = None  # Filename of profile picture stored on NAS
    location: Optional[str] = None  # Country/location string for timezone/localization
    bio: Optional[str] = None  # Short biography/about me text

    # Optional relationships
    likes: List["Like"] = Relationship(back_populates="user", sa_relationship_kwargs={"cascade": "all, delete-orphan"})
    comments: List["Comment"] = Relationship(back_populates="user", sa_relationship_kwargs={"foreign_keys": "[Comment.user_id]", "cascade": "all, delete-orphan"})
    reviewed_comments: List["Comment"] = Relationship(sa_relationship_kwargs={"foreign_keys": "[Comment.reviewed_by]"})
    account_logs: List["AccountLog"] = Relationship(back_populates="user", sa_relationship_kwargs={"foreign_keys": "[AccountLog.user_id]", "cascade": "all, delete-orphan"})
    changed_logs: List["AccountLog"] = Relationship(back_populates="changed_by_user", sa_relationship_kwargs={"foreign_keys": "[AccountLog.changed_by]"})
    projects: List["Project"] = Relationship(back_populates="author", sa_relationship_kwargs={"cascade": "all, delete-orphan"})

class Like(SQLModel, table=True):
    __tablename__ = "likes"  # Plural table name (migrated from 'like')

    id: Optional[int] = Field(default=None, primary_key=True)

    # Support both URL-based and entity-based likes
    url: Optional[str] = Field(default=None, index=True)  # For URL-based content (blog posts)
    entity_type: Optional[str] = Field(default=None, max_length=50)  # e.g., "project", "tutorial"
    entity_id: Optional[int] = Field(default=None)  # ID of the entity being liked

    user_id: int = Field(foreign_key="users.id", index=True)  # Index for fast lookups by user
    created_at: datetime = Field(default_factory=datetime.utcnow)  # Track when like was created

    user: Optional["User"] = Relationship(back_populates="likes")


class UserPrivacy(SQLModel, table=True):
    """Per-user sharing choices (migration 021). One row per user who has
    changed a default; no row means every default applies."""
    __tablename__ = "user_privacy"

    user_id: int = Field(foreign_key="users.id", primary_key=True)
    likes_public: bool = Field(default=False)  # Liked tab on the kevsrobots profile
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class Comment(SQLModel, table=True):
    __tablename__ = "comments"  # Plural table name (migrated from 'comment')

    id: Optional[int] = Field(default=None, primary_key=True)

    # Support both URL-based and entity-based comments
    url: Optional[str] = Field(default=None, index=True)  # For URL-based content (blog posts)
    entity_type: Optional[str] = Field(default=None, max_length=50)  # e.g., "project", "tutorial"
    entity_id: Optional[int] = Field(default=None)  # ID of the entity being commented on

    content: str
    created_at: datetime = Field(default_factory=datetime.utcnow)
    edited_at: Optional[datetime] = None  # Track when comment was last edited
    user_id: int = Field(foreign_key="users.id", index=True)  # Index for fast lookups by user

    # Moderation fields
    is_flagged: bool = Field(default=False)  # Whether comment has been flagged for review
    flag_count: int = Field(default=0)  # Number of times comment has been reported
    flag_reasons: Optional[str] = None  # JSON string of report reasons
    is_hidden: bool = Field(default=False)  # Admin can hide abusive comments
    reviewed_at: Optional[datetime] = None  # When admin reviewed the flagged comment
    reviewed_by: Optional[int] = Field(default=None, foreign_key="users.id")  # Admin who reviewed

    # Soft delete fields
    is_removed: bool = Field(default=False)  # User can soft-delete their own comments
    removed_at: Optional[datetime] = None  # When comment was removed by author

    # Like count (Issue #69) - denormalized for efficient sorting
    like_count: int = Field(default=0, index=True)  # Number of likes this comment has received

    # Reply/threading fields (Issue #43)
    parent_comment_id: Optional[int] = Field(default=None, foreign_key="comments.id", index=True)  # Parent comment for replies
    reply_count: int = Field(default=0)  # Denormalized count of direct replies

    user: Optional["User"] = Relationship(back_populates="comments", sa_relationship_kwargs={"foreign_keys": "[Comment.user_id]"})
    reviewer: Optional["User"] = Relationship(sa_relationship_kwargs={"foreign_keys": "[Comment.reviewed_by]", "overlaps": "reviewed_comments"})
    versions: List["CommentVersion"] = Relationship(back_populates="comment", sa_relationship_kwargs={"cascade": "all, delete-orphan"})
    likes: List["CommentLike"] = Relationship(back_populates="comment", sa_relationship_kwargs={"cascade": "all, delete-orphan"})

    # Parent-child relationships for threading
    parent: Optional["Comment"] = Relationship(
        sa_relationship_kwargs={
            "remote_side": "[Comment.id]",
            "foreign_keys": "[Comment.parent_comment_id]"
        }
    )
    replies: List["Comment"] = Relationship(
        back_populates="parent",
        sa_relationship_kwargs={
            "foreign_keys": "[Comment.parent_comment_id]",
            "cascade": "all, delete-orphan"
        }
    )

class CommentVersion(SQLModel, table=True):
    __tablename__ = "comment_versions"  # Plural table name (migrated from 'commentversion')

    id: Optional[int] = Field(default=None, primary_key=True)
    comment_id: int = Field(foreign_key="comments.id", index=True)
    content: str  # Previous version of the comment content
    edited_at: datetime = Field(default_factory=datetime.utcnow)  # When this version was created

    comment: Optional["Comment"] = Relationship(back_populates="versions")

class CommentLike(SQLModel, table=True):
    """
    Track likes on comments (Issue #69)
    Users can like/upvote comments to show agreement or support
    """
    __tablename__ = "comment_likes"  # Plural table name (migrated from 'commentlike')

    id: Optional[int] = Field(default=None, primary_key=True)
    comment_id: int = Field(foreign_key="comments.id", index=True)  # Index for fast lookups by comment
    user_id: int = Field(foreign_key="users.id", index=True)  # Index for fast lookups by user
    created_at: datetime = Field(default_factory=datetime.utcnow)  # Track when like was created

    comment: Optional["Comment"] = Relationship(back_populates="likes")
    user: Optional["User"] = Relationship()

    class Config:
        # Add unique constraint to prevent duplicate likes
        # User can only like the same comment once
        unique_together = [("comment_id", "user_id")]

class AccountLog(SQLModel, table=True):
    __tablename__ = "account_logs"  # Plural table name (migrated from 'accountlog')

    id: Optional[int] = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="users.id")
    action: str  # created, updated, activated, deactivated, deleted
    field_changed: Optional[str] = None  # specific field that was changed
    old_value: Optional[str] = None  # previous value
    new_value: Optional[str] = None  # new value
    changed_by: Optional[int] = Field(default=None, foreign_key="users.id")  # user_id of who made the change
    changed_at: datetime = Field(default_factory=datetime.utcnow)
    ip_address: Optional[str] = None
    user_agent: Optional[str] = None

    # Relationships
    user: Optional["User"] = Relationship(back_populates="account_logs", sa_relationship_kwargs={"foreign_keys": "[AccountLog.user_id]"})
    changed_by_user: Optional["User"] = Relationship(back_populates="changed_logs", sa_relationship_kwargs={"foreign_keys": "[AccountLog.changed_by]"})

class PageView(SQLModel, table=True):
    __tablename__ = "page_views"  # Plural table name (migrated from 'pageview')

    id: Optional[int] = Field(default=None, primary_key=True)
    url: str = Field(index=True)  # Index for fast lookups by URL
    ip_address: str = Field(index=True)  # Track IP for unique visitor counts
    viewed_at: datetime = Field(default_factory=datetime.utcnow, index=True)  # Track when page was viewed
    user_agent: Optional[str] = None  # Track browser/device information

class FeatureEvent(SQLModel, table=True):
    """One thing someone did in a kevsrobots app, such as opening BetterCAD or running code in Snakie."""
    __tablename__ = "feature_events"

    id: Optional[int] = Field(default=None, primary_key=True)
    occurred_at: datetime = Field(default_factory=datetime.utcnow, index=True)
    app: str = Field(index=True)  # learn, projects, bettercad or snakie
    event: str = Field(index=True)  # e.g. project.created, snakie.run
    user_id: Optional[int] = Field(
        default=None,
        sa_column=Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), index=True),
    )
    visitor_id: Optional[str] = Field(default=None, index=True)  # random id the browser keeps; no IP is stored
    session_id: Optional[str] = None
    path: Optional[str] = None
    props: Optional[dict] = Field(default=None, sa_column=Column(JSON().with_variant(JSONB, "postgresql")))
    internal: bool = Field(default=False)  # sent from an address in excluded_ips (Kev, the home network)
