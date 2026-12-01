"""The fixed label set used to annotate posts.

Keeping labels in one closed list is what makes the strategy report a simple
count instead of something an LLM invents. Bump TAXONOMY_VERSION whenever you
change a list; posts annotated under an older version are re-annotated.
"""
from __future__ import annotations

TAXONOMY_VERSION = 1

HOOK_TYPES: dict[str, str] = {
    "contrarian_claim": "Pushes against a popular belief ('You don't need X')",
    "common_mistake": "Names a mistake many people make ('The biggest mistake in X is...')",
    "misconception": "Corrects a specific wrong assumption ('Bigger X doesn't mean better Y')",
    "surprising_result": "Leads with an unexpected number or outcome",
    "personal_story": "Opens with something that happened to the author",
    "how_to": "Promises a concrete method or recipe",
    "list_of_tips": "Announces a list ('5 things I learned...')",
    "question": "Opens with a question to the reader",
    "observation": "A neutral 'I noticed that...' insight",
    "prediction": "A claim about where something is heading",
    "announcement": "News, a release or a launch",
    "analogy": "Explains via a comparison to something familiar",
}

STRUCTURES: dict[str, str] = {
    "claim_reason_rule": "Claim -> why it's true -> practical rule",
    "mistake_correction": "Common mistake -> what to do instead",
    "assumption_challenge": "Common assumption -> challenge -> explanation",
    "story_lesson": "Short story -> lesson",
    "problem_solution": "Problem -> solution",
    "comparison_tradeoff": "A vs B -> when each wins",
    "list": "A list of items",
    "step_by_step": "Ordered steps",
    "single_insight": "One idea stated plainly, no scaffolding",
    "question_answer": "Question -> the author's answer",
}

VALUE_TYPES: dict[str, str] = {
    "engineering_lesson": "A lesson learned from building something",
    "technical_insight": "Explains how or why something works",
    "practical_tip": "A small actionable trick",
    "opinion": "A stance on a debated topic",
    "news_commentary": "Reaction to news or a release",
    "research_summary": "Summarises a paper or result",
    "resource_share": "Points to a tool, repo or article",
    "career_advice": "Advice about work or career",
    "humor": "Mainly a joke",
}

DEPTHS: dict[str, str] = {
    "low": "Understandable by anyone in tech",
    "medium": "Needs working knowledge of the field",
    "high": "Needs specialist knowledge",
}

FORMATS: dict[str, str] = {
    "short_post": "One post, under ~280 characters",
    "long_post": "One long post",
    "thread": "Several connected posts",
}

DIMENSIONS: dict[str, dict[str, str]] = {
    "hook_type": HOOK_TYPES,
    "structure": STRUCTURES,
    "value_type": VALUE_TYPES,
    "depth": DEPTHS,
    "format": FORMATS,
}


def describe_for_prompt() -> str:
    """Render the taxonomy as a list the LLM picks from."""
    lines: list[str] = []
    for dim, labels in DIMENSIONS.items():
        lines.append(f"{dim} (pick exactly one):")
        for key, desc in labels.items():
            lines.append(f"  - {key}: {desc}")
    return "\n".join(lines)
