"""Stage 5: check every candidate, give failing ones one rewrite, keep the best.

Order of checks, cheapest first:
  1. Hard checks in Python (banned phrases, hook length, title case, copy
     similarity, at least one valid source, at least one note when notes exist).
  2. The LLM rubric, only for ideas that passed step 1.
A failing idea goes back to the ideator once with the reasons. If it still
fails, it is dropped. That's a plain loop with a fixed limit, not an agent.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from brand.db import Database
from brand.generate import prompts
from brand.generate.checks import check_idea_text
from brand.generate.ideate import (
    IdeationContext, generate_candidates, next_idea_ids, resolve, revise_idea,
)
from brand.llm import JSONLLM, LLMError
from brand.models import CritiqueResult, Idea, RubricOut


def hard_check(idea: Idea, ctx: IdeationContext, extra_banned: list[str] | None = None) -> CritiqueResult:
    source_texts = {s.post_id: ctx.posts[s.post_id].text for s in idea.sources if s.post_id in ctx.posts}
    report = check_idea_text(idea.hook, idea.angle, source_texts, extra_banned)
    failures = list(report.failures)
    if not idea.sources:
        failures.append("no valid source_ids (cite the post ids whose pattern you used)")
    if ctx.notes and not idea.from_notes:
        failures.append("not grounded in any note (cite at least one note id in from_notes)")
    return CritiqueResult(passed=not failures, failures=failures, copy_sim=report.copy_sim)


def rubric(llm: JSONLLM, idea: Idea, ctx: IdeationContext) -> RubricOut:
    system, user_t = prompts.load("critique")
    user = prompts.render(
        user_t,
        notes=ctx.notes_prompt(only=idea.from_notes),
        hook=idea.hook, angle=idea.angle, hook_type=idea.hook_type, structure=idea.structure,
        from_notes=", ".join(idea.from_notes) or "(none)",
    )
    return llm.complete_json(system, user, RubricOut, temperature=0.0, max_tokens=400)


def critique(
    idea: Idea, ctx: IdeationContext, rubric_llm: JSONLLM | None, extra_banned: list[str] | None = None
) -> CritiqueResult:
    result = hard_check(idea, ctx, extra_banned)
    if not result.passed or rubric_llm is None:
        return result
    r = rubric(rubric_llm, idea, ctx)
    result.score = r.overall
    result.rewrite_hint = r.rewrite_hint or None
    if r.verdict != "pass":
        result.passed = False
        result.failures.append(
            f"editor scores: specific {r.specific}, defensible {r.defensible}, "
            f"experience {r.uses_experience}, x-native {r.x_native}"
        )
    return result


def _feedback(result: CritiqueResult) -> str:
    lines = [f"- {f}" for f in result.failures]
    if result.rewrite_hint:
        lines.append(f"- Editor's suggestion: {result.rewrite_hint}")
    return "\n".join(lines)


@dataclass
class RunResult:
    kept: list[Idea] = field(default_factory=list)
    dropped: list[Idea] = field(default_factory=list)
    candidates: int = 0
    revisions: int = 0


Event = Callable[[str, Idea], None]


def generate_ideas(
    db: Database, ideate_llm: JSONLLM, rubric_llm: JSONLLM | None, ctx: IdeationContext,
    n: int = 10, keep: int = 5, max_attempts: int = 2, extra_banned: list[str] | None = None,
    on_event: Event | None = None, save: bool = True,
) -> RunResult:
    run = RunResult()
    outs = generate_candidates(ideate_llm, ctx, n)
    run.candidates = len(outs)
    survivors: list[Idea] = []

    for k, out in enumerate(outs, start=1):
        idea = resolve(out, ctx, idea_id=f"tmp_{k}")
        result = critique(idea, ctx, rubric_llm, extra_banned)
        attempts = 1
        while not result.passed and attempts < max_attempts:
            if on_event:
                on_event("revise", idea)
            try:
                revised = revise_idea(ideate_llm, ctx, idea, _feedback(result))
            except LLMError:
                break
            run.revisions += 1
            idea = resolve(revised, ctx, idea_id=idea.id)
            result = critique(idea, ctx, rubric_llm, extra_banned)
            attempts += 1
        result.attempts = attempts
        idea.critique = result
        if result.passed:
            survivors.append(idea)
            if on_event:
                on_event("pass", idea)
        else:
            run.dropped.append(idea)
            if on_event:
                on_event("drop", idea)

    survivors.sort(key=lambda i: (i.critique.score or 0, -i.critique.copy_sim), reverse=True)
    chosen = survivors[:keep]
    for idea, new_id in zip(chosen, next_idea_ids(db, len(chosen))):
        idea.id = new_id
        if save:
            db.save_idea(idea)
    run.kept = chosen
    run.dropped.extend(survivors[keep:])
    return run
