"""Stage 2: label each post with the fixed taxonomy. One LLM call per post,
cached in the annotations table, so re-running only touches new posts."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from brand.analyze.taxonomy import TAXONOMY_VERSION, describe_for_prompt
from brand.db import Database
from brand.generate import prompts
from brand.llm import JSONLLM, LLMError, LLMTimeout, LLMUnreachable
from brand.models import Annotation, AnnotationOut, Post


@dataclass
class AnnotateStats:
    done: int = 0
    skipped_cached: int = 0
    errors: list[str] = field(default_factory=list)


def annotate_post(llm: JSONLLM, post: Post) -> Annotation:
    system_t, user_t = prompts.load("annotate")
    system = prompts.render(system_t, taxonomy=describe_for_prompt())
    user = prompts.render(user_t, creator=post.creator, text=post.text)
    out = llm.complete_json(system, user, AnnotationOut, temperature=0.0, max_tokens=400)
    return Annotation(
        post_id=post.id, model=llm.model_name, taxonomy_version=TAXONOMY_VERSION, **out.model_dump()
    )


def annotate_pending(
    db: Database, llm: JSONLLM, limit: int | None = None, redo: bool = False,
    on_progress: Callable[[Post, Annotation | None, str | None], None] | None = None,
) -> AnnotateStats:
    stats = AnnotateStats()
    pending = db.posts_needing_annotation(TAXONOMY_VERSION, redo=redo)
    stats.skipped_cached = db.count("posts") - len(pending)
    if limit is not None:
        pending = pending[:limit]
    for post in pending:
        try:
            ann = annotate_post(llm, post)
        except LLMError as e:
            stats.errors.append(f"{post.id}: {e}")
            if on_progress:
                on_progress(post, None, str(e))
            if isinstance(e, (LLMUnreachable, LLMTimeout)):
                break  # every following post would fail the same way
            continue
        db.save_annotation(ann)
        stats.done += 1
        if on_progress:
            on_progress(post, ann, None)
    return stats
