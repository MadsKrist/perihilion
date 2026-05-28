import asyncio
import json
import re
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from starlette.datastructures import UploadFile as StarletteUploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image

from . import db, ffmpeg, storage

_HERE = Path(__file__).parent

# ---------------------------------------------------------------------------
# Thumbnail generation — shared pool capped at 2 concurrent ffmpeg processes
# ---------------------------------------------------------------------------

# Shared pool used by both per-upload and bulk thumbnail jobs.
_thumb_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="thumb")

# active: sha256 → filename for every job currently running in the pool.
_bulk_state: dict = {"running": False, "total": 0, "done": 0, "errors": 0, "active": {}}
_bulk_lock = threading.Lock()


def _do_thumb_job(path: str, sha256: str, filename: str) -> bool:
    """Run ffmpeg timeline thumbnail generation for one video.

    Registers the video as active for the duration so the progress UI can
    display which files are being processed right now.  Returns True on
    success, False on failure.
    """
    with _bulk_lock:
        _bulk_state["active"][sha256] = filename
    try:
        ffmpeg.generate_thumbnails(Path(path), storage.thumbnails_dir(sha256), interval=5.0)
        return True
    except Exception:
        return False
    finally:
        with _bulk_lock:
            _bulk_state["active"].pop(sha256, None)


def _bg_gallery_thumb(path: str, sha256: str, media_type: str, duration_s: float | None) -> None:
    """Pre-generate the gallery thumbnail right after upload."""
    thumb_path = storage.gallery_thumb_path(sha256)
    if thumb_path.exists():
        return
    try:
        if media_type == "image":
            with Image.open(path) as img:
                img.thumbnail((320, 320))
                img.convert("RGB").save(thumb_path, "JPEG", quality=85)
        elif media_type == "video":
            t = min(15.0, (duration_s or 0.0) * 0.5)
            ffmpeg.poster_frame(Path(path), thumb_path, t=t)
    except Exception:
        pass  # lazy generation in serve_gallery_thumb will handle it on first request


def _bg_timeline_thumbs(path: str, sha256: str, filename: str) -> None:
    """Queue a per-upload timeline thumbnail job on the shared pool."""
    if storage.has_timeline_thumbnails(sha256):
        return
    _thumb_pool.submit(_do_thumb_job, path, sha256, filename)


def _run_bulk_thumbnails(pending: list[dict]) -> None:
    """Submit all pending videos to the shared pool (max 2 at a time) and
    wait for them all to finish, updating _bulk_state as each one completes.
    """
    futures = {
        _thumb_pool.submit(_do_thumb_job, item["path"], item["sha256"], item["filename"]): item
        for item in pending
    }
    for fut in as_completed(futures):
        ok = False
        try:
            ok = fut.result()
        except Exception:
            pass
        with _bulk_lock:
            if not ok:
                _bulk_state["errors"] += 1
            _bulk_state["done"] += 1
    with _bulk_lock:
        _bulk_state["running"] = False


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="Perihilion", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=_HERE / "static"), name="static")
templates = Jinja2Templates(directory=_HERE / "templates")
templates.env.filters["fromjson"] = json.loads


def _fmt_duration(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    return f"{s // 60}:{s % 60:02d}"


templates.env.filters["duration"] = _fmt_duration


def _build_tag_url(active_ids: list[int], toggle_id: int, media_type: str | None, sort: str) -> str:
    new_ids = [i for i in active_ids if i != toggle_id] if toggle_id in active_ids else active_ids + [toggle_id]
    params = []
    if media_type:
        params.append(f"type={media_type}")
    for i in new_ids:
        params.append(f"tags={i}")
    params.append(f"sort={sort}")
    return "/?" + "&".join(params)


def _build_sort_url(active_ids: list[int], media_type: str | None, new_sort: str) -> str:
    params = []
    if media_type:
        params.append(f"type={media_type}")
    for i in active_ids:
        params.append(f"tags={i}")
    params.append(f"sort={new_sort}")
    return "/?" + "&".join(params)


templates.env.globals["build_tag_url"] = _build_tag_url
templates.env.globals["build_sort_url"] = _build_sort_url


# ---------------------------------------------------------------------------
# Gallery
# ---------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def index(
    request: Request,
    type: str | None = None,
    tags: list[int] = Query(default=[]),
    sort: str = "newest",
):
    all_tags = db.list_tags()
    raw = db.list_media_with_derived_count(
        media_type=type if type in ("image", "video") else None,
        tag_ids=tags or None,
        sort=sort,
    )

    items = []
    for row in raw:
        item = dict(row) | {"tags": json.loads(row["tags_json"] or "[]")}
        if item["media_type"] == "video":
            item["has_thumbnails"] = storage.has_timeline_thumbnails(item["sha256"])
        else:
            item["has_thumbnails"] = None
        items.append(item)

    # Count missing thumbnail sets across the *entire* library (not just the
    # filtered view) so the "Generate all" bar reflects the true total.
    missing_count = sum(
        1 for row in db.list_media()
        if row["media_type"] == "video" and not storage.has_timeline_thumbnails(row["sha256"])
    )

    return templates.TemplateResponse(
        request, "index.html",
        {
            "items": items,
            "active_type": type,
            "all_tags": all_tags,
            "active_tag_ids": tags,
            "sort": sort,
            "missing_count": missing_count,
        },
    )


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------

@app.get("/upload", response_class=HTMLResponse)
def upload_form(request: Request):
    return templates.TemplateResponse(request, "upload.html")


@app.post("/upload")
async def upload_file(request: Request, background_tasks: BackgroundTasks):
    form = await request.form()
    files = [v for v in form.getlist("files") if isinstance(v, StarletteUploadFile)]

    # Build stem→caption map from any .txt sidecar files in the batch.
    captions: dict[str, str] = {}
    media_files: list[StarletteUploadFile] = []
    for file in files:
        filename = file.filename or ""
        if Path(filename).suffix.lower() == ".txt":
            text = (await file.read()).decode("utf-8", errors="replace").strip()
            if text:
                captions[Path(filename).stem] = text
        else:
            media_files.append(file)

    successes: list[dict] = []
    errors: list[dict] = []
    duplicates: list[dict] = []

    for file in media_files:
        filename = file.filename or ""
        media_type = storage.media_type_for(filename)
        if media_type is None:
            errors.append({"filename": filename, "reason": "Unsupported file type."})
            continue

        data = await file.read()
        sha256 = storage.sha256_of(data)
        existing = db.find_by_sha256(sha256)
        if existing:
            duplicates.append({"filename": filename, "id": existing["id"], "name": existing["filename"]})
            continue

        dest = storage.save_original(data, filename, sha256, media_type)

        duration_s = width = height = None
        if media_type == "video":
            try:
                info = ffmpeg.probe(dest)
                duration_s = info.get("duration")
                width = info.get("width")
                height = info.get("height")
            except Exception:
                pass
        elif media_type == "image":
            try:
                with Image.open(dest) as img:
                    width, height = img.size
            except Exception:
                pass

        media_id = db.insert_media(
            filename, media_type, sha256, str(dest),
            duration_s, width, height,
        )
        caption = captions.get(Path(filename).stem)
        if caption:
            db.update_caption(media_id, caption)
        successes.append({"id": media_id, "filename": filename})

        # Kick off thumbnail generation in the background so both the gallery
        # and the video editor are ready without any extra user action.
        background_tasks.add_task(_bg_gallery_thumb, str(dest), sha256, media_type, duration_s)
        if media_type == "video":
            background_tasks.add_task(_bg_timeline_thumbs, str(dest), sha256, filename)

    if not errors and not duplicates:
        if len(successes) == 1:
            return RedirectResponse(f"/media/{successes[0]['id']}", status_code=303)
        return RedirectResponse("/", status_code=303)

    status = 400 if errors else 409
    return templates.TemplateResponse(
        request, "upload.html",
        {"successes": successes, "errors": errors, "duplicates": duplicates},
        status_code=status,
    )


@app.post("/upload/single")
async def upload_single_file(request: Request, background_tasks: BackgroundTasks):
    """Single-file upload endpoint used by the JS upload UI.

    Accepts one ``file`` field (and an optional ``caption`` field) and returns
    a JSON result so the client can update per-file progress rows without a
    full page reload.  Blocking work (hash, disk write, ffprobe, PIL) is
    dispatched to a thread so multiple concurrent uploads don't stall each
    other on the event loop.
    """
    form = await request.form()
    file = form.get("file")
    caption_text = (form.get("caption") or "").strip()  # type: ignore[union-attr]

    if not isinstance(file, StarletteUploadFile):
        return JSONResponse(
            {"status": "error", "filename": "", "reason": "No file provided."},
            status_code=400,
        )

    filename = file.filename or ""
    media_type = storage.media_type_for(filename)
    if media_type is None:
        return JSONResponse({"status": "error", "filename": filename, "reason": "Unsupported file type."})

    data = await file.read()

    # CPU/blocking work in threads so concurrent uploads overlap
    sha256 = await asyncio.to_thread(storage.sha256_of, data)

    existing = db.find_by_sha256(sha256)
    if existing:
        return JSONResponse(
            {"status": "duplicate", "filename": filename, "id": existing["id"], "name": existing["filename"]}
        )

    dest = await asyncio.to_thread(storage.save_original, data, filename, sha256, media_type)

    duration_s = width = height = None
    if media_type == "video":
        try:
            info = await asyncio.to_thread(ffmpeg.probe, dest)
            duration_s = info.get("duration")
            width = info.get("width")
            height = info.get("height")
        except Exception:
            pass
    elif media_type == "image":
        try:
            def _probe_image():
                with Image.open(dest) as img:
                    return img.size
            width, height = await asyncio.to_thread(_probe_image)
        except Exception:
            pass

    media_id = db.insert_media(filename, media_type, sha256, str(dest), duration_s, width, height)
    if caption_text:
        db.update_caption(media_id, caption_text)

    background_tasks.add_task(_bg_gallery_thumb, str(dest), sha256, media_type, duration_s)
    if media_type == "video":
        background_tasks.add_task(_bg_timeline_thumbs, str(dest), sha256, filename)

    return JSONResponse({"status": "ok", "id": media_id, "filename": filename})


# ---------------------------------------------------------------------------
# Media detail
# ---------------------------------------------------------------------------

@app.get("/media/{media_id}", response_class=HTMLResponse)
def media_detail(request: Request, media_id: int):
    row = db.get_media(media_id)
    if row is None:
        raise HTTPException(404)
    derived = db.list_derived(media_id)
    media_tags, all_tags = db.get_tags_for_media(media_id), db.list_tags()
    assigned_ids = {t["id"] for t in media_tags}
    unassigned_tags = [t for t in all_tags if t["id"] not in assigned_ids]
    return templates.TemplateResponse(
        request, "media_detail.html",
        {"media": row, "derived": derived, "media_tags": media_tags, "unassigned_tags": unassigned_tags},
    )


@app.get("/media/{media_id}/caption", response_class=HTMLResponse)
def caption_display(request: Request, media_id: int):
    row = db.get_media(media_id)
    if row is None:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "partials/caption_display.html", {"media": row})


@app.get("/media/{media_id}/caption/edit", response_class=HTMLResponse)
def caption_edit(request: Request, media_id: int):
    row = db.get_media(media_id)
    if row is None:
        raise HTTPException(404)
    return templates.TemplateResponse(request, "partials/caption_edit.html", {"media": row})


@app.post("/media/{media_id}/caption", response_class=HTMLResponse)
def caption_save(request: Request, media_id: int, caption: str = Form("")):
    row = db.get_media(media_id)
    if row is None:
        raise HTTPException(404)
    db.update_caption(media_id, caption.strip() or None)
    row = db.get_media(media_id)
    return templates.TemplateResponse(request, "partials/caption_display.html", {"media": row})


@app.get("/video-editor/{media_id}", response_class=HTMLResponse)
def video_editor(request: Request, media_id: int):
    row = db.get_media(media_id)
    if row is None:
        raise HTTPException(404)
    if row["media_type"] != "video":
        raise HTTPException(400, "Only videos have an editor")
    derived = db.list_derived(media_id)
    return templates.TemplateResponse(
        request, "video_editor.html",
        {"media": row, "derived": derived},
    )


@app.get("/media/{media_id}/file")
def serve_original(media_id: int):
    row = db.get_media(media_id)
    if row is None:
        raise HTTPException(404)
    return FileResponse(row["path"])


@app.get("/media/{media_id}/gallery-thumb")
def serve_gallery_thumb(media_id: int):
    """Return a small cached JPEG thumbnail suitable for the gallery grid.

    Generated once on first request, then served from disk every subsequent
    time — no FFmpeg or PIL work on cache hits.
    """
    row = db.get_media(media_id)
    if row is None:
        raise HTTPException(404)

    thumb_path = storage.gallery_thumb_path(row["sha256"])

    if not thumb_path.exists():
        if row["media_type"] == "image":
            try:
                with Image.open(row["path"]) as img:
                    img.thumbnail((320, 320))
                    img.convert("RGB").save(thumb_path, "JPEG", quality=85)
            except Exception:
                # Fall back to serving the original if thumbnail generation fails
                return FileResponse(row["path"])
        elif row["media_type"] == "video":
            # Seek 15 s in (or to the midpoint for short clips) to skip black leader frames
            t = min(15.0, (row["duration_s"] or 0.0) * 0.5)
            try:
                ffmpeg.poster_frame(Path(row["path"]), thumb_path, t=t)
            except Exception:
                raise HTTPException(500, "Could not generate video thumbnail")

    # Thumbnails are content-addressed (sha256), so they never change —
    # tell the browser to cache them indefinitely.
    return FileResponse(
        thumb_path,
        media_type="image/jpeg",
        headers={"Cache-Control": "max-age=31536000, immutable"},
    )


@app.post("/thumbnails/bulk-generate", response_class=HTMLResponse)
def bulk_generate_thumbnails(request: Request, background_tasks: BackgroundTasks):
    """Start generating timeline thumbnails for every video that is missing them."""
    with _bulk_lock:
        if _bulk_state["running"]:
            return templates.TemplateResponse(
                request, "partials/thumb_progress.html", {"state": dict(_bulk_state)}
            )

    pending = [
        dict(row) for row in db.list_media()
        if row["media_type"] == "video" and not storage.has_timeline_thumbnails(row["sha256"])
    ]
    if not pending:
        return HTMLResponse('<p class="bulk-done">All timeline thumbnails are already up to date.</p>')

    with _bulk_lock:
        _bulk_state.update(running=True, total=len(pending), done=0, errors=0)
        state_snapshot = dict(_bulk_state)

    background_tasks.add_task(_run_bulk_thumbnails, pending)
    return templates.TemplateResponse(
        request, "partials/thumb_progress.html", {"state": state_snapshot}
    )


@app.get("/thumbnails/bulk-progress", response_class=HTMLResponse)
def bulk_thumbnail_progress(request: Request):
    """Polled by HTMX while bulk generation is in progress."""
    with _bulk_lock:
        state = dict(_bulk_state)
    return templates.TemplateResponse(request, "partials/thumb_progress.html", {"state": state})


@app.post("/media/{media_id}/thumbnails/regenerate")
def regenerate_thumbnails(media_id: int):
    row = db.get_media(media_id)
    if row is None:
        raise HTTPException(404)
    if row["media_type"] != "video":
        raise HTTPException(400)
    thumb_dir = storage.thumbnails_dir(row["sha256"])
    for f in thumb_dir.glob("thumb_*.jpg"):
        f.unlink()
    ffmpeg.generate_thumbnails(Path(row["path"]), thumb_dir, interval=5.0)
    return RedirectResponse(f"/video-editor/{media_id}", status_code=303)


@app.get("/media/{media_id}/thumbnails")
def get_thumbnails(media_id: int):
    row = db.get_media(media_id)
    if row is None:
        raise HTTPException(404)
    if row["media_type"] != "video":
        raise HTTPException(400, "Only videos have thumbnails")
    thumb_dir = storage.thumbnails_dir(row["sha256"])
    existing = sorted(thumb_dir.glob("thumb_*.jpg"))
    if not existing:
        existing = ffmpeg.generate_thumbnails(Path(row["path"]), thumb_dir, interval=5.0)
    return {
        "interval": 5.0,
        "thumbnails": [
            {"index": i, "time": i * 5.0, "url": f"/media/{media_id}/thumbnail/{i}"}
            for i in range(len(existing))
        ],
    }


@app.get("/media/{media_id}/thumbnail/{index}")
def serve_thumbnail(media_id: int, index: int):
    row = db.get_media(media_id)
    if row is None:
        raise HTTPException(404)
    thumbs = sorted(storage.thumbnails_dir(row["sha256"]).glob("thumb_*.jpg"))
    if index >= len(thumbs):
        raise HTTPException(404)
    return FileResponse(thumbs[index])


@app.get("/derived/{derived_id}/file")
def serve_derived(derived_id: int):
    row = db.get_derived(derived_id)
    if row is None:
        raise HTTPException(404)
    return FileResponse(row["path"])


# ---------------------------------------------------------------------------
# Video edits
# ---------------------------------------------------------------------------

@app.post("/media/{media_id}/trim", response_class=HTMLResponse)
def do_trim(
    request: Request,
    media_id: int,
    start: float = Form(...),
    end: float = Form(...),
):
    row = _require_video(media_id)
    inp = Path(row["path"])
    out = storage.derived_path(row["sha256"], "trim", inp.suffix)
    try:
        ffmpeg.trim(inp, out, start, end)
    except RuntimeError as e:
        return _edit_error(request, row, str(e))
    db.insert_derived(media_id, str(out), "trim", json.dumps({"start": start, "end": end}))
    return _derived_list_html(request, media_id)


@app.post("/media/{media_id}/resize", response_class=HTMLResponse)
def do_resize(
    request: Request,
    media_id: int,
    width: int = Form(...),
    height: int = Form(...),
):
    row = _require_video(media_id)
    inp = Path(row["path"])
    out = storage.derived_path(row["sha256"], "resize", inp.suffix)
    try:
        ffmpeg.resize(inp, out, width, height)
    except RuntimeError as e:
        return _edit_error(request, row, str(e))
    db.insert_derived(media_id, str(out), "resize", json.dumps({"width": width, "height": height}))
    return _derived_list_html(request, media_id)


@app.post("/media/{media_id}/crop", response_class=HTMLResponse)
def do_crop(
    request: Request,
    media_id: int,
    w: int = Form(...),
    h: int = Form(...),
    x: int = Form(0),
    y: int = Form(0),
):
    row = _require_video(media_id)
    inp = Path(row["path"])
    out = storage.derived_path(row["sha256"], "crop", inp.suffix)
    try:
        ffmpeg.crop(inp, out, w, h, x, y)
    except RuntimeError as e:
        return _edit_error(request, row, str(e))
    db.insert_derived(media_id, str(out), "crop", json.dumps({"w": w, "h": h, "x": x, "y": y}))
    return _derived_list_html(request, media_id)


@app.post("/media/{media_id}/extract-frames", response_class=HTMLResponse)
def do_extract_frames(
    request: Request,
    media_id: int,
    fps: float = Form(1.0),
):
    row = _require_video(media_id)
    inp = Path(row["path"])
    out_dir = storage.derived_dir(row["sha256"], "frames")
    try:
        frames = ffmpeg.extract_frames(inp, out_dir, fps)
    except RuntimeError as e:
        return _edit_error(request, row, str(e))
    params = json.dumps({"fps": fps})
    for frame in frames:
        db.insert_derived(media_id, str(frame), "extract_frames", params)
    return _derived_list_html(request, media_id)


@app.post("/media/{media_id}/clip15", response_class=HTMLResponse)
def do_clip15(request: Request, media_id: int):
    row = _require_video(media_id)
    inp = Path(row["path"])
    duration = row["duration_s"] or 0.0
    out_dir = storage.derived_dir(row["sha256"], "clip15")
    try:
        clips = ffmpeg.clip15(inp, out_dir, duration)
    except RuntimeError as e:
        return _edit_error(request, row, str(e))
    for clip in clips:
        db.insert_derived(media_id, str(clip), "clip15", None)
    return _derived_list_html(request, media_id)


# ---------------------------------------------------------------------------
# Exports
# ---------------------------------------------------------------------------

def _fmt_filesize(n: int) -> str:
    v: float = n
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024:
            return f"{v:.0f} {unit}" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1024
    return f"{v:.2f} TB"


@app.get("/exports", response_class=HTMLResponse)
def exports_page(request: Request):
    rows = db.list_all_derived_with_parent()

    items = []
    for row in rows:
        path = Path(row["path"])
        if path.suffix.lower() not in storage.VIDEO_TYPES:
            continue
        item = dict(row)

        # File size
        try:
            item["filesize"] = _fmt_filesize(path.stat().st_size)
        except OSError:
            item["filesize"] = None

        # Friendly download filename.
        # UUID-named files (trim/resize/crop) → use operation.
        # Named files (clip15: clip_0000.mp4) → keep the stem.
        parent_stem = Path(row["parent_filename"]).stem
        stem = path.stem
        ext = path.suffix
        if re.match(r"^[0-9a-f]{32}$", stem):
            item["download_name"] = f"{parent_stem}_{row['operation']}{ext}"
        else:
            item["download_name"] = f"{parent_stem}_{stem}{ext}"

        items.append(item)

    # Group by parent video, preserving insertion order
    groups: dict[int, dict] = {}
    for item in items:
        pid = item["parent_id"]
        if pid not in groups:
            groups[pid] = {
                "parent_id": pid,
                "parent_filename": item["parent_filename"],
                "clips": [],
            }
        groups[pid]["clips"].append(item)

    return templates.TemplateResponse(
        request, "exports.html",
        {"groups": list(groups.values()), "total": len(items)},
    )


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------

@app.get("/tags", response_class=HTMLResponse)
def tags_page(request: Request):
    all_tags = db.list_tags()
    return templates.TemplateResponse(request, "tags.html", {"tags": all_tags})


@app.post("/tags", response_class=HTMLResponse)
def create_tag(request: Request, name: str = Form(...), color: str = Form("#6c63ff")):
    name = name.strip()
    if not name:
        raise HTTPException(400, "Tag name required")
    if not re.match(r"^#[0-9a-fA-F]{6}$", color):
        color = "#6c63ff"
    try:
        db.create_tag(name, color)
    except sqlite3.IntegrityError:
        raise HTTPException(409, f"Tag '{name}' already exists")
    return templates.TemplateResponse(request, "partials/tag_list.html", {"tags": db.list_tags()})


@app.delete("/tags/{tag_id}", response_class=HTMLResponse)
def delete_tag(request: Request, tag_id: int):
    if db.get_tag(tag_id) is None:
        raise HTTPException(404)
    db.delete_tag(tag_id)
    return templates.TemplateResponse(request, "partials/tag_list.html", {"tags": db.list_tags()})


@app.post("/media/{media_id}/tags/{tag_id}", response_class=HTMLResponse)
def assign_tag(request: Request, media_id: int, tag_id: int):
    if db.get_media(media_id) is None:
        raise HTTPException(404)
    if db.get_tag(tag_id) is None:
        raise HTTPException(404)
    db.add_tag_to_media(media_id, tag_id)
    return _tag_editor_response(request, media_id)


@app.delete("/media/{media_id}/tags/{tag_id}", response_class=HTMLResponse)
def remove_tag(request: Request, media_id: int, tag_id: int):
    if db.get_media(media_id) is None:
        raise HTTPException(404)
    db.remove_tag_from_media(media_id, tag_id)
    return _tag_editor_response(request, media_id)


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------

@app.delete("/media/{media_id}")
def delete_media(media_id: int):
    row = db.get_media(media_id)
    if row is None:
        raise HTTPException(404)
    p = Path(row["path"])
    if p.exists():
        p.unlink()
    db.delete_media(media_id)
    return RedirectResponse("/", status_code=303)


@app.delete("/derived/{derived_id}", response_class=HTMLResponse)
def delete_derived(request: Request, derived_id: int):
    row = db.get_derived(derived_id)
    if row is None:
        raise HTTPException(404)
    parent_id = row["parent_id"]
    p = Path(row["path"])
    if p.exists():
        p.unlink()
    db.delete_derived(derived_id)
    return _derived_list_html(request, parent_id)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _require_video(media_id: int):
    row = db.get_media(media_id)
    if row is None:
        raise HTTPException(404)
    if row["media_type"] != "video":
        raise HTTPException(400, "Only videos can be edited with FFmpeg")
    return row


def _derived_list_html(request: Request, media_id: int) -> HTMLResponse:
    derived = db.list_derived(media_id)
    return templates.TemplateResponse(
        request, "partials/derived_list.html",
        {"derived": derived, "media_id": media_id},
    )


def _tag_editor_response(request: Request, media_id: int) -> HTMLResponse:
    row = db.get_media(media_id)
    media_tags = db.get_tags_for_media(media_id)
    all_tags = db.list_tags()
    assigned_ids = {t["id"] for t in media_tags}
    unassigned_tags = [t for t in all_tags if t["id"] not in assigned_ids]
    return templates.TemplateResponse(
        request, "partials/tag_editor.html",
        {"media": row, "media_tags": media_tags, "unassigned_tags": unassigned_tags},
    )


def _edit_error(request: Request, row, message: str) -> HTMLResponse:
    derived = db.list_derived(row["id"])
    return templates.TemplateResponse(
        request, "video_editor.html",
        {"media": row, "derived": derived, "error": message},
        status_code=500,
    )
