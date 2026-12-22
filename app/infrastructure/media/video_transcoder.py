"""Browser-compatible video transcoding & MIME inference helpers.

Converts uploaded camera / phone videos (iPhone .mov HEVC, ProRes, 10-bit camera
footage, Android .3gp/.mkv, or non-faststart MP4s) into universally playable
H.264 (yuv420p) + AAC MP4 previews with `-movflags +faststart` so every browser
(Chrome, Safari, iOS, Android, Firefox, Edge) starts playback immediately and
supports scrubbing.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

VIDEO_EXT_TO_MIME: dict[str, str] = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
    ".3gp": "video/3gpp",
    ".ogv": "video/ogg",
    ".ogg": "video/ogg",
}

IMAGE_EXT_TO_MIME: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".avif": "image/avif",
}


def infer_media_content_type(filename: str | None, content_type: str | None) -> str:
    """Resolve an accurate MIME type from filename when browser MIME is missing or wrong."""
    raw_ct = (content_type or "").strip().lower()
    fname = (filename or "").strip().lower()
    ext = f".{fname.rsplit('.', 1)[-1]}" if "." in fname else ""

    # If the filename clearly indicates a video, never allow an empty or image/jpeg fallback
    # to misclassify the video as a still image.
    if ext in VIDEO_EXT_TO_MIME:
        if raw_ct.startswith("video/"):
            return raw_ct
        return VIDEO_EXT_TO_MIME[ext]

    if raw_ct.startswith(("image/", "video/")):
        return raw_ct

    if ext in IMAGE_EXT_TO_MIME:
        return IMAGE_EXT_TO_MIME[ext]

    return raw_ct or "application/octet-stream"


def is_video_filename(filename: str | None) -> bool:
    fname = (filename or "").strip().lower()
    ext = f".{fname.rsplit('.', 1)[-1]}" if "." in fname else ""
    return ext in VIDEO_EXT_TO_MIME


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None


def _run_ffmpeg_sync(source_path: Path, output_path: Path, timeout_seconds: int = 180) -> bool:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return False

    cmd = [
        ffmpeg_bin,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(source_path),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0?",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        "-vf",
        "scale='min(1280,iw)':-2",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-ac",
        "2",
        "-movflags",
        "+faststart",
        str(output_path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout_seconds,
            check=False,
        )
        if proc.returncode != 0:
            logger.warning(
                "[video] ffmpeg exited %s for %s: %s",
                proc.returncode,
                source_path.name,
                proc.stderr.decode("utf-8", errors="ignore")[:400],
            )
            return False
        return output_path.is_file() and output_path.stat().st_size > 0
    except subprocess.TimeoutExpired:
        logger.warning("[video] ffmpeg timed out after %ss for %s", timeout_seconds, source_path.name)
        return False
    except Exception as exc:  # noqa: BLE001
        logger.warning("[video] ffmpeg error for %s: %r", source_path.name, exc)
        return False


async def transcode_file_to_web_mp4(
    source_path: Path, output_path: Path, timeout_seconds: int = 180
) -> bool:
    """Transcode a local video file to web-playable H.264/AAC faststart MP4 in a worker thread."""
    return await asyncio.to_thread(_run_ffmpeg_sync, source_path, output_path, timeout_seconds)


async def transcode_bytes_to_web_mp4(
    data: bytes, source_filename: str = "input.mp4", timeout_seconds: int = 120
) -> bytes | None:
    """Transcode in-memory video bytes to web-playable H.264/AAC faststart MP4."""
    if not ffmpeg_available() or not data:
        return None
    suffix = Path(source_filename).suffix.lower() or ".mp4"
    with tempfile.TemporaryDirectory(prefix="cabmora-vid-") as tmpdir:
        src = Path(tmpdir) / f"src{suffix}"
        out = Path(tmpdir) / "web.mp4"
        src.write_bytes(data)
        ok = await transcode_file_to_web_mp4(src, out, timeout_seconds=timeout_seconds)
        if not ok:
            return None
        return out.read_bytes()
