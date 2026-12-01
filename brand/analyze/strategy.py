"""Stage 3: turn annotations into a strategy report. Pure Python, no LLM.

How "what works" is measured:
  engagement = likes + 2*reposts + 2*replies (+ bookmarks when present)
  score      = engagement / that creator's median engagement

Dividing by the creator's own median stops big accounts from dominating:
a score of 2.0 means "twice as good as this creator usually does".
Creators need at least MIN_POSTS_PER_CREATOR posts with metrics to be scored.
Scored posts are split into top and bottom thirds, and each label's share in
the top third is compared with its share overall (lift).
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median

from brand.analyze.taxonomy import DIMENSIONS, TAXONOMY_VERSION
from brand.db import Database, now_iso
from brand.models import Annotation, Post

MIN_POSTS_PER_CREATOR = 3


def engagement(post: Post) -> float | None:
    if post.likes is None and post.reposts is None and post.replies is None:
        return None
    return (post.likes or 0) + 2 * (post.reposts or 0) + 2 * (post.replies or 0) + (post.bookmarks or 0)


def relative_scores(posts: list[Post]) -> dict[str, float]:
    """post_id -> engagement relative to its creator's median."""
    by_creator: dict[str, list[tuple[str, float]]] = defaultdict(list)
    for p in posts:
        e = engagement(p)
        if e is not None:
            by_creator[p.creator].append((p.id, e))
    scores: dict[str, float] = {}
    for items in by_creator.values():
        if len(items) < MIN_POSTS_PER_CREATOR:
            continue
        med = median(e for _, e in items)
        if med <= 0:
            continue
        for pid, e in items:
            scores[pid] = round(e / med, 3)
    return scores


def _shares(anns: list[Annotation], dim: str) -> dict[str, float]:
    if not anns:
        return {}
    counts = Counter(getattr(a, dim) for a in anns)
    return {k: round(v / len(anns), 3) for k, v in counts.items()}


def build_report(db: Database, top_n_patterns: int = 5, examples_per_pattern: int = 2) -> dict:
    rows = db.annotated_posts(TAXONOMY_VERSION)
    posts = [p for p, _ in rows]
    ann_by_id = {a.post_id: a for _, a in rows}
    scores = relative_scores(posts)

    scored_ids = sorted(scores, key=scores.get, reverse=True)
    third = len(scored_ids) // 3
    top_ids = set(scored_ids[:third]) if third else set()
    bottom_ids = set(scored_ids[-third:]) if third else set()
    has_engagement = len(top_ids) >= 2

    all_anns = list(ann_by_id.values())
    top_anns = [ann_by_id[i] for i in top_ids]
    bottom_anns = [ann_by_id[i] for i in bottom_ids]

    dimensions: dict[str, list[dict]] = {}
    for dim in DIMENSIONS:
        overall = _shares(all_anns, dim)
        top = _shares(top_anns, dim)
        bottom = _shares(bottom_anns, dim)
        entries = []
        for label, share in overall.items():
            t = top.get(label, 0.0)
            entries.append({
                "label": label,
                "count": round(share * len(all_anns)),
                "share": share,
                "top_share": t if has_engagement else None,
                "bottom_share": bottom.get(label, 0.0) if has_engagement else None,
                "lift": round(t / share, 2) if has_engagement and share else None,
            })
        entries.sort(key=lambda e: (e["lift"] or 0, e["share"]), reverse=True)
        dimensions[dim] = entries

    # Patterns = (hook_type, structure) pairs. Ranked by how often they show up
    # in top posts when engagement data exists, otherwise by overall frequency.
    combo_posts: dict[tuple[str, str], list[str]] = defaultdict(list)
    for pid, a in ann_by_id.items():
        combo_posts[(a.hook_type, a.structure)].append(pid)

    def combo_rank(item):
        (_combo, pids) = item
        if has_engagement:
            in_top = sum(1 for p in pids if p in top_ids)
            avg = sum(scores.get(p, 0) for p in pids) / len(pids)
            return (in_top, avg, len(pids))
        return (len(pids), 0, 0)

    ranked = sorted(combo_posts.items(), key=combo_rank, reverse=True)
    if has_engagement:
        # Only patterns that actually reached the top third are worth copying.
        ranked = [(c, pids) for c, pids in ranked if any(p in top_ids for p in pids)]

    patterns = []
    for (hook, struct), pids in ranked[:top_n_patterns]:
        examples = sorted(pids, key=lambda p: scores.get(p, 0), reverse=True)[:examples_per_pattern]
        templates = [ann_by_id[p].pattern for p in examples if ann_by_id[p].pattern]
        patterns.append({
            "hook_type": hook,
            "structure": struct,
            "posts": len(pids),
            "in_top_third": sum(1 for p in pids if p in top_ids) if has_engagement else None,
            "avg_score": round(sum(scores.get(p, 0) for p in pids) / len(pids), 2) if has_engagement else None,
            "template": templates[0] if templates else "",
            "example_ids": examples,
        })

    creators = Counter(p.creator for p in posts)
    return {
        "generated_at": now_iso(),
        "taxonomy_version": TAXONOMY_VERSION,
        "posts_analyzed": len(posts),
        "posts_scored": len(scores),
        "creators": dict(creators.most_common()),
        "ranking": "relative_engagement" if has_engagement else "frequency",
        "dimensions": dimensions,
        "patterns": patterns,
        "top_posts": [
            {"post_id": pid, "creator": next(p.creator for p in posts if p.id == pid), "score": scores[pid]}
            for pid in scored_ids[:5]
        ],
    }


def save_report(report: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")


def load_report(path: Path) -> dict | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))
