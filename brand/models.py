"""Data shapes passed between pipeline stages."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from brand.analyze.taxonomy import DEPTHS, FORMATS, HOOK_TYPES, STRUCTURES, VALUE_TYPES

HookType = Literal[tuple(HOOK_TYPES)]  # type: ignore[valid-type]
Structure = Literal[tuple(STRUCTURES)]  # type: ignore[valid-type]
ValueType = Literal[tuple(VALUE_TYPES)]  # type: ignore[valid-type]
Depth = Literal[tuple(DEPTHS)]  # type: ignore[valid-type]
PostFormat = Literal[tuple(FORMATS)]  # type: ignore[valid-type]


# ---------------------------------------------------------------- research --

class PostIn(BaseModel):
    """A creator post before it has a database id."""

    creator: str
    text: str
    url: str | None = None
    published_at: str | None = None
    topic: str | None = None
    likes: int | None = None
    reposts: int | None = None
    replies: int | None = None
    views: int | None = None
    bookmarks: int | None = None
    source: str = "manual"
    external_id: str | None = None


class Post(PostIn):
    id: str


class AnnotationOut(BaseModel):
    """What the annotator LLM must return for one post."""

    hook_type: HookType
    structure: Structure
    value_type: ValueType
    depth: Depth
    format: PostFormat
    topic: str = Field(description="2-4 word topic, e.g. 'RAG retrieval'")
    pattern: str = Field(description="One-line reusable template of the post, no specifics")


class Annotation(AnnotationOut):
    post_id: str
    model: str
    taxonomy_version: int


# ------------------------------------------------------------------- ideas --

class IdeaOut(BaseModel):
    """What the ideator LLM returns for one idea."""

    hook: str = Field(description="The opening line, as it would appear on X")
    angle: str = Field(description="The specific point the post makes, with the concrete detail")
    hook_type: HookType
    structure: Structure
    format: PostFormat
    from_notes: list[str] = Field(default_factory=list, description="Note ids this idea draws on")
    source_ids: list[str] = Field(default_factory=list, description="Post ids whose pattern inspired it")
    why_fits: str = Field(default="", description="Why this suits the author's audience")


class IdeasOut(BaseModel):
    ideas: list[IdeaOut]


class SourceRef(BaseModel):
    post_id: str
    creator: str
    url: str | None = None
    topic: str | None = None


class CritiqueResult(BaseModel):
    passed: bool
    failures: list[str] = Field(default_factory=list)
    copy_sim: float = 0.0
    score: float | None = None
    rewrite_hint: str | None = None
    attempts: int = 1


class TopicRef(BaseModel):
    """The news item a topic-based idea is about."""

    topic_id: str
    title: str
    url: str
    source: str
    discussion_url: str | None = None


class Idea(BaseModel):
    id: str
    hook: str
    angle: str
    hook_type: str
    structure: str
    format: str
    from_notes: list[str] = Field(default_factory=list)
    sources: list[SourceRef] = Field(default_factory=list)
    why_fits: str = ""
    status: Literal["candidate", "picked", "rejected", "saved", "written", "published"] = "candidate"
    reject_reason: str | None = None
    critique: CritiqueResult | None = None
    topic: TopicRef | None = None
    created_at: str | None = None

    @property
    def inspired_by(self) -> list[str]:
        seen: list[str] = []
        for s in self.sources:
            handle = "@" + s.creator.lstrip("@")
            if handle not in seen:
                seen.append(handle)
        return seen


class RubricOut(BaseModel):
    """What the critic LLM returns for one idea."""

    specific: int = Field(ge=1, le=5, description="Concrete detail, not a generality")
    defensible: int = Field(ge=1, le=5, description="An expert would agree it's true or arguable")
    uses_experience: int = Field(ge=1, le=5, description="Grounded in the author's own notes")
    x_native: int = Field(ge=1, le=5, description="Reads like an X post, not a blog title")
    verdict: Literal["pass", "fail"]
    rewrite_hint: str = ""

    @property
    def overall(self) -> float:
        return round((self.specific + self.defensible + self.uses_experience + self.x_native) / 4, 2)


# ------------------------------------------------------------------ drafts --

class DraftVariant(BaseModel):
    format: PostFormat
    posts: list[str] = Field(description="One entry per post; a short_post has exactly one")

    @property
    def text(self) -> str:
        return "\n\n---\n\n".join(self.posts)


class DraftOut(BaseModel):
    variants: list[DraftVariant]


class Draft(BaseModel):
    id: str
    idea_id: str
    variants: list[DraftVariant]
    warnings: list[str] = Field(default_factory=list)
    created_at: str | None = None


class TopicPostOut(BaseModel):
    """What the writer returns for one news topic: a take, then 2 variants."""

    skip: bool = Field(default=False, description="true if this topic doesn't suit the author at all")
    skip_reason: str = ""
    hook: str = Field(default="", description="The opening line, as it would appear on X")
    angle: str = Field(default="", description="The author's take: what it means for engineers shipping this stuff")
    hook_type: HookType = "observation"
    structure: Structure = "single_insight"
    variants: list[DraftVariant] = Field(default_factory=list)


class ChatOut(BaseModel):
    """One turn of `brand chat`: an answer, and the full new draft if it changed."""

    reply: str = Field(description="Your answer to the author, short and direct")
    posts: list[str] = Field(default_factory=list, description="The full revised draft (one entry per post), or [] if unchanged")
