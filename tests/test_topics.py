from datetime import datetime, timezone

import pytest

from brand.config import Settings
from brand.daily import run_daily
from brand.db import Database
from brand.generate.context import Profile
from brand.generate.topic_post import add_variant, chat_turn, draft_topic, post_intent_url
from brand.models import ChatOut, DraftVariant, TopicPostOut
from brand.research.topics import FetchReport, TopicIn, matched_keywords, parse_feed, pick, rank
from tests.conftest import FakeLLM

NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)


def _topics():
    return [
        TopicIn("hn", "Qwen 4 runs a 30B model on a laptop with Ollama", "https://a.example/qwen", score=400,
                published_at="2026-12-09T08:00:00Z", discussion_url="https://news.ycombinator.com/item?id=1"),
        TopicIn("hn", "A history of medieval bread", "https://a.example/bread", score=900,
                published_at="2026-12-09T08:00:00Z"),
        TopicIn("hn", "Show HN: a Postgres extension", "https://a.example/pg", score=60,
                published_at="2026-12-09T08:00:00Z"),
        TopicIn("papers", "Better RAG evals with fewer labels", "https://hf.example/p1", score=50,
                summary="We measure retrieval quality...", published_at="2026-12-08T19:00:00Z"),
    ]


def _rows(db):
    db.add_topics(_topics())
    return db.list_topics("new")


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "brand.db")
    yield d
    d.close()


def test_keywords_match_words_not_substrings():
    assert matched_keywords("He said it was fine", ["ai"]) == []
    assert matched_keywords("AI agents in prod", ["ai", "agent"]) == ["ai", "agent"]


def test_rank_drops_off_topic_and_prefers_profile_topics(db):
    ranked = rank(_rows(db), ["rag", "evals"], now=NOW)
    titles = [r.title for r in ranked]
    assert "A history of medieval bread" not in titles  # most points, but not tech/AI
    assert titles[0] == "Better RAG evals with fewer labels"


def test_add_topics_dedupes_by_url_and_refreshes_score(db):
    assert db.add_topics(_topics()) == 4
    bumped = TopicIn("hn", "Qwen 4 runs a 30B model on a laptop with Ollama", "https://a.example/qwen", score=800)
    assert db.add_topics([bumped]) == 0
    assert db.get_topic("t_001")["score"] == 800


def test_pick_limits_per_source(db):
    ranked = rank(_rows(db), [], now=NOW)
    chosen = pick(ranked, 3, per_source=1)
    assert len({t.source for t in chosen}) == len(chosen)


def test_parse_rss_and_atom():
    rss = """<rss><channel><item><title>LLM news</title><link>https://x.example/1</link>
      <description>&lt;p&gt;Body&lt;/p&gt;</description><pubDate>Tue, 08 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>"""
    atom = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Agents</title>
      <link rel="alternate" href="https://y.example/2"/><summary>Sum</summary><published>2026-12-08T10:00:00Z</published></entry></feed>"""
    (r,) = parse_feed(rss)
    assert (r.title, r.url, r.summary) == ("LLM news", "https://x.example/1", "Body")
    assert r.published_at.startswith("2026-12-08T10:00")
    (a,) = parse_feed(atom)
    assert (a.title, a.url) == ("Agents", "https://y.example/2")


def _writer(skip=False, text="Qwen 4 on a laptop means local evals stop being a toy. Your CI can run them now."):
    def handler(system, user):
        if skip:
            return TopicPostOut(skip=True, skip_reason="not my field")
        return TopicPostOut(hook=text[:60], angle="local models make CI evals cheap", hook_type="observation",
                            structure="single_insight",
                            variants=[DraftVariant(format="short_post", posts=[text]),
                                      DraftVariant(format="thread", posts=[text, "Second post."])])
    return FakeLLM({TopicPostOut: handler})


def test_draft_topic_saves_idea_and_draft(db):
    topic = rank(_rows(db), ["ollama"], now=NOW)[0]
    llm = _writer()
    r = draft_topic(db, llm, topic, Profile(role="AI engineer"), [])
    assert r.draft and r.idea.topic.url == topic.url and r.idea.status == "written"
    assert db.get_topic(topic.topic_id)["status"] == "drafted"
    assert "TODAY'S TOPIC" in llm.calls[0][1] and topic.title in llm.calls[0][1]


def test_draft_topic_skip_marks_topic(db):
    topic = rank(_rows(db), [], now=NOW)[0]
    r = draft_topic(db, _writer(skip=True), topic, Profile(), [])
    assert r.skipped == "not my field" and r.draft is None
    assert db.get_topic(topic.topic_id)["status"] == "skipped"


def test_draft_topic_retries_once_on_banned_phrasing(db):
    topic = rank(_rows(db), [], now=NOW)[0]
    llm = _writer(text="This is a game-changer for local models.")
    r = draft_topic(db, llm, topic, Profile(), [])
    assert llm.count(TopicPostOut) == 2 and r.draft.warnings  # kept, with warnings, for you to edit


def test_daily_writes_drafts_from_topics(tmp_path):
    settings = Settings(data_dir=tmp_path)
    db = Database(settings.db_path)
    llm = _writer()
    result = run_daily(db, settings, None, llm, topic_drafts=2,
                       fetch_topics=lambda feeds: FetchReport(topics=_topics(), per_source={"hn": 3, "papers": 1}))
    st = {s.name: s.status for s in result.steps}
    assert st["topics"] == "ok" and st["drafts"] == "ok" and len(result.new_drafts) == 2
    digest = (tmp_path / "digest" / "latest.md").read_text()
    assert "Drafts ready to post (2)" in digest and "x.com/intent/post?text=" in digest and "brand chat" in digest
    # next day: already-drafted topics aren't drafted again
    again = run_daily(db, settings, None, _writer(), topic_drafts=5,
                      fetch_topics=lambda feeds: FetchReport(topics=_topics()))
    assert len(again.new_drafts) == 1  # only the one tech topic left (bread is off-topic)
    db.close()


def test_daily_stops_drafting_when_too_many_unposted(tmp_path):
    settings = Settings(data_dir=tmp_path)
    db = Database(settings.db_path)
    run_daily(db, settings, None, _writer(), topic_drafts=2, fetch_topics=lambda f: FetchReport(topics=_topics()))
    r = run_daily(db, settings, None, _writer(), topic_drafts=2, max_unposted=2,
                  fetch_topics=lambda f: FetchReport(topics=_topics()))
    assert {s.name: s.detail for s in r.steps}["drafts"].startswith("2 drafts not posted")
    db.close()


def test_chat_turn_and_saving_a_variant(db):
    topic = rank(_rows(db), [], now=NOW)[0]
    r = draft_topic(db, _writer(), topic, Profile(), [])
    llm = FakeLLM({ChatOut: lambda s, u: ChatOut(reply="Shorter:", posts=["Local evals in CI are cheap now."])})
    out = chat_turn(llm, Profile(), [], r.idea, r.draft.variants[0].posts, [], "make it shorter")
    assert "AUTHOR: make it shorter" in llm.calls[0][1] and out.posts
    assert add_variant(db, r.draft, out.posts) == 3
    assert db.get_draft(r.draft.id).variants[2].posts == ["Local evals in CI are cheap now."]


def test_post_intent_url_encodes_text():
    assert post_intent_url("a b&c #x") == "https://x.com/intent/post?text=a%20b%26c%20%23x"
