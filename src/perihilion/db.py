import sqlite3
from pathlib import Path

DB_PATH = Path("perihilion.db")

_DDL = """
CREATE TABLE IF NOT EXISTS media (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    filename    TEXT    NOT NULL,
    media_type  TEXT    NOT NULL CHECK(media_type IN ('image','video')),
    sha256      TEXT    NOT NULL UNIQUE,
    path        TEXT    NOT NULL,
    duration_s  REAL,
    width       INTEGER,
    height      INTEGER,
    caption     TEXT,
    created_at  TEXT    DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS derived (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_id   INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    path        TEXT    NOT NULL,
    operation   TEXT    NOT NULL,
    params      TEXT,
    created_at  TEXT    DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS tags (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT    NOT NULL UNIQUE COLLATE NOCASE,
    color      TEXT    NOT NULL DEFAULT '#6c63ff',
    created_at TEXT    DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS media_tags (
    media_id   INTEGER NOT NULL REFERENCES media(id) ON DELETE CASCADE,
    tag_id     INTEGER NOT NULL REFERENCES tags(id)  ON DELETE CASCADE,
    PRIMARY KEY (media_id, tag_id)
);
"""


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(_DDL)
        try:
            conn.execute("ALTER TABLE media ADD COLUMN caption TEXT")
        except sqlite3.OperationalError:
            pass  # column already exists


def insert_media(filename: str, media_type: str, sha256: str, path: str,
                 duration_s: float | None, width: int | None, height: int | None) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO media (filename, media_type, sha256, path, duration_s, width, height) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (filename, media_type, sha256, path, duration_s, width, height),
        )
        return cur.lastrowid  # type: ignore[return-value]  # sqlite3 stub types lastrowid as int|None but INSERT always sets it


def find_by_sha256(sha256: str) -> sqlite3.Row | None:
    with get_conn() as conn:
        return conn.execute("SELECT * FROM media WHERE sha256 = ?", (sha256,)).fetchone()


def get_media(media_id: int) -> sqlite3.Row | None:
    with get_conn() as conn:
        return conn.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()


def list_media() -> list[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute("SELECT * FROM media ORDER BY created_at DESC").fetchall()


def list_media_with_derived_count(
    media_type: str | None = None,
    tag_ids: list[int] | None = None,
    sort: str = "newest",
) -> list[sqlite3.Row]:
    order = {"newest": "m.created_at DESC", "oldest": "m.created_at ASC", "name": "m.filename COLLATE NOCASE ASC"}.get(sort, "m.created_at DESC")
    filters: list[str] = []
    params: list = []
    if media_type in ("image", "video"):
        filters.append("m.media_type = ?")
        params.append(media_type)
    if tag_ids:
        placeholders = ",".join("?" * len(tag_ids))
        filters.append(
            f"m.id IN (SELECT media_id FROM media_tags WHERE tag_id IN ({placeholders}) GROUP BY media_id HAVING COUNT(DISTINCT tag_id) = ?)"
        )
        params.extend(tag_ids)
        params.append(len(tag_ids))
    where = ("WHERE " + " AND ".join(filters)) if filters else ""
    with get_conn() as conn:
        return conn.execute(
            f"""
            SELECT m.*, COUNT(DISTINCT d.id) AS derived_count,
                   json_group_array(json_object('id', t.id, 'name', t.name, 'color', t.color))
                   FILTER (WHERE t.id IS NOT NULL) AS tags_json
            FROM media m
            LEFT JOIN derived d ON d.parent_id = m.id
            LEFT JOIN media_tags mt ON mt.media_id = m.id
            LEFT JOIN tags t ON t.id = mt.tag_id
            {where}
            GROUP BY m.id
            ORDER BY {order}
            """,
            params,
        ).fetchall()


def update_caption(media_id: int, caption: str | None) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE media SET caption = ? WHERE id = ?", (caption or None, media_id))


def delete_media(media_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM media WHERE id = ?", (media_id,))


def insert_derived(parent_id: int, path: str, operation: str, params: str | None) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO derived (parent_id, path, operation, params) VALUES (?, ?, ?, ?)",
            (parent_id, path, operation, params),
        )
        return cur.lastrowid  # type: ignore[return-value]


def get_derived(derived_id: int) -> sqlite3.Row | None:
    with get_conn() as conn:
        return conn.execute("SELECT * FROM derived WHERE id = ?", (derived_id,)).fetchone()


def list_derived(parent_id: int) -> list[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute(
            "SELECT * FROM derived WHERE parent_id = ? ORDER BY created_at DESC",
            (parent_id,),
        ).fetchall()


def delete_derived(derived_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM derived WHERE id = ?", (derived_id,))


def list_all_derived_with_parent() -> list[sqlite3.Row]:
    """Return every derived item joined with its parent's filename, newest first."""
    with get_conn() as conn:
        return conn.execute(
            """
            SELECT d.*, m.filename AS parent_filename
            FROM derived d
            JOIN media m ON m.id = d.parent_id
            ORDER BY m.filename COLLATE NOCASE, d.created_at DESC
            """,
        ).fetchall()


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------

def create_tag(name: str, color: str) -> int:
    with get_conn() as conn:
        cur = conn.execute("INSERT INTO tags (name, color) VALUES (?, ?)", (name.strip(), color))
        return cur.lastrowid  # type: ignore[return-value]


def list_tags() -> list[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute("SELECT * FROM tags ORDER BY name COLLATE NOCASE").fetchall()


def get_tag(tag_id: int) -> sqlite3.Row | None:
    with get_conn() as conn:
        return conn.execute("SELECT * FROM tags WHERE id = ?", (tag_id,)).fetchone()


def delete_tag(tag_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))


def get_tags_for_media(media_id: int) -> list[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute(
            "SELECT t.* FROM tags t JOIN media_tags mt ON mt.tag_id = t.id WHERE mt.media_id = ? ORDER BY t.name COLLATE NOCASE",
            (media_id,),
        ).fetchall()


def add_tag_to_media(media_id: int, tag_id: int) -> None:
    with get_conn() as conn:
        conn.execute("INSERT OR IGNORE INTO media_tags (media_id, tag_id) VALUES (?, ?)", (media_id, tag_id))


def remove_tag_from_media(media_id: int, tag_id: int) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM media_tags WHERE media_id = ? AND tag_id = ?", (media_id, tag_id))
