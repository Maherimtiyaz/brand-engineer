"""Manual collection: import JSONL files or add a single post by hand.

The JSONL importer accepts several field names for the same thing, so older
files such as data/creator_research/sample.jsonl import without conversion.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from brand.models import PostIn

FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "creator": ("creator", "author", "handle", "username", "user", "account"),
    "text": ("text", "content", "post", "body", "tweet", "full_text"),
    "url": ("url", "link", "permalink", "source_url"),
    "published_at": ("published_at", "date", "created_at", "posted_at", "timestamp"),
    "topic": ("topic", "topics", "category"),
    "likes": ("likes", "like_count", "favorite_count", "favorites"),
    "reposts": ("reposts", "retweets", "retweet_count", "repost_count"),
    "replies": ("replies", "reply_count"),
    "views": ("views", "impressions", "impression_count", "view_count"),
    "bookmarks": ("bookmarks", "bookmark_count"),
}

STATUS_ID = re.compile(r"/status(?:es)?/(\d+)")


def _pick(record: dict, field: str):
    lowered = {str(k).lower(): v for k, v in record.items()}
    for alias in FIELD_ALIASES[field]:
        value = lowered.get(alias)
        if value not in (None, ""):
            return value
    return None


def _to_int(value) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip().replace(",", "").lower()
    mult = 1
    if s.endswith("k"):
        mult, s = 1_000, s[:-1]
    elif s.endswith("m"):
        mult, s = 1_000_000, s[:-1]
    try:
        return int(float(s) * mult)
    except ValueError:
        return None


def status_id_from_url(url: str | None) -> str | None:
    if not url:
        return None
    m = STATUS_ID.search(url)
    return m.group(1) if m else None


def parse_record(record: dict, source: str = "manual") -> PostIn:
    creator = _pick(record, "creator")
    text = _pick(record, "text")
    if not creator or not text:
        raise ValueError("record needs a creator and a text field")
    topic = _pick(record, "topic")
    if isinstance(topic, list):
        topic = ", ".join(str(t) for t in topic)
    url = _pick(record, "url")
    return PostIn(
        creator=str(creator).strip().lstrip("@"),
        text=str(text).strip(),
        url=url,
        published_at=str(_pick(record, "published_at")) if _pick(record, "published_at") else None,
        topic=topic,
        likes=_to_int(_pick(record, "likes")),
        reposts=_to_int(_pick(record, "reposts")),
        replies=_to_int(_pick(record, "replies")),
        views=_to_int(_pick(record, "views")),
        bookmarks=_to_int(_pick(record, "bookmarks")),
        source=str(record.get("source_type") or record.get("collector") or source),
        external_id=status_id_from_url(url),
    )


class JsonlCollector:
    name = "jsonl"

    def __init__(self, path: Path):
        self.path = Path(path)
        self.errors: list[str] = []

    def fetch(self) -> list[PostIn]:
        posts: list[PostIn] = []
        for lineno, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), start=1):
            line = line.strip()
            if not line or line.startswith("//"):
                continue
            try:
                posts.append(parse_record(json.loads(line), source="import"))
            except (json.JSONDecodeError, ValueError) as e:
                self.errors.append(f"{self.path.name}:{lineno}: {e}")
        return posts


def manual_post(
    *, creator: str, text: str, url: str | None = None, published_at: str | None = None,
    likes: int | None = None, reposts: int | None = None, replies: int | None = None,
    views: int | None = None, bookmarks: int | None = None, topic: str | None = None,
) -> PostIn:
    return PostIn(
        creator=creator.strip().lstrip("@"), text=text.strip(), url=url, published_at=published_at,
        likes=likes, reposts=reposts, replies=replies, views=views, bookmarks=bookmarks,
        topic=topic, source="manual", external_id=status_id_from_url(url),
    )


def creator_from_url(url: str) -> str | None:
    m = re.search(r"(?:x|twitter)\.com/([^/]+)/status", url)
    return m.group(1) if m else None
