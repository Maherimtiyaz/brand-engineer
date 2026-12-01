"""Collector interface: anything that produces creator posts.

Swap the data source (manual paste, JSONL file, X API) without touching the
rest of the pipeline.
"""
from __future__ import annotations

from typing import Protocol

from brand.db import Database
from brand.models import PostIn


class Collector(Protocol):
    name: str

    def fetch(self) -> list[PostIn]: ...


def store(db: Database, posts: list[PostIn]) -> tuple[int, int]:
    """Save posts. Returns (new, updated)."""
    new = updated = 0
    for post in posts:
        _, created = db.add_post(post)
        if created:
            new += 1
        else:
            updated += 1
    return new, updated
