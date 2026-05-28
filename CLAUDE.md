# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

`perihilion` is a Python 3.13+ CLI application managed with [uv](https://docs.astral.sh/uv/).

## Commands

```bash
# Install dependencies and set up virtualenv
uv sync

# Run the dev server (http://127.0.0.1:8000, hot-reload on)
uv run perihilion

# Type-check
uv run pyright src/

# Add a dependency
uv add <package>
```

FFmpeg must be installed on the system: `winget install ffmpeg`

## Stack notes

- Starlette 1.0.0 changed `TemplateResponse` — `request` is the first arg, context dict does NOT include `request`:
  `templates.TemplateResponse(request, "template.html", {"key": val})`
- SQLite DB is created as `perihilion.db` in the working directory on first run.

## Architecture

- Source lives under `src/perihilion/` (src layout).
- The CLI entry point is `perihilion:main` (defined in `src/perihilion/__init__.py`), registered as the `perihilion` script in `pyproject.toml`.
