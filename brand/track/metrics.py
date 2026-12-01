"""Stage 9: import your own post metrics and compare patterns against your median.

Input is the CSV you can export from X Analytics (Content tab). Column names
vary between exports, so headers are matched by alias. Every import is kept as
a snapshot; reports use the latest snapshot per post.

At 3-5 posts a week, treat this as a monthly read-through, not statistics.
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from pathlib import Path
from statistics import median

from brand.collect.manual import status_id_from_url
from brand.db import Database, now_iso

COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "x_post_id": ("post id", "tweet id", "id"),
    "url": ("post link", "tweet permalink", "permalink", "link", "url"),
    "text": ("post text", "tweet text", "text"),
    "post_date": ("date", "time", "created at", "post date"),
    "impressions": ("impressions", "views"),
    "likes": ("likes",),
    "replies": ("replies",),
    "reposts": ("reposts", "retweets"),
    "bookmarks": ("bookmarks",),
    "profile_visits": ("profile visits", "user profile clicks"),
    "new_follows": ("new follows", "follows"),
    "engagements": ("engagements",),
}

INT_FIELDS = {"impressions", "likes", "replies", "reposts", "bookmarks", "profile_visits", "new_follows", "engagements"}


def _norm(h: str) -> str:
    return re.sub(r"\s+", " ", h.strip().lower().lstrip("﻿"))


def _to_int(v: str | None) -> int | None:
    if v is None:
        return None
    v = v.strip().replace(",", "")
    if not v or v == "-":
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


def map_columns(headers: list[str]) -> dict[str, str]:
    normalized = {_norm(h): h for h in headers}
    mapping: dict[str, str] = {}
    for field_name, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if alias in normalized:
                mapping[field_name] = normalized[alias]
                break
    return mapping


def import_csv(db: Database, path: Path) -> tuple[int, list[str]]:
    """Returns (rows imported, warnings)."""
    warnings: list[str] = []
    captured = now_iso()
    count = 0
    with Path(path).open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        mapping = map_columns(reader.fieldnames or [])
        if "x_post_id" not in mapping and "url" not in mapping:
            raise ValueError(
                f"Couldn't find a post id or post link column in {path.name}. "
                f"Columns found: {', '.join(reader.fieldnames or [])}"
            )
        for lineno, row in enumerate(reader, start=2):
            pid = row.get(mapping.get("x_post_id", ""), "") or ""
            pid = pid.strip().lstrip("'")
            if not pid.isdigit():
                pid = status_id_from_url(row.get(mapping.get("url", ""), "")) or ""
            if not pid:
                warnings.append(f"line {lineno}: no post id, skipped")
                continue
            record = {"x_post_id": pid, "captured_at": captured}
            for field_name, col in mapping.items():
                if field_name in ("x_post_id", "url"):
                    continue
                val = row.get(col)
                record[field_name] = _to_int(val) if field_name in INT_FIELDS else (val or None)
            db.add_metric(record)
            count += 1
    db.commit()
    return count, warnings


def _rate(m) -> float | None:
    imp = m["impressions"]
    if not imp:
        return None
    eng = m["engagements"]
    if eng is None:
        eng = (m["likes"] or 0) + (m["replies"] or 0) + (m["reposts"] or 0) + (m["bookmarks"] or 0)
    return eng / imp


def build_metrics_report(db: Database) -> dict:
    latest = {m["x_post_id"]: m for m in db.latest_metrics()}
    published = {p["x_post_id"]: p for p in db.list_published()}

    all_imps = [m["impressions"] for m in latest.values() if m["impressions"] is not None]
    all_rates = [r for r in (_rate(m) for m in latest.values()) if r is not None]
    baseline = {
        "posts": len(latest),
        "median_impressions": median(all_imps) if all_imps else None,
        "median_engagement_rate": round(median(all_rates), 4) if all_rates else None,
    }

    groups: dict[str, dict[str, list]] = {"hook_type": defaultdict(list), "structure": defaultdict(list), "format": defaultdict(list)}
    tracked = []
    for pid, p in published.items():
        m = latest.get(pid)
        if m is None:
            continue
        row = {
            "x_post_id": pid, "hook_type": p["hook_type"], "structure": p["structure"], "format": p["format"],
            "impressions": m["impressions"], "rate": _rate(m), "text": p["text"][:80],
        }
        tracked.append(row)
        for dim in groups:
            if p[dim]:
                groups[dim][p[dim]].append(row)

    def summarize(rows: list[dict]) -> dict:
        imps = [r["impressions"] for r in rows if r["impressions"] is not None]
        rates = [r["rate"] for r in rows if r["rate"] is not None]
        med_imp = median(imps) if imps else None
        med_rate = median(rates) if rates else None
        return {
            "posts": len(rows),
            "median_impressions": med_imp,
            "median_engagement_rate": round(med_rate, 4) if med_rate is not None else None,
            "vs_baseline_impressions": round(med_imp / baseline["median_impressions"], 2)
            if med_imp is not None and baseline["median_impressions"] else None,
        }

    return {
        "baseline": baseline,
        "tracked_posts": len(tracked),
        "published_without_metrics": [pid for pid in published if pid not in latest],
        "by": {dim: {label: summarize(rows) for label, rows in g.items()} for dim, g in groups.items()},
    }
