import hashlib
import uuid
from pathlib import Path

STORAGE_ROOT = Path("storage")
ORIGINALS = STORAGE_ROOT / "originals"
DERIVED = STORAGE_ROOT / "derived"
THUMBNAILS = STORAGE_ROOT / "thumbnails"

IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tiff"}
VIDEO_TYPES = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".flv"}


def media_type_for(filename: str) -> str | None:
    ext = Path(filename).suffix.lower()
    if ext in IMAGE_TYPES:
        return "image"
    if ext in VIDEO_TYPES:
        return "video"
    return None


def sha256_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def save_original(data: bytes, filename: str, sha256: str, media_type: str) -> Path:
    ext = Path(filename).suffix.lower()
    dest_dir = ORIGINALS / f"{media_type}s" / sha256[:2] / sha256
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / filename
    dest.write_bytes(data)
    return dest


def derived_path(parent_sha256: str, operation: str, ext: str, suffix: str = "") -> Path:
    dest_dir = DERIVED / parent_sha256[:2] / parent_sha256 / operation
    dest_dir.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}{suffix}{ext}"
    return dest_dir / name


def thumbnails_dir(sha256: str) -> Path:
    d = THUMBNAILS / sha256[:2] / sha256
    d.mkdir(parents=True, exist_ok=True)
    return d


def gallery_thumb_path(sha256: str) -> Path:
    """Return the path for the cached gallery thumbnail (generated on demand)."""
    d = THUMBNAILS / sha256[:2] / sha256
    d.mkdir(parents=True, exist_ok=True)
    return d / "gallery.jpg"


def has_timeline_thumbnails(sha256: str) -> bool:
    """Return True if at least one timeline thumbnail strip frame exists."""
    d = THUMBNAILS / sha256[:2] / sha256
    return d.is_dir() and any(d.glob("thumb_*.jpg"))


def derived_dir(parent_sha256: str, operation: str) -> Path:
    d = DERIVED / parent_sha256[:2] / parent_sha256 / operation / uuid.uuid4().hex
    d.mkdir(parents=True, exist_ok=True)
    return d
