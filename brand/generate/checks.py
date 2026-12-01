"""Deterministic quality checks shared by the critic, the writer and evals.

None of these use an LLM, so they are exact and fast:
  - banned phrases (blog-title and marketing language)
  - hook and post length
  - copy similarity against the source posts
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

BANNED_PATTERNS: list[str] = [
    r"\bdeep dive\b",
    r"\bcomprehensive guide\b",
    r"\bultimate guide\b",
    r"\bthe future of\b",
    r"\bunlock(?:ing)?\b",
    r"\bunleash(?:ing)?\b",
    r"\bembrac(?:e|ing) the\b",
    r"\bgame[- ]changer\b",
    r"\brevolutioni[sz]e\b",
    r"\bin today'?s (?:fast[- ]paced )?(?:world|landscape)\b",
    r"\bnavigating the\b",
    r"\bdelve\b",
    r"\bleverag(?:e|ing) the power\b",
    r"\bbest practices\b",
    r"\ba review of\b",
    r"\bkey (?:patterns|takeaways|insights)\b",
    r"\bseamless(?:ly)?\b",
    r"\bsupercharge\b",
    r"\belevate your\b",
    r"\bharness(?:ing)? the\b",
    r"\bin the ever[- ]evolving\b",
    r"#\w+",  # hashtags read as marketing on technical X
]

HOOK_MAX_CHARS = 120
POST_MAX_CHARS = 280
COPY_SIM_MAX = 0.35  # share of 3-word sequences also found in a source post
COPY_RUN_MAX = 7  # longest run of identical words allowed


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def ngrams(words: list[str], n: int = 3) -> set[tuple[str, ...]]:
    return {tuple(words[i : i + n]) for i in range(len(words) - n + 1)}


def copy_similarity(candidate: str, source: str, n: int = 3) -> float:
    """Share of the candidate's word n-grams that also appear in the source."""
    cand = ngrams(_words(candidate), n)
    if not cand:
        return 0.0
    return round(len(cand & ngrams(_words(source), n)) / len(cand), 3)


def longest_common_run(a: str, b: str) -> int:
    """Length (in words) of the longest identical word sequence in both texts."""
    wa, wb = _words(a), _words(b)
    best = 0
    prev = [0] * (len(wb) + 1)
    for i in range(1, len(wa) + 1):
        cur = [0] * (len(wb) + 1)
        for j in range(1, len(wb) + 1):
            if wa[i - 1] == wb[j - 1]:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best


def banned_hits(text: str, extra: list[str] | None = None) -> list[str]:
    hits = []
    for pat in BANNED_PATTERNS:
        m = re.search(pat, text, re.I)
        if m:
            hits.append(m.group(0))
    for phrase in extra or []:
        if phrase and phrase.lower() in text.lower():
            hits.append(phrase)
    return hits


SMALL_WORDS = {"a", "an", "the", "and", "or", "but", "of", "in", "on", "to", "for", "with", "vs", "is", "at", "by"}


def looks_title_case(text: str, min_words: int = 4) -> bool:
    """True when most words after the first start with a capital letter.

    Acronyms like 'AI' or 'RAG' don't count either way, so a normal sentence
    about 'RAG' is not flagged.
    """
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z']*", text)][1:]
    words = [w for w in words if not w.isupper() and w.lower() not in SMALL_WORDS]
    if len(words) + 1 < min_words or not words:
        return False
    caps = sum(1 for w in words if w[0].isupper())
    return caps / len(words) >= 0.75


@dataclass
class CheckReport:
    failures: list[str] = field(default_factory=list)
    copy_sim: float = 0.0

    @property
    def passed(self) -> bool:
        return not self.failures


def check_copy(text: str, sources: dict[str, str], report: CheckReport) -> None:
    for sid, stext in sources.items():
        sim = copy_similarity(text, stext)
        run = longest_common_run(text, stext)
        report.copy_sim = max(report.copy_sim, sim)
        if sim > COPY_SIM_MAX:
            report.failures.append(f"too close to {sid} (overlap {sim:.0%})")
        elif run >= COPY_RUN_MAX:
            report.failures.append(f"copies a {run}-word phrase from {sid}")


def check_idea_text(
    hook: str, angle: str, sources: dict[str, str], extra_banned: list[str] | None = None
) -> CheckReport:
    report = CheckReport()
    hits = banned_hits(f"{hook}\n{angle}", extra_banned)
    if hits:
        report.failures.append("banned phrasing: " + ", ".join(sorted(set(hits))))
    if len(hook) > HOOK_MAX_CHARS:
        report.failures.append(f"hook is {len(hook)} chars (max {HOOK_MAX_CHARS})")
    if looks_title_case(hook):
        report.failures.append("hook is in Title Case, reads like a blog headline")
    elif ":" in hook.rstrip(":") and looks_title_case(hook.split(":")[0], min_words=2):
        report.failures.append("hook uses a 'Title: Subtitle' headline shape")
    check_copy(f"{hook} {angle}", sources, report)
    return report


def check_post_texts(
    posts: list[str], sources: dict[str, str], extra_banned: list[str] | None = None
) -> CheckReport:
    report = CheckReport()
    for i, text in enumerate(posts, start=1):
        if len(text) > POST_MAX_CHARS:
            report.failures.append(f"post {i} is {len(text)} chars (max {POST_MAX_CHARS})")
    hits = banned_hits("\n".join(posts), extra_banned)
    if hits:
        report.failures.append("banned phrasing: " + ", ".join(sorted(set(hits))))
    check_copy(" ".join(posts), sources, report)
    return report
