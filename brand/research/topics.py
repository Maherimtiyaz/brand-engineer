"""Daily tech/AI research: what people in the field are talking about today.

Free sources, no API keys:
  hn       Hacker News stories from the last 36 hours (Algolia API)
  papers   Hugging Face daily papers (community-upvoted AI papers)
  rss      any RSS/Atom feeds listed under `feeds:` in profile.yaml

Each item becomes a Topic. Topics are filtered to tech/AI with keywords
(built-in ones plus your profile's `topics:`), ranked by relevance to you,
popularity within its source and freshness, and the best few get drafts.
"""
from __future__ import annotations

import html
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Callable, Iterable

import httpx

USER_AGENT = "brand-engineer/0.2 (personal research tool)"

DEFAULT_KEYWORDS = [
    "ai", "llm", "llms", "gpt", "claude", "gemini", "llama", "qwen", "mistral", "deepseek", "openai",
    "anthropic", "agent", "agents", "rag", "embedding", "embeddings", "inference",
    "fine-tun", "transformer", "diffusion", "eval", "evals", "benchmark", "prompt", "token", "gpu",
    "cuda", "nvidia", "machine learning", "neural", "reasoning", "copilot", "cursor", "mcp",
    "vector", "ollama", "open-source", "open source", "python", "rust", "postgres", "sqlite",
    "kubernetes", "database", "compiler", "programming", "developer", "software",
]


@dataclass
class TopicIn:
    source: str
    title: str
    url: str
    summary: str = ""
    score: int = 0  # points / upvotes in its source
    comments: int = 0
    published_at: str | None = None
    discussion_url: str | None = None


@dataclass
class FetchReport:
    topics: list[TopicIn] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    per_source: dict[str, int] = field(default_factory=dict)


def _client(client: httpx.Client | None) -> httpx.Client:
    return client or httpx.Client(timeout=20, headers={"User-Agent": USER_AGENT}, follow_redirects=True)


def _clean(text: str | None, limit: int = 600) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


# -------------------------------------------------------------- sources --

def fetch_hn(client: httpx.Client, hours: int = 36, min_points: int = 40, limit: int = 100) -> list[TopicIn]:
    since = int(time.time()) - hours * 3600
    r = client.get(
        "https://hn.algolia.com/api/v1/search",
        params={"tags": "story", "numericFilters": f"created_at_i>{since},points>{min_points}", "hitsPerPage": limit},
    )
    r.raise_for_status()
    out = []
    for h in r.json().get("hits", []):
        if not h.get("title"):
            continue
        discussion = f"https://news.ycombinator.com/item?id={h['objectID']}"
        out.append(TopicIn(
            source="hn", title=h["title"], url=h.get("url") or discussion,
            summary=_clean(h.get("story_text")), score=int(h.get("points") or 0),
            comments=int(h.get("num_comments") or 0), published_at=h.get("created_at"),
            discussion_url=discussion,
        ))
    return out


def fetch_hf_papers(client: httpx.Client, limit: int = 30) -> list[TopicIn]:
    r = client.get("https://huggingface.co/api/daily_papers", params={"limit": limit})
    r.raise_for_status()
    out = []
    for item in r.json():
        p = item.get("paper") or {}
        pid = p.get("id")
        if not pid:
            continue
        out.append(TopicIn(
            source="papers", title=item.get("title") or p.get("title", ""),
            url=f"https://huggingface.co/papers/{pid}",
            summary=_clean(p.get("ai_summary") or p.get("summary") or item.get("summary")),
            score=int(p.get("upvotes") or 0), comments=int(item.get("numComments") or 0),
            published_at=item.get("publishedAt"),
        ))
    return out


_ATOM = "{http://www.w3.org/2005/Atom}"


def _iso(value: str | None) -> str | None:
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError):
        return value


def parse_feed(xml_text: str, source: str = "rss", limit: int = 20) -> list[TopicIn]:
    root = ET.fromstring(xml_text)
    out: list[TopicIn] = []
    for item in root.iter("item"):  # RSS 2.0
        link = (item.findtext("link") or "").strip()
        if link:
            out.append(TopicIn(source=source, title=_clean(item.findtext("title"), 300), url=link,
                               summary=_clean(item.findtext("description")), published_at=_iso(item.findtext("pubDate"))))
    for entry in root.iter(f"{_ATOM}entry"):  # Atom
        # not `a or b`: an Element with no children is falsy
        link_el = entry.find(f"{_ATOM}link[@rel='alternate']")
        if link_el is None:
            link_el = entry.find(f"{_ATOM}link")
        link = link_el.get("href", "").strip() if link_el is not None else ""
        if link:
            summary = entry.findtext(f"{_ATOM}summary") or entry.findtext(f"{_ATOM}content")
            out.append(TopicIn(source=source, title=_clean(entry.findtext(f"{_ATOM}title"), 300), url=link,
                               summary=_clean(summary),
                               published_at=entry.findtext(f"{_ATOM}published") or entry.findtext(f"{_ATOM}updated")))
    return out[:limit]


def fetch_feed(client: httpx.Client, url: str) -> list[TopicIn]:
    r = client.get(url)
    r.raise_for_status()
    host = re.sub(r"^www\.", "", httpx.URL(url).host)
    return parse_feed(r.text, source=f"rss:{host}")


def fetch_all(feeds: Iterable[str] = (), client: httpx.Client | None = None,
              sources: dict[str, Callable[[httpx.Client], list[TopicIn]]] | None = None) -> FetchReport:
    """Fetch every source. One failing source is recorded and the rest still run."""
    c = _client(client)
    jobs: dict[str, Callable[[httpx.Client], list[TopicIn]]] = dict(sources or {"hn": fetch_hn, "papers": fetch_hf_papers})
    for url in feeds:
        jobs[f"rss {url}"] = lambda cl, u=url: fetch_feed(cl, u)
    report = FetchReport()
    for name, job in jobs.items():
        try:
            items = job(c)
            report.topics += items
            report.per_source[name] = len(items)
        except Exception as e:  # noqa: BLE001 - network sources fail independently
            report.errors.append(f"{name}: {type(e).__name__}: {str(e)[:150]}")
    if client is None:
        c.close()
    return report


# -------------------------------------------------------------- ranking --

def keyword_list(profile_topics: Iterable[str] = ()) -> list[str]:
    return [k.lower() for k in profile_topics if k] + DEFAULT_KEYWORDS


def matched_keywords(text: str, keywords: Iterable[str]) -> list[str]:
    low = text.lower()
    hits = []
    for k in keywords:
        # whole word for short keywords ("ai" must not match "said"), prefix match for longer ones
        pattern = rf"\b{re.escape(k)}\b" if len(k) <= 4 else rf"\b{re.escape(k)}"
        if re.search(pattern, low) and k not in hits:
            hits.append(k)
    return hits


@dataclass
class RankedTopic:
    topic_id: str
    title: str
    url: str
    source: str
    summary: str
    score: float
    matched: list[str]
    discussion_url: str | None = None


def rank(rows: list[dict], profile_topics: Iterable[str] = (), now: datetime | None = None) -> list[RankedTopic]:
    """Rank stored topics for drafting.

    relevance  your profile topics count 3x, built-in tech/AI words 1x, half
               if only in the summary (capped)
    popularity percentile of its score within the same source (HN points and
               paper upvotes aren't comparable, so each source is ranked on its own)
    freshness  linear decay over 3 days
    A topic matching no keyword at all is dropped: it isn't tech/AI.
    """
    now = now or datetime.now(timezone.utc)
    own = [k.lower() for k in profile_topics if k]
    by_source: dict[str, list[int]] = {}
    for r in rows:
        by_source.setdefault(r["source"], []).append(r["score"] or 0)
    ranked = []
    for r in rows:
        title, summary = r["title"], r["summary"] or ""
        own_t, own_s = matched_keywords(title, own), matched_keywords(summary, own)
        base_t, base_s = matched_keywords(title, DEFAULT_KEYWORDS), matched_keywords(summary, DEFAULT_KEYWORDS)
        if not (own_t or own_s or base_t or base_s):
            continue
        # a keyword in the title counts fully; one only in the summary counts half
        points = (3 * len(own_t) + 1.5 * len(set(own_s) - set(own_t))
                  + len(base_t) + 0.5 * len(set(base_s) - set(base_t)))
        relevance = min(1.0, points / 6)
        scores = by_source[r["source"]]
        if max(scores) == 0:  # RSS has no votes: neutral
            popularity = 0.5
        else:
            popularity = sum(1 for s in scores if s <= (r["score"] or 0)) / len(scores)
        own_hits = own_t + [k for k in own_s if k not in own_t]
        base_hits = base_t + [k for k in base_s if k not in base_t]
        fresh = 0.5
        if r["published_at"]:
            try:
                age_h = (now - datetime.fromisoformat(r["published_at"].replace("Z", "+00:00"))).total_seconds() / 3600
                fresh = max(0.0, 1 - age_h / 72)
            except ValueError:
                pass
        total = round(0.5 * relevance + 0.35 * popularity + 0.15 * fresh, 3)
        ranked.append(RankedTopic(r["id"], r["title"], r["url"], r["source"], r["summary"] or "", total,
                                  own_hits + [h for h in base_hits if h not in own_hits], r["discussion_url"]))
    ranked.sort(key=lambda t: t.score, reverse=True)
    return ranked


def pick(ranked: list[RankedTopic], n: int, per_source: int = 2) -> list[RankedTopic]:
    """The top n, with at most `per_source` from any one source so one busy feed doesn't take every slot."""
    chosen: list[RankedTopic] = []
    counts: dict[str, int] = {}
    for t in ranked:
        if counts.get(t.source, 0) < per_source:
            chosen.append(t)
            counts[t.source] = counts.get(t.source, 0) + 1
        if len(chosen) == n:
            break
    return chosen
