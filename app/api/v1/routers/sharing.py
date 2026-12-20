"""Share links: the owner's side, and the public side.

Two routers because they have nothing in common but the table. One is guarded
and belongs to whoever owns the project; the other serves the client-facing
gallery link with its saved design, scenes, and commenting workflow.
"""

from datetime import datetime, timezone
import json
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    CurrentActiveUserDep,
    get_manage_shares,
    get_view_shared_gallery,
)
from app.api.schemas.sharing import (
    IssuedShareResponse,
    ShareCreateRequest,
    ShareResponse,
    SharedCommentCreateRequest,
    SharedCommentResponse,
    SharedFolderResponse,
    SharedGalleryResponse,
    SharedPhotographResponse,
)
from app.application.use_cases.sharing.manage_shares import ManageGalleryShares
from app.application.use_cases.sharing.view_shared_gallery import ViewSharedGallery
from app.core.config import get_settings
from app.domain.entities.gallery_share import GalleryShare
from app.infrastructure.database import get_session
from app.infrastructure.models.collaboration import ProjectSettingsModel
from app.infrastructure.models.comment import CommentModel
from app.infrastructure.models.creator_studio import CreatorStudioModel
from app.infrastructure.models.folder import FolderModel
from app.infrastructure.models.gallery_share import GalleryShareModel
from app.infrastructure.models.project import ProjectModel
from app.infrastructure.models.user import UserModel

router = APIRouter(prefix="/projects/{project_id}/shares", tags=["sharing"])
public_router = APIRouter(prefix="/shared", tags=["sharing"])


def _share(share: GalleryShare) -> ShareResponse:
    return ShareResponse(
        id=share.id,
        label=share.label,
        created_at=share.created_at,
        expires_at=share.expires_at,
        revoked_at=share.revoked_at,
        last_viewed_at=share.last_viewed_at,
        views=share.views,
        active=share.is_usable,
        photograph_count=len(share.asset_ids) if share.selective else None,
    )


@router.post("", response_model=IssuedShareResponse, status_code=status.HTTP_201_CREATED)
async def create_share(
    project_id: UUID,
    body: ShareCreateRequest,
    actor: CurrentActiveUserDep,
    use_case: Annotated[ManageGalleryShares, Depends(get_manage_shares)],
) -> IssuedShareResponse:
    issued = await use_case.create(
        project_id=project_id,
        actor=actor,
        label=body.label,
        asset_ids=body.asset_ids,
    )
    base = get_settings().public_base_url.rstrip("/")
    return IssuedShareResponse(
        **_share(issued.share).model_dump(),
        url=f"{base}/s/{issued.token}",
    )


@router.get("", response_model=list[ShareResponse])
async def list_shares(
    project_id: UUID,
    actor: CurrentActiveUserDep,
    use_case: Annotated[ManageGalleryShares, Depends(get_manage_shares)],
) -> list[ShareResponse]:
    return [
        _share(share)
        for share in await use_case.list_for_project(project_id=project_id, actor=actor)
    ]


@router.delete("/{share_id}", response_model=ShareResponse)
async def revoke_share(
    project_id: UUID,
    share_id: UUID,
    actor: CurrentActiveUserDep,
    use_case: Annotated[ManageGalleryShares, Depends(get_manage_shares)],
) -> ShareResponse:
    return _share(await use_case.revoke(share_id=share_id, actor=actor))


async def _load_shared_comments(
    session: AsyncSession, project_id: str
) -> list[SharedCommentResponse]:
    rows = list(
        await session.scalars(
            select(CommentModel)
            .where(CommentModel.project_id == project_id)
            .order_by(CommentModel.created_at.asc())
        )
    )
    author_ids = {r.author_id for r in rows if r.author_id}
    users_by_id: dict[str, UserModel] = {}
    if author_ids:
        user_rows = list(
            await session.scalars(select(UserModel).where(UserModel.id.in_(author_ids)))
        )
        users_by_id = {u.id: u for u in user_rows}

    result: list[SharedCommentResponse] = []
    for r in rows:
        u = users_by_id.get(r.author_id)
        author_name = (
            f"{u.first_name} {u.last_name}".strip() if u else "Client Guest"
        )
        body_text = r.body
        # Unpack guest display name if stored with [Name] prefix from an unauthenticated visitor
        if body_text.startswith("[") and "] " in body_text[:80]:
            end_idx = body_text.index("] ")
            author_name = body_text[1:end_idx].strip() or author_name
            body_text = body_text[end_idx + 2 :]
        result.append(
            SharedCommentResponse(
                id=r.id,
                asset_id=r.asset_id,
                point_x=r.point_x,
                point_y=r.point_y,
                author_name=author_name,
                author_role=u.role if u else "customer",
                body=body_text,
                kind=r.kind,
                resolved=r.resolved_at is not None,
                created_at=r.created_at,
            )
        )
    return result


@public_router.get("/{token}", response_model=SharedGalleryResponse)
async def view_shared_gallery(
    token: str,
    use_case: Annotated[ViewSharedGallery, Depends(get_view_shared_gallery)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> SharedGalleryResponse:
    """The photographs behind a link, styled with the creator's saved gallery design."""
    gallery = await use_case.execute(token)

    folders = list(
        await session.scalars(
            select(FolderModel)
            .where(FolderModel.project_id == gallery.project_id)
            .order_by(FolderModel.position.asc(), FolderModel.created_at.asc())
        )
    )

    settings_row = await session.get(ProjectSettingsModel, gallery.project_id)
    design: dict = {}
    allow_comments = True
    disable_screenshots = True
    enable_watermarks = True
    if settings_row is not None:
        allow_comments = bool(settings_row.allow_commenting)
        disable_screenshots = bool(settings_row.disable_screenshots)
        enable_watermarks = bool(settings_row.enable_watermarks)
        if settings_row.gallery_design_json:
            try:
                parsed = json.loads(settings_row.gallery_design_json)
                if isinstance(parsed, dict):
                    design = parsed
                    if "allow_guest_comments" in parsed:
                        allow_comments = bool(parsed["allow_guest_comments"])
            except json.JSONDecodeError:
                design = {}

    watermark_text = "CABMORA"
    proj_row = await session.get(ProjectModel, gallery.project_id)
    if proj_row is not None and proj_row.creator_id:
        studio_row = await session.get(CreatorStudioModel, proj_row.creator_id)
        if studio_row and studio_row.studio_name and studio_row.studio_name.strip():
            watermark_text = studio_row.studio_name.strip()
        else:
            creator_user = await session.get(UserModel, proj_row.creator_id)
            if creator_user and creator_user.full_name.strip():
                watermark_text = creator_user.full_name.strip()

    comments = await _load_shared_comments(session, gallery.project_id) if allow_comments else []

    return SharedGalleryResponse(
        project_id=gallery.project_id,
        project_title=gallery.project_title,
        event_type=gallery.event_type,
        photographs=[
            SharedPhotographResponse(
                id=p.id,
                filename=p.filename,
                url=p.url,
                content_type=p.content_type,
                folder_id=p.folder_id,
            )
            for p in gallery.photographs
        ],
        folders=[
            SharedFolderResponse(id=f.id, name=f.name, position=f.position or 0)
            for f in folders
        ],
        expires_at=gallery.expires_at,
        hands_over_originals=gallery.hands_over_originals,
        allow_comments=allow_comments,
        allow_downloads=gallery.allow_downloads,
        disable_screenshots=disable_screenshots,
        enable_watermarks=enable_watermarks,
        watermark_text=watermark_text,
        design=design,
        comments=comments,
    )


@public_router.post(
    "/{token}/comments",
    response_model=SharedCommentResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_shared_gallery_comment(
    token: str,
    body: SharedCommentCreateRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> SharedCommentResponse:
    """Allow a customer viewing a shared gallery link to comment on the gallery or pin a frame."""
    token_hash = GalleryShare.hash_of(token)
    share_row = await session.scalar(
        select(GalleryShareModel).where(GalleryShareModel.token_hash == token_hash)
    )
    if share_row is None or not share_row.to_entity().is_usable:
        raise HTTPException(status_code=404, detail="This link is no longer available.")

    proj = await session.get(ProjectModel, share_row.project_id)
    if proj is None:
        raise HTTPException(status_code=404, detail="This link is no longer available.")

    settings_row = await session.get(ProjectSettingsModel, proj.id)
    if settings_row is not None and not settings_row.allow_commenting:
        raise HTTPException(status_code=403, detail="Commenting is turned off for this gallery.")

    author_id = proj.customer_id or share_row.created_by
    clean_name = body.author_name.strip() or "Client Guest"
    stored_body = f"[{clean_name}] {body.body.strip()}"
    kind = "amendment" if body.kind == "amendment" else "comment"
    now = datetime.now(timezone.utc)

    row = CommentModel(
        id=str(uuid4()),
        project_id=proj.id,
        asset_id=str(body.asset_id) if body.asset_id else None,
        parent_id=None,
        point_x=body.point_x,
        point_y=body.point_y,
        author_id=author_id,
        body=stored_body,
        kind=kind,
        resolved_at=None,
        resolved_by=None,
        created_at=now,
    )
    session.add(row)
    await session.commit()

    return SharedCommentResponse(
        id=row.id,
        asset_id=row.asset_id,
        point_x=row.point_x,
        point_y=row.point_y,
        author_name=clean_name,
        author_role="customer",
        body=body.body.strip(),
        kind=kind,
        resolved=False,
        created_at=now,
    )


@public_router.get("/{token}/favorites")
async def list_shared_gallery_favorites(
    token: str,
    session: Annotated[AsyncSession, Depends(get_session)],
    guest_key: str = "",
) -> dict:
    from app.infrastructure.models.creator_extras import GalleryFavoriteModel

    token_hash = GalleryShare.hash_of(token)
    share_row = await session.scalar(
        select(GalleryShareModel).where(GalleryShareModel.token_hash == token_hash)
    )
    if share_row is None or not share_row.to_entity().is_usable:
        raise HTTPException(status_code=404, detail="This link is no longer available.")

    rows = list(
        await session.scalars(
            select(GalleryFavoriteModel).where(
                GalleryFavoriteModel.project_id == share_row.project_id
            )
        )
    )
    clean_guest = guest_key.strip()[:80]
    actor_key = f"guest:{clean_guest}" if clean_guest else f"guest:{token_hash[:16]}"
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.asset_id] = counts.get(r.asset_id, 0) + 1
    return {
        "my_favorite_asset_ids": [r.asset_id for r in rows if r.actor_key == actor_key],
        "favorite_counts": counts,
    }


@public_router.post("/{token}/favorites/{asset_id}/toggle")
async def toggle_shared_gallery_favorite(
    token: str,
    asset_id: str,
    body: dict,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict:
    from app.infrastructure.models.creator_extras import GalleryFavoriteModel

    token_hash = GalleryShare.hash_of(token)
    share_row = await session.scalar(
        select(GalleryShareModel).where(GalleryShareModel.token_hash == token_hash)
    )
    if share_row is None or not share_row.to_entity().is_usable:
        raise HTTPException(status_code=404, detail="This link is no longer available.")

    clean_guest = str(body.get("guest_key") or "").strip()[:80]
    guest_name = str(body.get("guest_name") or "Gallery Guest").strip()[:120]
    actor_key = f"guest:{clean_guest}" if clean_guest else f"guest:{token_hash[:16]}"

    existing = await session.scalar(
        select(GalleryFavoriteModel).where(
            GalleryFavoriteModel.project_id == share_row.project_id,
            GalleryFavoriteModel.asset_id == asset_id,
            GalleryFavoriteModel.actor_key == actor_key,
        )
    )
    if existing is not None:
        await session.delete(existing)
        favorited = False
    else:
        session.add(
            GalleryFavoriteModel(
                id=f"fav-{uuid4().hex[:12]}",
                project_id=share_row.project_id,
                asset_id=asset_id,
                actor_key=actor_key,
                actor_name=guest_name,
                created_at=datetime.now(timezone.utc),
            )
        )
        favorited = True
    await session.commit()

    rows = list(
        await session.scalars(
            select(GalleryFavoriteModel).where(
                GalleryFavoriteModel.project_id == share_row.project_id
            )
        )
    )
    counts: dict[str, int] = {}
    for r in rows:
        counts[r.asset_id] = counts.get(r.asset_id, 0) + 1
    return {
        "asset_id": asset_id,
        "favorited": favorited,
        "my_favorite_asset_ids": [r.asset_id for r in rows if r.actor_key == actor_key],
        "favorite_counts": counts,
    }
