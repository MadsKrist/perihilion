import subprocess
from pathlib import Path


def _run(*args: str) -> None:
    result = subprocess.run(["ffmpeg", "-y", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg failed:\n{result.stderr}")


def probe(path: Path) -> dict:
    """Return basic video metadata via ffprobe."""
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-select_streams", "v:0",
            "-show_entries", "stream=width,height,duration",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1",
            str(path),
        ],
        capture_output=True, text=True,
    )
    info: dict = {}
    for line in result.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            info[k.strip()] = v.strip()
    # format duration overrides stream duration when available
    try:
        info["duration"] = float(info.get("duration", 0))
    except ValueError:
        info["duration"] = 0.0
    try:
        info["width"] = int(info.get("width", 0))
        info["height"] = int(info.get("height", 0))
    except ValueError:
        info["width"] = info["height"] = 0
    return info


def trim(inp: Path, out: Path, start: float, end: float) -> None:
    _run("-ss", str(start), "-to", str(end), "-i", str(inp), "-c", "copy", str(out))


def resize(inp: Path, out: Path, width: int, height: int) -> None:
    # Use -2 to keep aspect ratio if one dim is 0; otherwise scale to exact size
    scale = f"{width}:{height}"
    _run("-i", str(inp), "-vf", f"scale={scale}", str(out))


def crop(inp: Path, out: Path, w: int, h: int, x: int, y: int) -> None:
    _run("-i", str(inp), "-vf", f"crop={w}:{h}:{x}:{y}", str(out))


def extract_frames(inp: Path, out_dir: Path, fps: float) -> list[Path]:
    pattern = str(out_dir / "frame_%04d.jpg")
    _run("-i", str(inp), "-vf", f"fps={fps}", pattern)
    return sorted(out_dir.glob("frame_*.jpg"))


def poster_frame(inp: Path, out: Path, t: float = 0.0) -> None:
    """Extract a single frame at time *t* seconds, scaled to 320 px wide."""
    _run(
        "-ss", str(t),
        "-i", str(inp),
        "-vframes", "1",
        "-vf", "scale=320:-2:force_original_aspect_ratio=decrease",
        "-q:v", "5",
        str(out),
    )


def generate_thumbnails(inp: Path, out_dir: Path, interval: float = 5.0) -> list[Path]:
    """Extract one frame every `interval` seconds, 120×68 px JPEG."""
    pattern = str(out_dir / "thumb_%04d.jpg")
    _run(
        "-i", str(inp),
        "-vf", f"fps=1/{interval},scale=180:102:force_original_aspect_ratio=decrease,pad=180:102:(ow-iw)/2:(oh-ih)/2",
        "-q:v", "5",
        pattern,
    )
    return sorted(out_dir.glob("thumb_*.jpg"))


def clip15(inp: Path, out_dir: Path, duration: float) -> list[Path]:
    """Split video into 15-second segments."""
    ext = inp.suffix
    outputs: list[Path] = []
    segment = 0
    while segment * 15 < duration:
        start = segment * 15
        out = out_dir / f"clip_{segment:04d}{ext}"
        _run("-ss", str(start), "-t", "15", "-i", str(inp), "-c", "copy", str(out))
        if out.exists() and out.stat().st_size > 0:
            outputs.append(out)
        segment += 1
    return outputs
