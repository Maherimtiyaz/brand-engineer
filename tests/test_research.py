import json

from brand.analyze.annotate import annotate_pending
from brand.analyze.strategy import build_report, relative_scores
from brand.collect.manual import JsonlCollector, parse_record
from brand.models import AnnotationOut, PostIn
from tests.conftest import FakeLLM


def test_ids_are_stable_and_sequential(loaded_db):
    ids = [p.id for p in loaded_db.list_posts()]
    assert ids[:3] == ["p_001", "p_002", "p_003"]
    assert len(ids) == 24


def test_reimport_does_not_duplicate_and_refreshes_metrics(loaded_db, tmp_path):
    first = loaded_db.list_posts()[0]
    f = tmp_path / "again.jsonl"
    f.write_text(json.dumps({"creator": first.creator, "text": first.text, "url": first.url, "likes": 99999}) + "\n")
    new, _ = loaded_db.add_post(JsonlCollector(f).fetch()[0])
    assert loaded_db.count("posts") == 24
    assert loaded_db.get_posts([first.id])[first.id].likes == 99999


def test_same_text_without_url_is_deduplicated(db):
    a, created_a = db.add_post(PostIn(creator="@x", text="Hello   world"))
    b, created_b = db.add_post(PostIn(creator="x", text="hello world"))
    assert a == b and created_a and not created_b


def test_parse_record_accepts_legacy_field_names():
    p = parse_record({"author": "@karpathy", "content": "Simple first.", "link": "https://twitter.com/karpathy/status/123",
                      "date": "2024-01-01", "topics": ["AI", "eng"], "like_count": "1.2k"})
    assert p.creator == "karpathy" and p.text == "Simple first."
    assert p.external_id == "123" and p.likes == 1200 and p.topic == "AI, eng"


def test_bad_lines_are_reported_not_fatal(tmp_path):
    f = tmp_path / "x.jsonl"
    f.write_text('{"creator": "a", "text": "ok"}\nnot json\n{"creator": "b"}\n')
    c = JsonlCollector(f)
    assert len(c.fetch()) == 1 and len(c.errors) == 2


def _annotator():
    def handler(system, user):
        hook = "common_mistake" if "Most" in user else "surprising_result" if any(ch.isdigit() for ch in user) else "observation"
        return AnnotationOut(hook_type=hook, structure="claim_reason_rule", value_type="engineering_lesson",
                             depth="medium", format="short_post", topic="ai eng", pattern="Most do X; do Y")
    return FakeLLM({AnnotationOut: handler})


def test_annotation_is_cached(loaded_db):
    llm = _annotator()
    s1 = annotate_pending(loaded_db, llm)
    s2 = annotate_pending(loaded_db, llm)
    assert s1.done == 24 and s2.done == 0 and s2.skipped_cached == 24
    assert llm.count(AnnotationOut) == 24


def test_relative_scores_normalise_per_creator(loaded_db):
    scores = relative_scores(loaded_db.list_posts())
    # every demo creator has 6 posts with metrics, so every post is scored
    assert len(scores) == 24
    # the announcement posts score far below their creator's median
    low = [p for p in loaded_db.list_posts() if "hiring" in p.text][0]
    assert scores[low.id] < 0.2


def test_strategy_report_ranks_by_engagement(loaded_db):
    annotate_pending(loaded_db, _annotator())
    report = build_report(loaded_db)
    assert report["ranking"] == "relative_engagement"
    assert report["posts_analyzed"] == 24
    hooks = {e["label"]: e for e in report["dimensions"]["hook_type"]}
    # "observation" here = posts with no number and no "Most": mostly the weak announcements
    assert hooks["observation"]["lift"] < hooks["surprising_result"]["lift"]
    assert report["patterns"] and all(p["example_ids"] for p in report["patterns"])


def test_strategy_report_falls_back_to_frequency_without_metrics(db):
    for i in range(4):
        db.add_post(PostIn(creator="a", text=f"Post number {i} about Most things"))
    annotate_pending(db, _annotator())
    report = build_report(db)
    assert report["ranking"] == "frequency"
    assert report["dimensions"]["hook_type"][0]["lift"] is None
