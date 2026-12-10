"""Drafts from today's tech/AI topics, and the chat you revise them in.

draft_topic   one topic -> the author's take + 2 variants, saved as an Idea
              (status "written", with `topic` set) and a Draft. Same hard
              checks as other drafts, one retry, then saved with warnings.
chat_turn     one message in `brand chat`: an answer, plus a revised draft
              when you asked for a change.
post_intent_url  an x.com link that opens the compose box with the text
              filled in, so posting is one click and needs no paid API.
"""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from brand.analyze.taxonomy import HOOK_TYPES, STRUCTURES
from brand.db import Database
from brand.generate import prompts
from brand.generate.checks import check_post_texts
from brand.generate.context import Note, Profile
from brand.generate.ideate import next_idea_ids
from brand.llm import JSONLLM
from brand.models import ChatOut, Draft, DraftVariant, Idea, TopicPostOut, TopicRef
from brand.research.topics import RankedTopic


def _patterns(report: dict | None) -> str:
    pats = (report or {}).get("patterns") or []
    lines = []
    for p in pats[:4]:
        line = f"- {p['hook_type']} / {p['structure']}"
        if p.get("template"):
            line += f": {p['template']}"
        lines.append(line)
    return "\n".join(lines) or "(no research yet: pick whatever hook fits)"


def _notes(notes: list[Note], limit: int = 2500) -> str:
    text = "\n\n".join(f"[{n.id}]\n{n.text}" for n in notes)
    return text[:limit] or "(none)"


def _recent_hooks(db: Database, limit: int = 10) -> str:
    hooks = [i.hook for i in db.list_ideas()[:limit] if i.hook]
    return "\n".join(f"- {h}" for h in hooks) or "(none)"


@dataclass
class TopicDraftResult:
    topic_id: str
    draft: Draft | None = None
    idea: Idea | None = None
    skipped: str | None = None


def draft_topic(
    db: Database, llm: JSONLLM, topic: RankedTopic, profile: Profile, notes: list[Note],
    report: dict | None = None, extra_banned: list[str] | None = None,
) -> TopicDraftResult:
    system_t, user_t = prompts.load("topic_post")
    system = prompts.render(system_t, hook_types=", ".join(HOOK_TYPES), structures=", ".join(STRUCTURES))
    base = dict(
        profile=profile.as_prompt(),
        voice="\n---\n".join(profile.voice_samples) or "(none provided: write plainly and directly)",
        patterns=_patterns(report), notes=_notes(notes), source=topic.source,
        title=topic.title, summary=topic.summary or "(no summary)", recent=_recent_hooks(db),
    )
    # The summary is what a draft must not copy. The title is excluded: naming the
    # paper or product is expected, and long titles would trip the copy check.
    source_texts = {topic.topic_id: topic.summary} if topic.summary else {}

    feedback, warnings = "", []
    out: TopicPostOut | None = None
    for _attempt in range(2):
        out = llm.complete_json(system, prompts.render(user_t, feedback=feedback, **base), TopicPostOut, max_tokens=1500)
        if out.skip:
            db.set_topic_status(topic.topic_id, "skipped")
            return TopicDraftResult(topic.topic_id, skipped=out.skip_reason or "not a fit")
        warnings = [] if out.variants else ["no variants returned"]
        for i, v in enumerate(out.variants, start=1):
            if v.format == "short_post" and len(v.posts) > 1:
                v.posts = [" ".join(v.posts)]
            report_ = check_post_texts(v.posts, source_texts, extra_banned)
            warnings += [f"variant {i}: {f}" for f in report_.failures]
        if not warnings:
            break
        feedback = "\nFIX THESE PROBLEMS FROM YOUR LAST ATTEMPT\n" + "\n".join(f"- {w}" for w in warnings)

    assert out is not None
    if not out.variants:
        db.set_topic_status(topic.topic_id, "skipped")
        return TopicDraftResult(topic.topic_id, skipped="the model returned no draft")

    idea = Idea(
        id=next_idea_ids(db, 1)[0], hook=out.hook or out.variants[0].posts[0][:120],
        angle=out.angle, hook_type=out.hook_type, structure=out.structure,
        format=out.variants[0].format, status="written",
        topic=TopicRef(topic_id=topic.topic_id, title=topic.title, url=topic.url, source=topic.source,
                       discussion_url=topic.discussion_url),
    )
    db.save_idea(idea)
    draft = Draft(id=db.next_draft_id(idea.id), idea_id=idea.id, variants=out.variants, warnings=warnings)
    db.save_draft(draft)
    db.set_topic_status(topic.topic_id, "drafted")
    return TopicDraftResult(topic.topic_id, draft=draft, idea=idea)


# ----------------------------------------------------------------- chat --

def topic_text(idea: Idea | None) -> str:
    if idea is None:
        return "(none)"
    if idea.topic:
        return f"{idea.topic.title}\n{idea.topic.url}\nAuthor's angle: {idea.angle}"
    return f"{idea.hook}\nAngle: {idea.angle}"


def chat_turn(
    llm: JSONLLM, profile: Profile, notes: list[Note], idea: Idea | None, posts: list[str],
    history: list[tuple[str, str]], message: str,
) -> ChatOut:
    system, user_t = prompts.load("chat")
    draft = "\n---\n".join(posts) or "(empty)"
    hist = "\n".join(f"{who}: {text}" for who, text in history[-12:]) or "(start)"
    user = prompts.render(user_t, profile=profile.as_prompt(), topic=topic_text(idea), notes=_notes(notes, 1500),
                          draft=draft, history=hist, message=message)
    return llm.complete_json(system, user, ChatOut, max_tokens=1200)


def add_variant(db: Database, draft: Draft, posts: list[str]) -> int:
    """Save a revised draft from chat as a new variant. Returns its 1-based number."""
    fmt = "short_post" if len(posts) == 1 and len(posts[0]) <= 280 else ("thread" if len(posts) > 1 else "long_post")
    draft.variants.append(DraftVariant(format=fmt, posts=posts))
    db.update_draft(draft)
    return len(draft.variants)


def post_intent_url(text: str) -> str:
    return "https://x.com/intent/post?text=" + quote(text, safe="")
