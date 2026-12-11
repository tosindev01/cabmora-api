from fastapi import APIRouter

from app.core.config import get_settings

router = APIRouter(tags=["health"])


@router.get("/health")
async def health() -> dict:
    settings = get_settings()
    r2_ready = all(
        (
            settings.r2_account_id,
            settings.r2_bucket,
            settings.r2_access_key_id,
            settings.r2_secret_access_key,
        )
    )
    active_storage = "r2" if (settings.media_backend == "r2" or r2_ready) else "local"
    return {
        "status": "ok",
        "storage_backend": active_storage,
        "r2_configured": r2_ready,
    }
