from types import SimpleNamespace

import httpx
import pytest

from brand.collect.x_api import XApiCollector
from brand.config import LLMConfig
from brand.llm import LLMClient, LLMError, LLMTimeout, extract_json
from brand.models import AnnotationOut, Idea
from brand.track.metrics import build_metrics_report, import_csv

GOOD = ('{"hook_type":"common_mistake","structure":"mistake_correction","value_type":"practical_tip",'
        '"depth":"low","format":"short_post","topic":"rag","pattern":"Most do X; do Y"}')


class FakeCompletions:
    def __init__(self, replies, reject_schema=False):
        self.replies = list(replies)
        self.reject_schema = reject_schema
        self.kwargs = []

    def create(self, **kw):
        from openai import BadRequestError

        self.kwargs.append(kw)
        rf = kw.get("response_format") or {}
        if self.reject_schema and rf.get("type") == "json_schema":
            req = httpx.Request("POST", "http://x")
            raise BadRequestError("no schema", response=httpx.Response(400, request=req), body=None)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        content, finish = r if isinstance(r, tuple) else (r, "stop")
        msg = SimpleNamespace(content=content)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish)])


def _client(fake):
    cfg = LLMConfig(role="cheap", model="m", base_url="http://x", api_key="k", temperature=0)
    return LLMClient(config=cfg, client=SimpleNamespace(chat=SimpleNamespace(completions=fake)))


def test_extract_json_handles_fences_and_chatter():
    assert extract_json('Sure!\n```json\n{"a": 1}\n```') == '{"a": 1}'
    assert extract_json('Here you go: {"a": 1} hope it helps') == '{"a": 1}'


def test_llm_falls_back_when_schema_unsupported():
    fake = FakeCompletions([GOOD], reject_schema=True)
    out = _client(fake).complete_json("s", "u", AnnotationOut)
    assert out.hook_type == "common_mistake"
    assert [k.get("response_format", {}).get("type") for k in fake.kwargs] == ["json_schema", "json_object"]


def test_llm_retries_once_with_validation_error():
    bad = GOOD.replace("common_mistake", "made_up_label")
    fake = FakeCompletions([bad, GOOD])
    assert _client(fake).complete_json("s", "u", AnnotationOut).hook_type == "common_mistake"
    assert "invalid" in fake.kwargs[1]["messages"][-1]["content"]


def test_llm_gives_up_after_two_bad_replies():
    fake = FakeCompletions(["nope", "still nope"])
    with pytest.raises(LLMError):
        _client(fake).complete_json("s", "u", AnnotationOut)


def test_x_api_collector_maps_metrics_and_uses_since_id(db):
    seen = []

    def handler(request: httpx.Request):
        seen.append(request.url)
        if "/users/by/username/" in request.url.path:
            return httpx.Response(200, json={"data": {"id": "42"}})
        return httpx.Response(200, json={"data": [{
            "id": "1900", "text": "short", "created_at": "2026-11-01T00:00:00Z",
            "note_tweet": {"text": "the long version"},
            "public_metrics": {"like_count": 10, "retweet_count": 2, "quote_count": 1, "reply_count": 3,
                               "impression_count": 500, "bookmark_count": 4}}]})

    client = httpx.Client(base_url="https://api.x.com/2", transport=httpx.MockTransport(handler))
    c = XApiCollector("t", ["@someone"], db, max_per_creator=10, client=client)
    posts = c.fetch()
    assert posts[0].text == "the long version" and posts[0].reposts == 3 and posts[0].external_id == "1900"
    db.add_post(posts[0])
    XApiCollector("t", ["someone"], db, client=client).fetch()
    assert seen[-1].params["since_id"] == "1900"
    assert c.stats.est_cost_usd == 0.015


def test_metrics_import_and_report(db, tmp_path):
    csv_path = tmp_path / "account_analytics_content.csv"
    csv_path.write_text(
        "﻿Post id,Date,Post text,Post Link,Impressions,Likes,Engagements,Bookmarks,Replies,Reposts,Profile visits\n"
        "111,2026-11-01,a,https://x.com/me/status/111,1000,10,40,1,2,3,4\n"
        "222,2026-11-02,b,https://x.com/me/status/222,3000,50,150,5,6,7,8\n"
        "333,2026-11-03,c,https://x.com/me/status/333,2000,20,60,0,1,1,0\n",
        encoding="utf-8",
    )
    n, warnings = import_csv(db, csv_path)
    assert n == 3 and not warnings
    idea = Idea(id="i_1", hook="h", angle="a", hook_type="misconception", structure="claim_reason_rule", format="short_post")
    db.record_published(x_post_id="222", url=None, text="b", draft_id=None, idea=idea)
    r = build_metrics_report(db)
    assert r["baseline"]["median_impressions"] == 2000
    assert r["by"]["hook_type"]["misconception"]["vs_baseline_impressions"] == 1.5


def test_llm_sends_output_cap_and_keeps_schema_out_of_prompt_in_schema_mode():
    fake = FakeCompletions([GOOD])
    _client(fake).complete_json("s", "u", AnnotationOut, max_tokens=400)
    kw = fake.kwargs[0]
    assert kw["max_tokens"] == 400
    assert '"properties"' not in kw["messages"][0]["content"]


def test_llm_downgrades_when_output_is_cut_off():
    # constrained mode emits whitespace until the cap; json_object mode then works
    fake = FakeCompletions([("   \n\n   ", "length"), GOOD])
    client = _client(fake)
    assert client.complete_json("s", "u", AnnotationOut).hook_type == "common_mistake"
    assert client.mode == "json_object"
    assert '"properties"' in fake.kwargs[1]["messages"][0]["content"]  # schema now in the prompt


def test_llm_timeout_is_reported_once_without_hidden_retries():
    from openai import APITimeoutError

    fake = FakeCompletions([APITimeoutError(request=httpx.Request("POST", "http://x"))])
    with pytest.raises(LLMTimeout) as e:
        _client(fake).complete_json("s", "u", AnnotationOut)
    assert len(fake.kwargs) == 1 and "longer than" in str(e.value)


def test_annotation_stops_after_a_timeout(loaded_db):
    from brand.analyze.annotate import annotate_pending

    class Slow:
        model_name = "slow"
        calls = 0

        def complete_json(self, *a, **k):
            Slow.calls += 1
            raise LLMTimeout("too slow")

    stats = annotate_pending(loaded_db, Slow())
    assert Slow.calls == 1 and stats.done == 0 and len(stats.errors) == 1
