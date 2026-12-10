"""SQLite store for every pipeline stage.

Tables:
  posts        creator posts (stage 1)
  annotations  one row per post per taxonomy version (stage 2)
  ideas        candidate and reviewed ideas (stages 4-6)
  drafts       written post variants (stage 7)
  published    what you actually posted (stage 8)
  metrics      metric snapshots for your own posts (stage 9)
  topics       daily tech/AI news items that drafts are written about
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from brand.models import Annotation, Draft, Idea, Post, PostIn

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id            TEXT PRIMARY KEY,
    seq           INTEGER NOT NULL UNIQUE,
    creator       TEXT NOT NULL,
    text          TEXT NOT NULL,
    url           TEXT UNIQUE,
    published_at  TEXT,
    topic         TEXT,
    likes         INTEGER,
    reposts       INTEGER,
    replies       INTEGER,
    views         INTEGER,
    bookmarks     INTEGER,
    source        TEXT NOT NULL DEFAULT 'manual',
    external_id   TEXT,
    content_hash  TEXT NOT NULL UNIQUE,
    collected_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_posts_creator ON posts(creator);

CREATE TABLE IF NOT EXISTS annotations (
    post_id           TEXT NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    taxonomy_version  INTEGER NOT NULL,
    hook_type         TEXT NOT NULL,
    structure         TEXT NOT NULL,
    value_type        TEXT NOT NULL,
    depth             TEXT NOT NULL,
    format            TEXT NOT NULL,
    topic             TEXT,
    pattern           TEXT,
    model             TEXT,
    created_at        TEXT NOT NULL,
    PRIMARY KEY (post_id, taxonomy_version)
);

CREATE TABLE IF NOT EXISTS ideas (
    id          TEXT PRIMARY KEY,
    status      TEXT NOT NULL,
    score       REAL,
    created_at  TEXT NOT NULL,
    data        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS drafts (
    id          TEXT PRIMARY KEY,
    idea_id     TEXT NOT NULL REFERENCES ideas(id),
    created_at  TEXT NOT NULL,
    data        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS published (
    x_post_id     TEXT PRIMARY KEY,
    url           TEXT,
    draft_id      TEXT,
    idea_id       TEXT,
    text          TEXT NOT NULL,
    hook_type     TEXT,
    structure     TEXT,
    format        TEXT,
    published_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS metrics (
    x_post_id       TEXT NOT NULL,
    captured_at     TEXT NOT NULL,
    post_date       TEXT,
    text            TEXT,
    impressions     INTEGER,
    likes           INTEGER,
    replies         INTEGER,
    reposts         INTEGER,
    bookmarks       INTEGER,
    profile_visits  INTEGER,
    new_follows     INTEGER,
    engagements     INTEGER,
    PRIMARY KEY (x_post_id, captured_at)
);

CREATE TABLE IF NOT EXISTS topics (
    id              TEXT PRIMARY KEY,
    seq             INTEGER NOT NULL UNIQUE,
    source          TEXT NOT NULL,
    title           TEXT NOT NULL,
    url             TEXT NOT NULL UNIQUE,
    summary         TEXT,
    score           INTEGER NOT NULL DEFAULT 0,
    comments        INTEGER NOT NULL DEFAULT 0,
    published_at    TEXT,
    discussion_url  TEXT,
    status          TEXT NOT NULL DEFAULT 'new',  -- new | drafted | skipped
    fetched_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_topics_status ON topics(status, fetched_at);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def content_hash(creator: str, text: str) -> str:
    norm = re.sub(r"\s+", " ", text.strip().lower())
    return hashlib.sha256(f"{creator.strip().lstrip('@').lower()}|{norm}".encode()).hexdigest()[:24]


def post_id_for(seq: int) -> str:
    return f"p_{seq:03d}"


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------- posts --

    def add_post(self, post: PostIn) -> tuple[str, bool]:
        """Insert a post. Returns (post_id, created).

        A post already stored (same URL, or same creator and text) is not
        duplicated; its engagement numbers are refreshed instead.
        """
        creator = post.creator.strip().lstrip("@")
        chash = content_hash(creator, post.text)
        existing = None
        if post.url:
            existing = self.conn.execute("SELECT id FROM posts WHERE url = ?", (post.url,)).fetchone()
        if existing is None:
            existing = self.conn.execute(
                "SELECT id FROM posts WHERE content_hash = ?", (chash,)
            ).fetchone()
        if existing is not None:
            self.conn.execute(
                """UPDATE posts SET
                     likes = COALESCE(?, likes), reposts = COALESCE(?, reposts),
                     replies = COALESCE(?, replies), views = COALESCE(?, views),
                     bookmarks = COALESCE(?, bookmarks)
                   WHERE id = ?""",
                (post.likes, post.reposts, post.replies, post.views, post.bookmarks, existing["id"]),
            )
            self.conn.commit()
            return existing["id"], False

        seq = self.conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM posts").fetchone()[0]
        pid = post_id_for(seq)
        self.conn.execute(
            """INSERT INTO posts (id, seq, creator, text, url, published_at, topic, likes,
                 reposts, replies, views, bookmarks, source, external_id, content_hash, collected_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                pid, seq, creator, post.text.strip(), post.url, post.published_at, post.topic,
                post.likes, post.reposts, post.replies, post.views, post.bookmarks,
                post.source, post.external_id, chash, now_iso(),
            ),
        )
        self.conn.commit()
        return pid, True

    def get_posts(self, ids: Iterable[str]) -> dict[str, Post]:
        ids = list(dict.fromkeys(ids))
        if not ids:
            return {}
        marks = ",".join("?" * len(ids))
        rows = self.conn.execute(f"SELECT * FROM posts WHERE id IN ({marks})", ids).fetchall()
        return {r["id"]: _row_to_post(r) for r in rows}

    def list_posts(self, creator: str | None = None) -> list[Post]:
        if creator:
            rows = self.conn.execute(
                "SELECT * FROM posts WHERE creator = ? ORDER BY seq", (creator.lstrip("@"),)
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM posts ORDER BY seq").fetchall()
        return [_row_to_post(r) for r in rows]

    def latest_external_id(self, creator: str) -> str | None:
        row = self.conn.execute(
            """SELECT external_id FROM posts WHERE creator = ? AND external_id IS NOT NULL
               ORDER BY CAST(external_id AS INTEGER) DESC LIMIT 1""",
            (creator.lstrip("@"),),
        ).fetchone()
        return row["external_id"] if row else None

    def count(self, table: str) -> int:
        assert table in {"posts", "annotations", "ideas", "drafts", "published", "metrics"}
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]

    # ------------------------------------------------------- annotations --

    def posts_needing_annotation(self, taxonomy_version: int, redo: bool = False) -> list[Post]:
        if redo:
            return self.list_posts()
        rows = self.conn.execute(
            """SELECT p.* FROM posts p
               LEFT JOIN annotations a ON a.post_id = p.id AND a.taxonomy_version = ?
               WHERE a.post_id IS NULL ORDER BY p.seq""",
            (taxonomy_version,),
        ).fetchall()
        return [_row_to_post(r) for r in rows]

    def save_annotation(self, ann: Annotation) -> None:
        self.conn.execute(
            """INSERT OR REPLACE INTO annotations (post_id, taxonomy_version, hook_type, structure,
                 value_type, depth, format, topic, pattern, model, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                ann.post_id, ann.taxonomy_version, ann.hook_type, ann.structure, ann.value_type,
                ann.depth, ann.format, ann.topic, ann.pattern, ann.model, now_iso(),
            ),
        )
        self.conn.commit()

    def annotated_posts(self, taxonomy_version: int) -> list[tuple[Post, Annotation]]:
        rows = self.conn.execute(
            """SELECT p.*, a.hook_type, a.structure, a.value_type, a.depth, a.format,
                      a.topic AS a_topic, a.pattern, a.model, a.taxonomy_version
               FROM posts p JOIN annotations a ON a.post_id = p.id
               WHERE a.taxonomy_version = ? ORDER BY p.seq""",
            (taxonomy_version,),
        ).fetchall()
        out = []
        for r in rows:
            ann = Annotation(
                post_id=r["id"], hook_type=r["hook_type"], structure=r["structure"],
                value_type=r["value_type"], depth=r["depth"], format=r["format"],
                topic=r["a_topic"] or "", pattern=r["pattern"] or "", model=r["model"] or "",
                taxonomy_version=r["taxonomy_version"],
            )
            out.append((_row_to_post(r), ann))
        return out

    # ------------------------------------------------------------- ideas --

    def save_idea(self, idea: Idea) -> None:
        if not idea.created_at:
            idea.created_at = now_iso()
        score = idea.critique.score if idea.critique else None
        self.conn.execute(
            "INSERT OR REPLACE INTO ideas (id, status, score, created_at, data) VALUES (?, ?, ?, ?, ?)",
            (idea.id, idea.status, score, idea.created_at, idea.model_dump_json()),
        )
        self.conn.commit()

    def get_idea(self, idea_id: str) -> Idea | None:
        row = self.conn.execute("SELECT data FROM ideas WHERE id = ?", (idea_id,)).fetchone()
        return Idea.model_validate_json(row["data"]) if row else None

    def list_ideas(self, status: str | None = None) -> list[Idea]:
        if status:
            rows = self.conn.execute(
                "SELECT data FROM ideas WHERE status = ? ORDER BY created_at DESC, score DESC", (status,)
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT data FROM ideas ORDER BY created_at DESC, score DESC").fetchall()
        return [Idea.model_validate_json(r["data"]) for r in rows]

    def idea_ids_with_prefix(self, prefix: str) -> list[str]:
        rows = self.conn.execute("SELECT id FROM ideas WHERE id LIKE ?", (prefix + "%",)).fetchall()
        return [r["id"] for r in rows]

    def set_idea_status(self, idea_id: str, status: str, reason: str | None = None) -> Idea:
        idea = self.get_idea(idea_id)
        if idea is None:
            raise KeyError(f"No idea with id {idea_id}")
        idea.status = status  # type: ignore[assignment]
        if reason is not None:
            idea.reject_reason = reason
        self.save_idea(idea)
        return idea

    def rejection_reasons(self, limit: int = 20) -> list[str]:
        rows = self.conn.execute(
            "SELECT data FROM ideas WHERE status = 'rejected' ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        reasons = []
        for r in rows:
            idea = Idea.model_validate_json(r["data"])
            if idea.reject_reason:
                reasons.append(f"'{idea.hook}' -> {idea.reject_reason}")
        return reasons

    # ------------------------------------------------------------ drafts --

    def save_draft(self, draft: Draft) -> None:
        if not draft.created_at:
            draft.created_at = now_iso()
        self.conn.execute(
            "INSERT OR REPLACE INTO drafts (id, idea_id, created_at, data) VALUES (?, ?, ?, ?)",
            (draft.id, draft.idea_id, draft.created_at, draft.model_dump_json()),
        )
        self.conn.commit()

    def get_draft(self, draft_id: str) -> Draft | None:
        row = self.conn.execute("SELECT data FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        return Draft.model_validate_json(row["data"]) if row else None

    def list_drafts(self) -> list[Draft]:
        rows = self.conn.execute("SELECT data FROM drafts ORDER BY created_at DESC").fetchall()
        return [Draft.model_validate_json(r["data"]) for r in rows]

    def next_draft_id(self, idea_id: str) -> str:
        n = self.conn.execute("SELECT COUNT(*) FROM drafts WHERE idea_id = ?", (idea_id,)).fetchone()[0]
        return f"d_{idea_id.removeprefix('i_')}_{n + 1}"

    # --------------------------------------------------------- published --

    def record_published(
        self, *, x_post_id: str, url: str | None, text: str, draft_id: str | None,
        idea: Idea | None, published_at: str | None = None, fmt: str | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT OR REPLACE INTO published (x_post_id, url, draft_id, idea_id, text, hook_type,
                 structure, format, published_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                x_post_id, url, draft_id, idea.id if idea else None, text,
                idea.hook_type if idea else None, idea.structure if idea else None,
                fmt or (idea.format if idea else None), published_at or now_iso(),
            ),
        )
        self.conn.commit()

    def list_published(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM published ORDER BY published_at DESC").fetchall()

    # ------------------------------------------------------------ topics --

    def add_topics(self, items) -> int:
        """Insert new topics (by URL); refresh score and comments of known ones. Returns how many were new."""
        new = 0
        for t in items:
            row = self.conn.execute("SELECT id FROM topics WHERE url = ?", (t.url,)).fetchone()
            if row:
                self.conn.execute("UPDATE topics SET score = MAX(score, ?), comments = MAX(comments, ?) WHERE id = ?",
                                  (t.score, t.comments, row["id"]))
                continue
            seq = (self.conn.execute("SELECT MAX(seq) FROM topics").fetchone()[0] or 0) + 1
            self.conn.execute(
                """INSERT INTO topics (id, seq, source, title, url, summary, score, comments, published_at,
                     discussion_url, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (f"t_{seq:03d}", seq, t.source, t.title, t.url, t.summary, t.score, t.comments,
                 t.published_at, t.discussion_url, now_iso()),
            )
            new += 1
        self.conn.commit()
        return new

    def list_topics(self, status: str | None = "new", days: int = 3) -> list[dict]:
        sql = "SELECT * FROM topics WHERE fetched_at >= strftime('%Y-%m-%dT%H:%M:%S', 'now', ?)"
        args: list = [f"-{days} days"]
        if status:
            sql += " AND status = ?"
            args.append(status)
        return [dict(r) for r in self.conn.execute(sql + " ORDER BY seq DESC", args).fetchall()]

    def get_topic(self, topic_id: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM topics WHERE id = ?", (topic_id,)).fetchone()
        return dict(row) if row else None

    def set_topic_status(self, topic_id: str, status: str) -> None:
        self.conn.execute("UPDATE topics SET status = ? WHERE id = ?", (status, topic_id))
        self.conn.commit()

    def update_draft(self, draft: Draft) -> None:
        self.conn.execute("UPDATE drafts SET data = ? WHERE id = ?", (draft.model_dump_json(), draft.id))
        self.conn.commit()

    # ----------------------------------------------------------- metrics --

    def add_metric(self, row: dict) -> None:
        cols = [
            "x_post_id", "captured_at", "post_date", "text", "impressions", "likes", "replies",
            "reposts", "bookmarks", "profile_visits", "new_follows", "engagements",
        ]
        self.conn.execute(
            f"INSERT OR REPLACE INTO metrics ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
            [row.get(c) for c in cols],
        )

    def commit(self) -> None:
        self.conn.commit()

    def latest_metrics(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT m.* FROM metrics m
               JOIN (SELECT x_post_id, MAX(captured_at) AS mc FROM metrics GROUP BY x_post_id) last
                 ON last.x_post_id = m.x_post_id AND last.mc = m.captured_at"""
        ).fetchall()


def _row_to_post(r: sqlite3.Row) -> Post:
    return Post(
        id=r["id"], creator=r["creator"], text=r["text"], url=r["url"],
        published_at=r["published_at"], topic=r["topic"], likes=r["likes"], reposts=r["reposts"],
        replies=r["replies"], views=r["views"], bookmarks=r["bookmarks"], source=r["source"],
        external_id=r["external_id"],
    )


def json_dumps(obj) -> str:
    return json.dumps(obj, indent=2, ensure_ascii=False)
