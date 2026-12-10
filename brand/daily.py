"""The unattended daily run: everything that doesn't need a human.

    1. import    any *.jsonl dropped into data/inbox/ (moved to inbox/done/ after)
    2. sync      X API, only if X_BEARER_TOKEN and profile creators are set
    3. topics    today's tech/AI news: Hacker News, Hugging Face papers, your feeds
    4. annotate  new posts only (cached)
    5. strategy  rebuilt when annotations changed or the report is missing
    6. drafts    the best `topic_drafts` topics -> your take, 2 variants each
    7. ideas     from your notes, only if there is a note, fewer than
                 `max_pending` candidates are waiting, and something is new
    8. digest    data/digest/YYYY-MM-DD.md and latest.md: today's drafts, ready
                 to post, and what else is waiting for you

Every step is independent: one failing (say, Ollama not running) is recorded
in the digest and the rest still run. Posting stays your decision:
`brand chat` to discuss and rewrite, `brand post` to open X with the text.
"""
from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from brand.analyze import strategy as strategy_mod
from brand.analyze.annotate import annotate_pending
from brand.analyze.taxonomy import TAXONOMY_VERSION
from brand.collect.base import store
from brand.collect.manual import JsonlCollector
from brand.config import Settings, x_bearer_token
from brand.db import Database
from brand.generate.context import load_notes, load_profile
from brand.llm import JSONLLM, LLMError
from brand.models import Idea

LOCK_STALE_SECONDS = 6 * 3600


@dataclass
class StepResult:
    name: str
    status: str  # "ok", "skipped", "failed"
    detail: str = ""


@dataclass
class DailyResult:
    started: str
    steps: list[StepResult] = field(default_factory=list)
    new_ideas: list[Idea] = field(default_factory=list)
    new_drafts: list[str] = field(default_factory=list)  # draft ids
    digest_path: Path | None = None

    @property
    def failed(self) -> bool:
        return any(s.status == "failed" for s in self.steps)

    def add(self, name: str, status: str, detail: str = "") -> None:
        self.steps.append(StepResult(name, status, detail))


class AlreadyRunning(RuntimeError):
    pass


class _Lock:
    """Stops two daily runs overlapping (e.g. a manual run during the scheduled one)."""

    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        if self.path.exists() and time.time() - self.path.stat().st_mtime < LOCK_STALE_SECONDS:
            raise AlreadyRunning(f"Another daily run is in progress ({self.path} exists). "
                                 "Delete it if no run is actually going.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(str(os.getpid()))
        return self

    def __exit__(self, *exc):
        self.path.unlink(missing_ok=True)


def import_inbox(db: Database, inbox: Path) -> tuple[int, list[str]]:
    """Import every *.jsonl in the inbox, then move it to inbox/done/."""
    new_total, notes = 0, []
    if not inbox.exists():
        return 0, notes
    done = inbox / "done"
    for f in sorted(inbox.glob("*.jsonl")):
        collector = JsonlCollector(f)
        new, _updated = store(db, collector.fetch())
        new_total += new
        notes += collector.errors
        done.mkdir(exist_ok=True)
        target = done / f"{datetime.now():%Y%m%d-%H%M%S}-{f.name}"
        shutil.move(str(f), str(target))
    return new_total, notes


def run_daily(
    db: Database, settings: Settings, cheap: JSONLLM | None, strong: JSONLLM | None,
    n: int = 10, keep: int = 5, max_pending: int = 10, ideas: bool = True,
    log: Callable[[str], None] = lambda _m: None,
    topic_drafts: int = 3, max_unposted: int = 9, fetch_topics: Callable | None = None,
) -> DailyResult:
    """`fetch_topics(feeds) -> FetchReport` is replaceable for tests; default hits the network."""
    result = DailyResult(started=datetime.now().strftime("%Y-%m-%d %H:%M"))
    with _Lock(settings.data_dir / ".daily.lock"):
        _run_steps(db, settings, cheap, strong, n, keep, max_pending, ideas, log, result,
                   topic_drafts, max_unposted, fetch_topics)
        result.digest_path = write_digest(db, settings, result)
    return result


def _run_steps(db, settings, cheap, strong, n, keep, max_pending, ideas, log, result: DailyResult,
               topic_drafts=3, max_unposted=9, fetch_topics=None) -> None:
    profile = load_profile(settings.profile_path)

    # 1. inbox
    try:
        new, errs = import_inbox(db, settings.data_dir / "inbox")
        detail = f"{new} new posts" + (f", {len(errs)} bad lines" if errs else "")
        result.add("import inbox", "ok" if new or errs else "skipped", detail if new or errs else "inbox empty")
    except Exception as e:  # noqa: BLE001 - one step must not stop the run
        result.add("import inbox", "failed", f"{type(e).__name__}: {e}")
    log(f"import: {result.steps[-1].detail}")

    # 2. X API
    token = x_bearer_token()
    if not token or not profile.creators:
        result.add("x sync", "skipped", "no X_BEARER_TOKEN" if not token else "no creators in profile.yaml")
    else:
        try:
            from brand.collect.x_api import XApiCollector

            collector = XApiCollector(token, profile.creators, db, max_per_creator=20)
            new, updated = store(db, collector.fetch())
            detail = f"{new} new, {updated} refreshed, about ${collector.stats.est_cost_usd}"
            if collector.stats.errors:
                detail += "; " + "; ".join(collector.stats.errors)
            result.add("x sync", "ok", detail)
        except Exception as e:  # noqa: BLE001
            result.add("x sync", "failed", f"{type(e).__name__}: {e}")
    log(f"x sync: {result.steps[-1].detail}")

    # 3. tech/AI topics
    try:
        from brand.research.topics import fetch_all

        fetched = (fetch_topics or fetch_all)(profile.feeds)
        new = db.add_topics(fetched.topics)
        detail = f"{new} new of {len(fetched.topics)} ({', '.join(f'{k} {v}' for k, v in fetched.per_source.items())})"
        if fetched.errors:
            detail += "; failed: " + "; ".join(fetched.errors)
        status = "failed" if fetched.errors and not fetched.topics else "ok"
        result.add("topics", status, detail)
    except Exception as e:  # noqa: BLE001
        result.add("topics", "failed", f"{type(e).__name__}: {e}")
    log(f"topics: {result.steps[-1].detail}")

    # 4. annotate
    pending = len(db.posts_needing_annotation(TAXONOMY_VERSION))
    annotated_now = 0
    if not pending:
        result.add("annotate", "skipped", "no new posts")
    elif cheap is None:
        result.add("annotate", "failed", "cheap model not configured")
    else:
        stats = annotate_pending(db, cheap)
        annotated_now = stats.done
        status = "failed" if stats.errors and not stats.done else "ok"
        detail = f"{stats.done} of {pending} posts"
        if stats.errors:
            detail += f"; {len(stats.errors)} errors, first: {stats.errors[0][:160]}"
        result.add("annotate", status, detail)
    log(f"annotate: {result.steps[-1].detail}")

    # 5. strategy
    report = strategy_mod.load_report(settings.report_path)
    if annotated_now or report is None:
        report = strategy_mod.build_report(db)
        if report["posts_analyzed"]:
            strategy_mod.save_report(report, settings.report_path)
            result.add("strategy", "ok", f"{report['posts_analyzed']} posts, {len(report['patterns'])} patterns, "
                                         f"ranked by {report['ranking']}")
        else:
            report = None
            result.add("strategy", "skipped", "no annotated posts yet")
    else:
        result.add("strategy", "skipped", "no new annotations")
    log(f"strategy: {result.steps[-1].detail}")

    # 6. drafts from topics
    _topic_drafts_step(db, settings, strong, profile, report, topic_drafts, max_unposted, log, result)
    log(f"drafts: {result.steps[-1].detail}")

    # 7. ideas
    waiting = len(db.list_ideas("candidate"))
    notes = load_notes(settings.notes_dir)
    if not ideas:
        result.add("ideas", "skipped", "disabled with --no-ideas")
    elif report is None or not report.get("patterns"):
        result.add("ideas", "skipped", "no strategy report yet")
    elif not notes:
        result.add("ideas", "skipped", "no notes in data/notes/ from the last 30 days")
    elif waiting >= max_pending:
        result.add("ideas", "skipped", f"{waiting} candidates already waiting for review")
    elif not _has_new_material(db, settings, strategy_rebuilt=annotated_now > 0):
        result.add("ideas", "skipped", "no new notes or research since the last ideas; add a note for fresh ideas")
    elif strong is None:
        result.add("ideas", "failed", "strong model not configured")
    else:
        try:
            from brand.generate.critique import generate_ideas
            from brand.generate.ideate import build_context

            ctx = build_context(db, report, profile, notes)
            run = generate_ideas(db, strong, cheap, ctx, n=n, keep=keep, extra_banned=profile.avoid)
            result.new_ideas = run.kept
            result.add("ideas", "ok", f"{len(run.kept)} kept of {run.candidates} candidates "
                                      f"({run.revisions} revisions, {len(run.dropped)} dropped)")
        except Exception as e:  # noqa: BLE001 - recorded in the digest
            msg = str(e) if isinstance(e, LLMError) else f"{type(e).__name__}: {e}"
            result.add("ideas", "failed", msg[:300])
    log(f"ideas: {result.steps[-1].detail}")


def unposted_drafts(db: Database) -> list:
    published = {p["draft_id"] for p in db.list_published()}
    return [d for d in db.list_drafts() if d.id not in published]


def _topic_drafts_step(db, settings, strong, profile, report, count, max_unposted, log, result: DailyResult) -> None:
    from brand.llm import LLMTimeout, LLMUnreachable
    from brand.research.topics import pick, rank

    if count <= 0:
        result.add("drafts", "skipped", "disabled with --drafts 0")
        return
    waiting = len(unposted_drafts(db))
    if waiting >= max_unposted:
        result.add("drafts", "skipped", f"{waiting} drafts not posted yet; post or clear some first")
        return
    ranked = rank(db.list_topics("new", days=3), profile.topics or profile.expertise)
    if not ranked:
        result.add("drafts", "skipped", "no new tech/AI topics")
        return
    if strong is None:
        result.add("drafts", "failed", "strong model not configured")
        return

    from brand.generate.topic_post import draft_topic

    notes = load_notes(settings.notes_dir)
    made, skipped, errors = 0, [], []
    for topic in pick(ranked, min(count, max_unposted - waiting)):
        log(f"drafting {topic.topic_id}: {topic.title[:80]}")
        try:
            r = draft_topic(db, strong, topic, profile, notes, report, extra_banned=profile.avoid)
        except (LLMUnreachable, LLMTimeout) as e:
            errors.append(str(e))
            break  # the model is down or too slow; the rest would fail the same way
        except Exception as e:  # noqa: BLE001 - one bad topic must not stop the others
            errors.append(f"{topic.topic_id}: {type(e).__name__}: {str(e)[:150]}")
            continue
        if r.draft:
            made += 1
            result.new_drafts.append(r.draft.id)
        else:
            skipped.append(f"{topic.topic_id} ({r.skipped})")
    detail = f"{made} drafts"
    if skipped:
        detail += f", skipped {', '.join(skipped)}"
    if errors:
        detail += f"; errors: {'; '.join(errors)[:300]}"
    result.add("drafts", "failed" if errors and not made else "ok", detail)


def _has_new_material(db: Database, settings: Settings, strategy_rebuilt: bool) -> bool:
    """Ideas from the same notes and patterns would repeat yesterday's, so only
    generate when a note changed or new research changed the report."""
    if strategy_rebuilt:
        return True
    created = [i.created_at for i in db.list_ideas() if i.created_at]
    if not created:
        return True
    # created_at is stored to the second; +1 so a note saved in that same second isn't "newer"
    last = datetime.fromisoformat(max(created)).timestamp() + 1
    notes_dir = settings.notes_dir
    return notes_dir.exists() and any(
        f.stat().st_mtime > last for f in notes_dir.iterdir() if f.suffix.lower() in {".md", ".txt"}
    )


def write_digest(db: Database, settings: Settings, result: DailyResult) -> Path:
    from brand.generate.topic_post import post_intent_url

    out_dir = settings.data_dir / "digest"
    out_dir.mkdir(parents=True, exist_ok=True)
    marks = {"ok": "OK", "skipped": "--", "failed": "FAILED"}
    lines = [f"# Brand Engineer daily run, {result.started}", ""]
    if result.failed:
        lines += ["**Some steps failed. See Steps at the bottom.**", ""]

    # Drafts first: they're what you act on.
    unposted = unposted_drafts(db)
    lines += [f"## Drafts ready to post ({len(unposted)})", ""]
    if not unposted:
        lines.append("None yet. They're written from the day's tech/AI topics when the strong model is set up.")
    for d in unposted[:9]:
        idea = db.get_idea(d.idea_id)
        new = " (new today)" if d.id in result.new_drafts else ""
        lines.append(f"### `{d.id}`{new}")
        if idea and idea.topic:
            lines.append(f"About: [{idea.topic.title}]({idea.topic.url}) ({idea.topic.source})  ")
        if idea and idea.angle:
            lines.append(f"Take: {idea.angle}")
        lines.append("")
        for i, v in enumerate(d.variants, start=1):
            lines.append(f"**Variant {i}** ({v.format}) - [open in X]({post_intent_url(v.posts[0])})")
            lines.append("")
            lines += [f"> {p}".replace("\n", "\n> ") + ("\n>\n> ---" if k < len(v.posts) else "")
                      for k, p in enumerate(v.posts, start=1)]
            lines.append("")
        for w in d.warnings:
            lines.append(f"- warning: {w}")
        lines += [f"Discuss or rewrite: `brand chat {d.id}`. Post: `brand post {d.id} --variant 1`", ""]

    waiting = db.list_ideas("candidate")
    lines += ["", f"## Ideas from your notes waiting for review ({len(waiting)})", ""]
    if waiting:
        for idea in waiting[:10]:
            new = " (new)" if any(i.id == idea.id for i in result.new_ideas) else ""
            score = f"{idea.critique.score:.2f}" if idea.critique and idea.critique.score is not None else "-"
            lines.append(f"- `{idea.id}`{new} score {score}: **{idea.hook}**  ")
            lines.append(f"  {idea.angle}")
        lines += ["", "Review: `brand ideas review`"]
    else:
        lines.append("None. Add a note to data/notes/ about something you built or measured.")

    picked = db.list_ideas("picked")
    if picked:
        lines += ["", "## Picked, not written yet", ""]
        lines += [f"- `{i.id}` {i.hook}  -> `brand content generate {i.id}`" for i in picked]

    lines += ["", "## Steps", ""]
    lines += [f"- {marks[s.status]} **{s.name}**: {s.detail}" for s in result.steps]
    lines += ["", f"Posts in research: {db.count('posts')}. Notes in the last 30 days: "
                  f"{len(load_notes(settings.notes_dir))}.", ""]
    text = "\n".join(lines)
    day_file = out_dir / f"{result.started[:10]}.md"
    day_file.write_text(text, encoding="utf-8")
    (out_dir / "latest.md").write_text(text, encoding="utf-8")
    return day_file
