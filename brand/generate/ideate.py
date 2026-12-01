"""Stage 4: generate candidate ideas from patterns + the author's notes.

The LLM only returns post ids in `source_ids`. Creator, URL and topic are
looked up here from the database, and ids the model invented are dropped, so
an idea can never show a fake source.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from brand.db import Database
from brand.generate import prompts
from brand.generate.context import Note, Profile
from brand.llm import JSONLLM, LLMError
from brand.models import Idea, IdeaOut, IdeasOut, Post, SourceRef


class IdeationError(RuntimeError):
    pass


@dataclass
class IdeationContext:
    profile: Profile
    notes: list[Note]
    patterns: list[dict]
    posts: dict[str, Post]  # every post shown to the model, by id
    rejections: list[str] = field(default_factory=list)

    @property
    def note_ids(self) -> set[str]:
        return {n.id for n in self.notes}

    def notes_prompt(self, only: list[str] | None = None) -> str:
        chosen = [n for n in self.notes if only is None or n.id in only] or self.notes
        if not chosen:
            return "(no notes yet: ideas will be generic until you add some to data/notes/)"
        return "\n\n".join(f"[note id: {n.id}]\n{n.text}" for n in chosen)

    def patterns_prompt(self) -> str:
        blocks = []
        for i, pat in enumerate(self.patterns, start=1):
            perf = ""
            if pat.get("avg_score") is not None:
                perf = f" | avg {pat['avg_score']}x the creator's usual engagement"
            lines = [f"Pattern {i}: hook_type={pat['hook_type']}, structure={pat['structure']}{perf}"]
            if pat.get("template"):
                lines.append(f"  Template: {pat['template']}")
            for pid in pat.get("example_ids", []):
                post = self.posts.get(pid)
                if post:
                    lines.append(f"  Example [{pid}] @{post.creator}: {post.text}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    def sources_prompt(self, ids: list[str]) -> str:
        lines = [f"[{pid}] @{self.posts[pid].creator}: {self.posts[pid].text}" for pid in ids if pid in self.posts]
        return "\n".join(lines) or "(none)"


def build_context(db: Database, report: dict, profile: Profile, notes: list[Note]) -> IdeationContext:
    patterns = report.get("patterns") or []
    if not patterns:
        raise IdeationError(
            "The strategy report has no patterns. Run `brand research annotate` and "
            "`brand research strategy` first."
        )
    ids = [pid for p in patterns for pid in p.get("example_ids", [])]
    return IdeationContext(
        profile=profile, notes=notes, patterns=patterns, posts=db.get_posts(ids),
        rejections=db.rejection_reasons(),
    )


def generate_candidates(llm: JSONLLM, ctx: IdeationContext, n: int) -> list[IdeaOut]:
    system, user_t = prompts.load("ideate")
    user = prompts.render(
        user_t,
        profile=ctx.profile.as_prompt(),
        notes=ctx.notes_prompt(),
        patterns=ctx.patterns_prompt(),
        rejections="\n".join(ctx.rejections) or "(none yet)",
        n=n,
    )
    out = llm.complete_json(system, user, IdeasOut, max_tokens=3000)
    if not out.ideas:
        raise LLMError("The model returned no ideas.")
    return out.ideas


def revise_idea(llm: JSONLLM, ctx: IdeationContext, idea: Idea, feedback: str) -> IdeaOut:
    system, user_t = prompts.load("revise")
    current = IdeaOut(
        hook=idea.hook, angle=idea.angle, hook_type=idea.hook_type, structure=idea.structure,
        format=idea.format, from_notes=idea.from_notes,
        source_ids=[s.post_id for s in idea.sources], why_fits=idea.why_fits,
    )
    user = prompts.render(
        user_t,
        profile=ctx.profile.as_prompt(),
        notes=ctx.notes_prompt(),
        sources=ctx.sources_prompt(list(ctx.posts)),
        idea=current.model_dump_json(indent=2),
        feedback=feedback,
    )
    return llm.complete_json(system, user, IdeaOut, max_tokens=700)


def resolve(out: IdeaOut, ctx: IdeationContext, idea_id: str) -> Idea:
    """Turn raw model output into an Idea with verified sources and notes."""
    sources: list[SourceRef] = []
    for raw_id in out.source_ids:
        pid = raw_id.strip().strip("[]")
        post = ctx.posts.get(pid)
        if post and all(s.post_id != pid for s in sources):
            sources.append(SourceRef(post_id=pid, creator=post.creator, url=post.url, topic=post.topic))
    notes = [n for n in dict.fromkeys(x.strip() for x in out.from_notes) if n in ctx.note_ids]
    return Idea(
        id=idea_id, hook=out.hook.strip().strip('"'), angle=out.angle.strip(),
        hook_type=out.hook_type, structure=out.structure, format=out.format,
        from_notes=notes, sources=sources, why_fits=out.why_fits.strip(),
    )


def idea_id_prefix(today: date | None = None) -> str:
    y, w, _ = (today or date.today()).isocalendar()
    return f"i_{y}w{w:02d}_"


def next_idea_ids(db: Database, count: int, today: date | None = None) -> list[str]:
    prefix = idea_id_prefix(today)
    used = db.idea_ids_with_prefix(prefix)
    start = max((int(i.removeprefix(prefix)) for i in used if i.removeprefix(prefix).isdigit()), default=0)
    return [f"{prefix}{start + k:02d}" for k in range(1, count + 1)]
