"""Stage 7: turn a picked idea into post variants in the author's voice.

Drafts get the same hard checks as ideas (length, banned phrases, copying).
A failing draft is regenerated once with the reasons; if it still fails it is
saved anyway with warnings, because you edit it before posting.
"""
from __future__ import annotations

from brand.db import Database
from brand.generate import prompts
from brand.generate.checks import check_post_texts
from brand.generate.context import Note, Profile
from brand.llm import JSONLLM
from brand.models import Draft, DraftOut, Idea


def _notes_for(idea: Idea, notes: list[Note]) -> str:
    chosen = [n for n in notes if n.id in idea.from_notes] or notes
    return "\n\n".join(f"[{n.id}]\n{n.text}" for n in chosen) or "(none)"


def write_draft(
    db: Database, llm: JSONLLM, idea: Idea, profile: Profile, notes: list[Note],
    extra_banned: list[str] | None = None, save: bool = True,
) -> Draft:
    posts = db.get_posts([s.post_id for s in idea.sources])
    source_texts = {pid: p.text for pid, p in posts.items()}
    system, user_t = prompts.load("write")
    base = dict(
        profile=profile.as_prompt(),
        voice="\n---\n".join(profile.voice_samples) or "(none provided: write plainly and directly)",
        notes=_notes_for(idea, notes),
        hook=idea.hook, angle=idea.angle, hook_type=idea.hook_type, structure=idea.structure,
        format=idea.format,
        sources="\n".join(f"[{pid}] @{p.creator}: {p.text}" for pid, p in posts.items()) or "(none)",
    )

    feedback = ""
    warnings: list[str] = []
    out: DraftOut | None = None
    for _attempt in range(2):
        out = llm.complete_json(system, prompts.render(user_t, feedback=feedback, **base), DraftOut, max_tokens=1500)
        warnings = []
        for i, v in enumerate(out.variants, start=1):
            if v.format == "short_post" and len(v.posts) > 1:
                v.posts = [" ".join(v.posts)]
            report = check_post_texts(v.posts, source_texts, extra_banned)
            warnings += [f"variant {i}: {f}" for f in report.failures]
        if not warnings:
            break
        feedback = "\nFIX THESE PROBLEMS FROM YOUR LAST ATTEMPT\n" + "\n".join(f"- {w}" for w in warnings)

    assert out is not None
    draft = Draft(id=db.next_draft_id(idea.id), idea_id=idea.id, variants=out.variants, warnings=warnings)
    if save:
        db.save_draft(draft)
        if idea.status in ("candidate", "picked", "saved"):
            db.set_idea_status(idea.id, "written")
    return draft
