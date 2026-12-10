"""Brand Engineer CLI.

    brand init                       create data/profile.yaml, notes/, .env template
    brand doctor                     check config, database and LLM connection
    brand daily [--quiet]            unattended run: research topics, write drafts, digest
    brand digest                     show the latest daily digest

    brand topics fetch               pull today's tech/AI topics (HN, HF papers, your feeds)
    brand topics list                ranked topics not drafted yet
    brand draft TOPIC_ID             write a draft about one topic now
    brand chat DRAFT_ID              talk about a draft and rewrite it together
    brand post DRAFT_ID [--variant]  open X with the text filled in, then record it

    brand research import FILE       import creator posts from JSONL
    brand research add URL           add one post by hand
    brand research sync              pull recent posts from the X API (paid)
    brand research list              show stored posts
    brand research annotate          label posts with the taxonomy (LLM, cached)
    brand research strategy          build the strategy report (no LLM)

    brand ideas generate             patterns + notes -> critiqued ideas
    brand ideas review               pick / reject / save each candidate
    brand ideas list | show | set

    brand content generate IDEA_ID   write 2 post variants
    brand content list | show

    brand publish record DRAFT_ID --url URL
    brand metrics import FILE.csv
    brand metrics report

Run with `python -m brand.cli.main ...` or, after `pip install -e .`, just `brand ...`.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from brand.analyze import strategy as strategy_mod
from brand.analyze.annotate import annotate_pending
from brand.analyze.taxonomy import TAXONOMY_VERSION
from brand.collect.base import store
from brand.collect.manual import JsonlCollector, creator_from_url, manual_post, status_id_from_url
from brand.config import BACKEND_DIR, get_settings, llm_config, x_bearer_token
from brand.db import Database
from brand.generate.context import load_notes, load_profile
from brand.llm import LLMClient, LLMError
from brand.models import Idea

console = Console()
app = typer.Typer(help="Brand Engineer: research technical creators, generate original X posts.", no_args_is_help=True)
research_app = typer.Typer(help="Collect and analyze creator posts.", no_args_is_help=True)
ideas_app = typer.Typer(help="Generate and review post ideas.", no_args_is_help=True)
content_app = typer.Typer(help="Write posts from ideas.", no_args_is_help=True)
publish_app = typer.Typer(help="Record what you posted.", no_args_is_help=True)
metrics_app = typer.Typer(help="Import and report your own post metrics.", no_args_is_help=True)
topics_app = typer.Typer(help="Daily tech/AI topics to write about.", no_args_is_help=True)
app.add_typer(topics_app, name="topics")
app.add_typer(research_app, name="research")
app.add_typer(ideas_app, name="ideas")
app.add_typer(content_app, name="content")
app.add_typer(publish_app, name="publish")
app.add_typer(metrics_app, name="metrics")

TEMPLATES_DIR = BACKEND_DIR / "templates"


# ------------------------------------------------------------- helpers --

def _db() -> Database:
    return Database(get_settings().db_path)


def _llm(role: str) -> LLMClient:
    try:
        client = LLMClient(role)
    except LLMError as e:
        _fail(str(e))
    console.print(f"[dim]LLM {llm_config(role).describe()}[/dim]")
    return client


def _fail(msg: str, code: int = 1):
    console.print(f"[bold red]Error:[/bold red] {msg}")
    raise typer.Exit(code)


def _extra_banned() -> list[str]:
    return load_profile(get_settings().profile_path).avoid


def render_idea(idea: Idea, index: int | None = None) -> Panel:
    c = idea.critique
    lines = [
        f"[bold]{idea.hook}[/bold]",
        "",
        f"[cyan]Angle[/cyan]     {idea.angle}",
        f"[cyan]Pattern[/cyan]   {idea.hook_type} / {idea.structure}",
        f"[cyan]Format[/cyan]    {idea.format}",
    ]
    if c is not None:
        score = f"{c.score:.2f}/5" if c.score is not None else "not scored"
        lines.append(f"[cyan]Score[/cyan]     {score}   copy overlap {c.copy_sim:.0%}   attempts {c.attempts}")
    lines.append(f"[cyan]Notes[/cyan]     {', '.join(idea.from_notes) or '(none)'}")
    lines.append(f"[cyan]Sources[/cyan]   {len(idea.sources)} creator post(s): " + ", ".join(s.post_id for s in idea.sources))
    if idea.sources:
        lines.append(f"[cyan]Inspired[/cyan]  {' '.join(idea.inspired_by)}")
    if idea.why_fits:
        lines.append(f"[cyan]Why[/cyan]       {idea.why_fits}")
    if c is not None and c.failures:
        lines.append(f"[red]Issues[/red]    {'; '.join(c.failures)}")
    if idea.reject_reason:
        lines.append(f"[red]Rejected[/red]  {idea.reject_reason}")
    title = f"{idea.id}  ({idea.status})" if index is None else f"#{index}  {idea.id}  ({idea.status})"
    return Panel("\n".join(lines), title=title, title_align="left", border_style="blue")


# ---------------------------------------------------------------- init --

@app.command()
def init():
    """Create profile.yaml, notes/ and .env from templates (never overwrites)."""
    s = get_settings()
    s.data_dir.mkdir(parents=True, exist_ok=True)
    s.notes_dir.mkdir(parents=True, exist_ok=True)
    s.imports_dir.mkdir(parents=True, exist_ok=True)
    pairs = [
        (TEMPLATES_DIR / "profile.example.yaml", s.profile_path),
        (TEMPLATES_DIR / "note.example.md", s.notes_dir / "_example-note.md"),
        (BACKEND_DIR / ".env.example", BACKEND_DIR / ".env"),
    ]
    for src, dst in pairs:
        if dst.exists():
            console.print(f"[dim]exists[/dim]  {dst}")
        elif src.exists():
            shutil.copy(src, dst)
            console.print(f"[green]created[/green] {dst}")
    _db().close()
    console.print(f"[green]database[/green] {s.db_path}")
    console.print("\nNext: edit data/profile.yaml, add a note to data/notes/, then `brand research import ...`.")


@app.command()
def doctor(structured: bool = typer.Option(False, "--structured", help="Also time one real JSON annotation call")):
    """Check configuration, data and LLM connectivity."""
    s = get_settings()
    db = _db()
    t = Table(show_header=False, box=None)
    t.add_row("data dir", str(s.data_dir))
    t.add_row("profile", "ok" if s.profile_path.exists() else "[yellow]missing: run `brand init`[/yellow]")
    notes = load_notes(s.notes_dir)
    t.add_row("notes (30 days)", str(len(notes)) if notes else "[yellow]0: ideas will be generic[/yellow]")
    t.add_row("posts", str(db.count("posts")))
    t.add_row("annotated", str(len(db.annotated_posts(TAXONOMY_VERSION))))
    t.add_row("strategy report", "ok" if s.report_path.exists() else "[yellow]not built[/yellow]")
    t.add_row("ideas / drafts / published", f"{db.count('ideas')} / {db.count('drafts')} / {db.count('published')}")
    t.add_row("X API token", "set" if x_bearer_token() else "not set (manual collection only)")
    console.print(t)
    for role in ("cheap", "strong"):
        cfg = llm_config(role)
        if not cfg.configured:
            console.print(f"[red]x[/red] {cfg.describe()}")
            continue
        try:
            reply = LLMClient(role).ping()
            console.print(f"[green]ok[/green] {cfg.describe()}  (replied: {reply[:20]!r})")
        except Exception as e:  # noqa: BLE001 - show any connection problem
            console.print(f"[red]x[/red] {cfg.describe()}  {type(e).__name__}: {str(e)[:120]}")
    if structured:
        _structured_test()


def _structured_test():
    """Run one real annotation call and report speed and which JSON mode worked."""
    from brand.analyze.annotate import annotate_post
    from brand.models import Post

    cfg = llm_config("cheap")
    console.print(f"\nStructured-output test ({cfg.model}, timeout {cfg.timeout:.0f}s, cap {cfg.max_tokens} tokens)...")
    post = Post(id="p_test", creator="someone",
                text="Most teams add a vector database before they have 50 documents. Start with grep.")
    try:
        llm = LLMClient("cheap")
        ann = annotate_post(llm, post)
    except LLMError as e:
        console.print(f"[red]x[/red] {e}")
        return
    console.print(f"[green]ok[/green] {llm.last_seconds:.1f}s for the last request, JSON mode: {llm.mode}")
    console.print(f"   {ann.hook_type} / {ann.structure} / {ann.value_type}  pattern: {ann.pattern}")
    if llm.last_seconds > 60:
        console.print("[yellow]Slow: annotating 100 posts would take over an hour. Consider a smaller "
                      "model for LLM_CHEAP_MODEL (e.g. llama3.2:3b or qwen2.5:3b).[/yellow]")


# --------------------------------------------------------------- daily --

@app.command()
def daily(
    ideas: bool = typer.Option(True, help="Generate ideas (--no-ideas to only collect and analyze)"),
    n: int = typer.Option(10, help="Candidates per run"),
    keep: int = typer.Option(5, help="Ideas kept per run"),
    max_pending: int = typer.Option(10, help="Skip idea generation if this many are already waiting"),
    drafts: int = typer.Option(3, help="Drafts to write from today's topics (0 to turn off)"),
    max_unposted: int = typer.Option(9, help="Stop writing drafts while this many are not posted yet"),
    quiet: bool = typer.Option(False, "--quiet", "-q", help="No console output (for Task Scheduler)"),
):
    """Run everything that needs no human, then write data/digest/latest.md."""
    from datetime import datetime

    from brand.daily import AlreadyRunning, run_daily

    s = get_settings()
    log_dir = s.data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"daily-{datetime.now():%Y-%m}.log"

    def log(msg: str) -> None:
        with log_path.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}\n")
        if not quiet:
            console.print(f"[dim]{msg}[/dim]")

    def maybe_llm(role: str):
        try:
            return LLMClient(role)
        except LLMError as e:
            log(f"{role} model: {e}")
            return None

    log("daily run started")
    db = _db()
    try:
        result = run_daily(db, s, maybe_llm("cheap"), maybe_llm("strong"), n=n, keep=keep,
                           max_pending=max_pending, ideas=ideas, log=log,
                           topic_drafts=drafts, max_unposted=max_unposted)
    except AlreadyRunning as e:
        log(str(e))
        raise typer.Exit(2)
    except Exception as e:  # noqa: BLE001 - the log is the only place a scheduled run can report
        log(f"daily run crashed: {type(e).__name__}: {e}")
        raise
    log(f"daily run finished, digest: {result.digest_path}" + (" (with failures)" if result.failed else ""))
    if not quiet:
        console.print(result.digest_path.read_text(encoding="utf-8"))
    raise typer.Exit(1 if result.failed else 0)


@app.command()
def digest():
    """Show the latest daily digest."""
    path = get_settings().data_dir / "digest" / "latest.md"
    if not path.exists():
        _fail("No digest yet. Run `brand daily` once.")
    from rich.markdown import Markdown

    console.print(Markdown(path.read_text(encoding="utf-8")))


# ------------------------------------------------------------ research --

@research_app.command("import")
def research_import(path: Path = typer.Argument(..., exists=True, dir_okay=False, help="JSONL file of posts")):
    """Import creator posts from a JSONL file (one post per line)."""
    collector = JsonlCollector(path)
    posts = collector.fetch()
    db = _db()
    new, updated = store(db, posts)
    console.print(f"[green]{new} new[/green], {updated} already stored (metrics refreshed). Total posts: {db.count('posts')}")
    for err in collector.errors:
        console.print(f"[yellow]skipped[/yellow] {err}")


@research_app.command("add")
def research_add(
    url: str = typer.Argument(..., help="Post URL, e.g. https://x.com/user/status/123"),
    text: Optional[str] = typer.Option(None, "--text", "-t", help="Post text (otherwise paste it when asked)"),
    creator: Optional[str] = typer.Option(None, "--creator", "-c", help="Handle; read from the URL if omitted"),
    likes: Optional[int] = typer.Option(None), reposts: Optional[int] = typer.Option(None),
    replies: Optional[int] = typer.Option(None), views: Optional[int] = typer.Option(None),
    bookmarks: Optional[int] = typer.Option(None), date: Optional[str] = typer.Option(None, help="YYYY-MM-DD"),
):
    """Add one post by hand. Takes about 30 seconds per post."""
    creator = creator or creator_from_url(url)
    if not creator:
        _fail("Couldn't read the handle from the URL; pass --creator.")
    if not text:
        console.print("Paste the post text, then press Enter on an empty line twice:")
        lines, blanks = [], 0
        for line in sys.stdin:
            if not line.strip():
                blanks += 1
                if blanks >= 2:
                    break
            else:
                blanks = 0
            lines.append(line.rstrip("\n"))
        text = "\n".join(lines).strip()
    if not text:
        _fail("No text given.")
    db = _db()
    pid, created = db.add_post(manual_post(
        creator=creator, text=text, url=url, published_at=date, likes=likes, reposts=reposts,
        replies=replies, views=views, bookmarks=bookmarks,
    ))
    console.print(f"[green]{'added' if created else 'updated'}[/green] {pid} @{creator}")


@research_app.command("sync")
def research_sync(
    max_per_creator: int = typer.Option(20, help="Posts per creator per sync (5-100)"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the cost confirmation"),
):
    """Pull recent posts for profile.yaml `creators` from the X API (pay-per-use)."""
    from brand.collect.x_api import XApiCollector, XApiError, estimate_cost

    token = x_bearer_token()
    if not token:
        _fail("Set X_BEARER_TOKEN in .env to use the X API. Until then use `research add` or `research import`.")
    creators = load_profile(get_settings().profile_path).creators
    if not creators:
        _fail("Add a `creators:` list to data/profile.yaml first.")
    est = estimate_cost(len(creators), max_per_creator)
    console.print(f"{len(creators)} creators x up to {max_per_creator} posts. Worst-case cost about ${est} (first sync).")
    if not yes and not typer.confirm("Continue?"):
        raise typer.Exit()
    db = _db()
    try:
        collector = XApiCollector(token, creators, db, max_per_creator=max_per_creator)
        posts = collector.fetch()
    except XApiError as e:
        _fail(str(e))
    new, updated = store(db, posts)
    console.print(f"[green]{new} new[/green], {updated} refreshed. Estimated spend: ${collector.stats.est_cost_usd}")
    for err in collector.stats.errors:
        console.print(f"[yellow]{err}[/yellow]")


@research_app.command("list")
def research_list(creator: Optional[str] = typer.Option(None), limit: int = typer.Option(30)):
    """Show stored posts with their labels and relative score."""
    db = _db()
    posts = db.list_posts(creator)
    anns = {a.post_id: a for _, a in db.annotated_posts(TAXONOMY_VERSION)}
    scores = strategy_mod.relative_scores(posts)
    t = Table("id", "creator", "likes", "score", "hook / structure", "text")
    for p in posts[-limit:]:
        a = anns.get(p.id)
        t.add_row(
            p.id, "@" + p.creator, str(p.likes) if p.likes is not None else "-",
            f"{scores[p.id]:.2f}x" if p.id in scores else "-",
            f"{a.hook_type}\n{a.structure}" if a else "[dim]not annotated[/dim]",
            p.text[:90].replace("\n", " ") + ("..." if len(p.text) > 90 else ""),
        )
    console.print(t)
    console.print(f"{len(posts)} posts")


@research_app.command("annotate")
def research_annotate(
    limit: Optional[int] = typer.Option(None, help="Annotate at most N posts this run"),
    redo: bool = typer.Option(False, help="Re-annotate everything (e.g. after changing the prompt)"),
):
    """Label each post with hook type, structure, value type, depth and format."""
    db = _db()
    llm = _llm("cheap")

    def progress(post, ann, err):
        secs = f"[dim]{llm.last_seconds:.0f}s[/dim]"
        if err:
            console.print(f"[red]x[/red] {post.id} {secs} {err}")
        else:
            console.print(f"[green]ok[/green] {post.id} {secs} @{post.creator}: {ann.hook_type} / {ann.structure}")

    stats = annotate_pending(db, llm, limit=limit, redo=redo, on_progress=progress)
    console.print(f"\nAnnotated {stats.done}, already cached {stats.skipped_cached}, errors {len(stats.errors)}.")


@research_app.command("strategy")
def research_strategy(top: int = typer.Option(5, help="Patterns to keep for idea generation")):
    """Build the strategy report from annotations. No LLM involved."""
    s = get_settings()
    db = _db()
    report = strategy_mod.build_report(db, top_n_patterns=top)
    if not report["posts_analyzed"]:
        _fail("No annotated posts. Run `brand research annotate` first.")
    strategy_mod.save_report(report, s.report_path)

    console.print(Panel.fit(
        f"Posts analyzed: {report['posts_analyzed']}   scored by engagement: {report['posts_scored']}\n"
        f"Creators: {len(report['creators'])}   ranking: {report['ranking']}",
        title="Creator Strategy Report",
    ))
    if report["ranking"] == "frequency":
        console.print("[yellow]No usable engagement numbers (need 3+ posts with likes per creator), "
                      "so labels are ranked by how common they are, not by how well they perform.[/yellow]")
    for dim in ("hook_type", "structure", "value_type"):
        t = Table(dim, "posts", "share", "top third", "lift", title=None)
        for e in report["dimensions"][dim][:6]:
            t.add_row(
                e["label"], str(e["count"]), f"{e['share']:.0%}",
                f"{e['top_share']:.0%}" if e["top_share"] is not None else "-",
                f"{e['lift']:.2f}x" if e["lift"] is not None else "-",
            )
        console.print(t)
    t = Table("#", "pattern", "posts", "avg score", "template", "examples", title="Patterns passed to idea generation")
    for i, p in enumerate(report["patterns"], start=1):
        t.add_row(
            str(i), f"{p['hook_type']}\n{p['structure']}", str(p["posts"]),
            f"{p['avg_score']:.2f}x" if p["avg_score"] is not None else "-",
            p["template"], ", ".join(p["example_ids"]),
        )
    console.print(t)
    console.print(f"[dim]Saved {s.report_path}[/dim]")


# --------------------------------------------------------------- ideas --

@ideas_app.command("generate")
def ideas_generate(
    n: int = typer.Option(10, help="Candidates to generate"),
    keep: int = typer.Option(5, help="Ideas to keep after critique"),
    rubric: bool = typer.Option(True, help="Score ideas with the LLM editor (--no-rubric for checks only)"),
):
    """Generate ideas from the strategy report and your notes, then critique them."""
    from brand.generate.critique import generate_ideas
    from brand.generate.ideate import IdeationError, build_context

    s = get_settings()
    report = strategy_mod.load_report(s.report_path)
    if report is None:
        _fail("No strategy report yet. Run `brand research annotate` then `brand research strategy`.")
    profile = load_profile(s.profile_path)
    notes = load_notes(s.notes_dir)
    if not notes:
        console.print("[yellow]No notes in data/notes/ from the last 30 days. Ideas will be generic; add notes "
                      "about what you built, measured or debugged.[/yellow]")
    db = _db()
    try:
        ctx = build_context(db, report, profile, notes)
    except IdeationError as e:
        _fail(str(e))
    strong = _llm("strong")
    critic = _llm("cheap") if rubric else None

    def event(kind: str, idea: Idea):
        mark = {"pass": "[green]pass[/green]", "drop": "[red]drop[/red]", "revise": "[yellow]revise[/yellow]"}[kind]
        console.print(f"{mark}  {idea.hook[:100]}")

    console.print(f"Generating {n} candidates from {len(ctx.patterns)} patterns and {len(notes)} notes...")
    try:
        run = generate_ideas(db, strong, critic, ctx, n=n, keep=keep, extra_banned=profile.avoid, on_event=event)
    except LLMError as e:
        _fail(str(e))
    console.print(f"\n{run.candidates} candidates, {run.revisions} revisions, {len(run.kept)} kept, {len(run.dropped)} dropped.\n")
    for i, idea in enumerate(run.kept, start=1):
        console.print(render_idea(idea, i))
    if run.kept:
        console.print("Next: `brand ideas review` to pick, reject or save these.")
    else:
        console.print("[yellow]Nothing passed. Try adding more specific notes, or run with --no-rubric to see raw output.[/yellow]")


@ideas_app.command("list")
def ideas_list(status: Optional[str] = typer.Option(None, help="candidate|picked|rejected|saved|written|published")):
    db = _db()
    ideas = db.list_ideas(status)
    t = Table("id", "status", "score", "sources", "hook")
    for i in ideas:
        score = f"{i.critique.score:.2f}" if i.critique and i.critique.score is not None else "-"
        t.add_row(i.id, i.status, score, str(len(i.sources)), i.hook)
    console.print(t)


@ideas_app.command("show")
def ideas_show(idea_id: str):
    idea = _db().get_idea(idea_id)
    if not idea:
        _fail(f"No idea {idea_id}")
    console.print(render_idea(idea))
    for s in idea.sources:
        console.print(f"  [dim]{s.post_id} @{s.creator} {s.url or ''}[/dim]")


@ideas_app.command("set")
def ideas_set(
    idea_id: str,
    status: str = typer.Argument(..., help="picked|rejected|saved|candidate"),
    reason: Optional[str] = typer.Option(None, "--reason", "-r", help="Why (rejections teach the generator)"),
):
    if status not in {"picked", "rejected", "saved", "candidate"}:
        _fail("status must be picked, rejected, saved or candidate")
    try:
        _db().set_idea_status(idea_id, status, reason)
    except KeyError as e:
        _fail(str(e))
    console.print(f"{idea_id} -> {status}")


@ideas_app.command("review")
def ideas_review():
    """Go through candidates one by one: [p]ick, [r]eject, [s]ave for later, [enter] skip, [q]uit."""
    db = _db()
    candidates = db.list_ideas("candidate")
    if not candidates:
        console.print("No candidates. Run `brand ideas generate`.")
        return
    for i, idea in enumerate(candidates, start=1):
        console.print(render_idea(idea, i))
        choice = typer.prompt("[p]ick / [r]eject / [s]ave / [enter] skip / [q]uit", default="", show_default=False).strip().lower()
        if choice == "q":
            break
        if choice == "p":
            db.set_idea_status(idea.id, "picked")
            console.print(f"[green]picked[/green]  next: brand content generate {idea.id}")
        elif choice == "r":
            reason = typer.prompt("Why? (one line, used to steer future ideas)", default="", show_default=False)
            db.set_idea_status(idea.id, "rejected", reason or None)
        elif choice == "s":
            db.set_idea_status(idea.id, "saved")


# ------------------------------------------------------------- content --

@content_app.command("generate")
def content_generate(idea_id: str):
    """Write 2 post variants for an idea."""
    from brand.generate.write import write_draft

    s = get_settings()
    db = _db()
    idea = db.get_idea(idea_id)
    if not idea:
        _fail(f"No idea {idea_id}. See `brand ideas list`.")
    profile = load_profile(s.profile_path)
    llm = _llm("strong")
    try:
        draft = write_draft(db, llm, idea, profile, load_notes(s.notes_dir, days=365), extra_banned=profile.avoid)
    except LLMError as e:
        _fail(str(e))
    _print_draft(draft)


def _print_draft(draft):
    for i, v in enumerate(draft.variants, start=1):
        body = "\n\n".join(f"[dim]{k}/{len(v.posts)} ({len(p)} chars)[/dim]\n{p}" if len(v.posts) > 1 else f"{p}\n[dim]({len(p)} chars)[/dim]"
                           for k, p in enumerate(v.posts, start=1))
        console.print(Panel(body, title=f"{draft.id}  variant {i}  {v.format}", title_align="left", border_style="green"))
    for w in draft.warnings:
        console.print(f"[yellow]warning[/yellow] {w}")
    console.print(f"After posting: brand publish record {draft.id} --variant N --url <post url>")


@content_app.command("list")
def content_list():
    t = Table("draft", "idea", "variants", "warnings", "first line")
    for d in _db().list_drafts():
        first = d.variants[0].posts[0] if d.variants and d.variants[0].posts else ""
        t.add_row(d.id, d.idea_id, str(len(d.variants)), str(len(d.warnings)), first[:70])
    console.print(t)


@content_app.command("show")
def content_show(draft_id: str):
    draft = _db().get_draft(draft_id)
    if not draft:
        _fail(f"No draft {draft_id}")
    _print_draft(draft)


# ------------------------------------------------------------- publish --

@publish_app.command("record")
def publish_record(
    draft_id: str,
    url: str = typer.Option(..., help="URL of the post on X"),
    variant: int = typer.Option(1, help="Which variant you based it on"),
    text_file: Optional[Path] = typer.Option(None, exists=True, help="File with the final text, if you edited it"),
):
    """Record a post you published, so its metrics can be tied back to its pattern."""
    db = _db()
    draft = db.get_draft(draft_id)
    if not draft:
        _fail(f"No draft {draft_id}")
    if not 1 <= variant <= len(draft.variants):
        _fail(f"Variant must be 1-{len(draft.variants)}")
    x_id = status_id_from_url(url)
    if not x_id:
        _fail("Couldn't find a post id in the URL (expected .../status/<id>).")
    v = draft.variants[variant - 1]
    text = text_file.read_text(encoding="utf-8").strip() if text_file else v.text
    idea = db.get_idea(draft.idea_id)
    db.record_published(x_post_id=x_id, url=url, text=text, draft_id=draft_id, idea=idea, fmt=v.format)
    if idea:
        db.set_idea_status(idea.id, "published")
    console.print(f"[green]recorded[/green] {x_id} ({idea.hook_type if idea else '?'} / {idea.structure if idea else '?'})")


# ------------------------------------------------------------- metrics --

@metrics_app.command("import")
def metrics_import(path: Path = typer.Argument(..., exists=True, dir_okay=False, help="X Analytics CSV export")):
    from brand.track.metrics import import_csv

    try:
        n, warnings = import_csv(_db(), path)
    except ValueError as e:
        _fail(str(e))
    console.print(f"[green]{n} rows imported[/green]")
    for w in warnings[:10]:
        console.print(f"[yellow]{w}[/yellow]")


@metrics_app.command("report")
def metrics_report():
    """Your posts grouped by pattern, compared with your own median."""
    from brand.track.metrics import build_metrics_report

    r = build_metrics_report(_db())
    b = r["baseline"]
    if not b["posts"]:
        _fail("No metrics yet. Export a CSV from X Analytics and run `brand metrics import FILE.csv`.")
    rate = f"{b['median_engagement_rate']:.2%}" if b["median_engagement_rate"] is not None else "-"
    console.print(Panel.fit(
        f"Your posts with metrics: {b['posts']}   median impressions: {b['median_impressions']}   "
        f"median engagement rate: {rate}\nPosts made with this tool and matched to metrics: {r['tracked_posts']}",
        title="Your baseline",
    ))
    for dim, groups in r["by"].items():
        if not groups:
            continue
        t = Table(dim, "posts", "median impressions", "vs your median", "engagement rate")
        for label, g in sorted(groups.items(), key=lambda kv: kv[1]["vs_baseline_impressions"] or 0, reverse=True):
            t.add_row(
                label, str(g["posts"]), str(g["median_impressions"] or "-"),
                f"{g['vs_baseline_impressions']:.2f}x" if g["vs_baseline_impressions"] else "-",
                f"{g['median_engagement_rate']:.2%}" if g["median_engagement_rate"] is not None else "-",
            )
        console.print(t)
    if r["published_without_metrics"]:
        console.print(f"[yellow]{len(r['published_without_metrics'])} recorded post(s) have no metrics yet; "
                      "export a newer CSV.[/yellow]")
    if r["tracked_posts"] < 20:
        console.print("[dim]Fewer than 20 tracked posts: read this as anecdotes, not evidence.[/dim]")


# ------------------------------------------------------ topics & chat --

@topics_app.command("fetch")
def topics_fetch():
    """Pull today's tech/AI topics from Hacker News, Hugging Face papers and your feeds."""
    from brand.research.topics import fetch_all

    profile = load_profile(get_settings().profile_path)
    with console.status("Fetching topics..."):
        r = fetch_all(profile.feeds)
    new = _db().add_topics(r.topics)
    for name, count in r.per_source.items():
        console.print(f"  {name}: {count}")
    for e in r.errors:
        console.print(f"[yellow]failed[/yellow] {e}")
    console.print(f"[green]{new} new topics[/green]. See them ranked: brand topics list")


@topics_app.command("list")
def topics_list(limit: int = typer.Option(20), days: int = typer.Option(3, help="Fetched in the last N days")):
    """Topics not drafted yet, best first for you."""
    from brand.research.topics import rank

    profile = load_profile(get_settings().profile_path)
    ranked = rank(_db().list_topics("new", days=days), profile.topics or profile.expertise)
    if not ranked:
        _fail("No new topics. Run `brand topics fetch`.")
    t = Table("id", "score", "source", "title", "matched")
    for r in ranked[:limit]:
        t.add_row(r.topic_id, f"{r.score:.2f}", r.source, r.title[:70], ", ".join(r.matched[:3]))
    console.print(t)
    console.print("Write about one now: brand draft <id>")


@app.command()
def draft(topic_id: str):
    """Write a draft about one topic now (any topic from `brand topics list`)."""
    from brand.generate.topic_post import draft_topic
    from brand.research.topics import RankedTopic

    s = get_settings()
    db = _db()
    row = db.get_topic(topic_id)
    if not row:
        _fail(f"No topic {topic_id}. See `brand topics list`.")
    profile = load_profile(s.profile_path)
    topic = RankedTopic(row["id"], row["title"], row["url"], row["source"], row["summary"] or "", 0.0, [],
                        row["discussion_url"])
    llm = _llm("strong")
    try:
        with console.status("Writing..."):
            r = draft_topic(db, llm, topic, profile, load_notes(s.notes_dir),
                            strategy_mod.load_report(s.report_path), extra_banned=profile.avoid)
    except LLMError as e:
        _fail(str(e))
    if r.skipped:
        _fail(f"The model skipped it: {r.skipped}")
    _print_draft(r.draft)


def _pick_variant(draft, variant: int):
    if not 1 <= variant <= len(draft.variants):
        _fail(f"Variant must be 1-{len(draft.variants)}")
    return draft.variants[variant - 1]


@app.command()
def chat(draft_id: str, variant: int = typer.Option(1, help="Variant to start from")):
    """Talk about a draft and rewrite it together.

    Type anything: questions about the topic, "make it shorter", "more opinionated",
    "turn it into a thread". Commands: /show, /save, /post, /quit.
    """
    from brand.generate.topic_post import add_variant, chat_turn

    s = get_settings()
    db = _db()
    d = db.get_draft(draft_id)
    if not d:
        _fail(f"No draft {draft_id}. See `brand content list`.")
    idea = db.get_idea(d.idea_id)
    posts = list(_pick_variant(d, variant).posts)
    profile = load_profile(s.profile_path)
    notes = load_notes(s.notes_dir)
    llm = _llm("strong")
    history: list[tuple[str, str]] = []
    changed = False

    def show():
        body = "\n\n---\n\n".join(f"{p}\n[dim]({len(p)} chars)[/dim]" for p in posts)
        console.print(Panel(body, title=f"{draft_id} working draft", title_align="left", border_style="green"))

    if idea and idea.topic:
        console.print(f"[bold]{idea.topic.title}[/bold]\n[dim]{idea.topic.url}[/dim]")
    show()
    console.print("[dim]Talk about it or ask for changes. /save keeps the new version, /post opens X, /quit leaves.[/dim]")
    while True:
        try:
            msg = console.input("[bold cyan]you>[/bold cyan] ").strip()
        except (EOFError, KeyboardInterrupt):
            msg = "/quit"
        if not msg:
            continue
        if msg in ("/quit", "/exit", "/q"):
            if changed and typer.confirm("Save the new version first?", default=True):
                console.print(f"Saved as variant {add_variant(db, d, posts)}.")
            break
        if msg == "/show":
            show()
            continue
        if msg in ("/save", "/post"):
            n = add_variant(db, d, posts) if changed else variant
            changed = False
            if msg == "/save":
                console.print(f"Saved as variant {n}. Post later: brand post {draft_id} --variant {n}")
                continue
            _open_post(db, d, n)
            break
        try:
            with console.status("Thinking..."):
                out = chat_turn(llm, profile, notes, idea, posts, history, msg)
        except LLMError as e:
            console.print(f"[red]{e}[/red]")
            continue
        history += [("AUTHOR", msg), ("YOU", out.reply)]
        console.print(f"[bold magenta]claude>[/bold magenta] {out.reply}")
        if out.posts and out.posts != posts:
            posts = out.posts
            changed = True
            show()


def _open_post(db: Database, d, variant: int) -> None:
    import webbrowser

    from brand.generate.topic_post import post_intent_url

    v = d.variants[variant - 1]
    idea = db.get_idea(d.idea_id)
    url = post_intent_url(v.posts[0])
    console.print(f"Opening X with variant {variant}. If no browser opens, use:\n{url}")
    webbrowser.open(url)
    if len(v.posts) > 1:
        console.print("[bold]It's a thread.[/bold] Post the first one, then reply to it with each of these:")
        for k, p in enumerate(v.posts[1:], start=2):
            console.print(Panel(p, title=f"{k}/{len(v.posts)}", title_align="left"))
    if idea and idea.topic:
        console.print(f"Tip: put the link in a reply, not the post: {idea.topic.url}")
    link = console.input("After posting, paste the post's URL to record it (Enter to skip): ").strip()
    if not link:
        return
    x_id = status_id_from_url(link)
    if not x_id:
        console.print("[yellow]Couldn't find a post id in that URL; not recorded.[/yellow] "
                      f"Later: brand publish record {d.id} --variant {variant} --url <url>")
        return
    db.record_published(x_post_id=x_id, url=link, text=v.text, draft_id=d.id, idea=idea, fmt=v.format)
    if idea:
        db.set_idea_status(idea.id, "published")
    console.print(f"[green]recorded[/green] {x_id}")


@app.command()
def post(draft_id: str, variant: int = typer.Option(1, help="Which variant to post")):
    """Open X with the draft filled in (free, no API), then record the post."""
    db = _db()
    d = db.get_draft(draft_id)
    if not d:
        _fail(f"No draft {draft_id}. See `brand content list`.")
    _pick_variant(d, variant)
    _open_post(db, d, variant)


def main():
    app()


if __name__ == "__main__":
    main()
