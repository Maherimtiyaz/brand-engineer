import re
import shutil

import pytest

from brand.config import Settings
from brand.daily import AlreadyRunning, run_daily
from brand.db import Database
from brand.models import AnnotationOut, IdeaOut, IdeasOut, RubricOut
from tests.conftest import SAMPLE, FakeLLM


def _cheap():
    return FakeLLM({
        AnnotationOut: lambda s, u: AnnotationOut(
            hook_type="common_mistake", structure="mistake_correction", value_type="engineering_lesson",
            depth="medium", format="short_post", topic="rag", pattern="Most do X; do Y"),
        RubricOut: lambda s, u: RubricOut(specific=4, defensible=4, uses_experience=4, x_native=4, verdict="pass"),
    })


def _strong(db):
    def ideas(system, user):
        pid = re.search(r"\[(p_\d+)\]", user).group(1)  # a post id actually shown in the prompt
        return IdeasOut(ideas=[IdeaOut(
            hook="Our RAG answers got better when we retrieved fewer chunks.",
            angle="40 to 8 chunks with a reranker: 71% to 83% on our eval set.",
            hook_type="common_mistake", structure="mistake_correction", format="short_post",
            from_notes=["2026-11-20.md"], source_ids=[pid])])
    return FakeLLM({IdeasOut: ideas})


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Daily runs fetch topics from the internet; these tests use none."""
    from brand.research import topics

    monkeypatch.setattr(topics, "fetch_all", lambda feeds=(): topics.FetchReport())


@pytest.fixture
def env(tmp_path):
    settings = Settings(data_dir=tmp_path)
    (tmp_path / "inbox").mkdir()
    shutil.copy(SAMPLE, tmp_path / "inbox" / "batch.jsonl")
    db = Database(settings.db_path)
    yield settings, db
    db.close()


def _add_note(settings):
    settings.notes_dir.mkdir(parents=True, exist_ok=True)
    (settings.notes_dir / "2026-11-20.md").write_text("Cut chunks 40 -> 8, accuracy 71% -> 83%.")


def _status(result):
    return {s.name: s.status for s in result.steps}


def test_full_daily_run(env):
    settings, db = env
    _add_note(settings)
    result = run_daily(db, settings, _cheap(), _strong(db))
    st = _status(result)
    assert st == {"import inbox": "ok", "x sync": "skipped", "topics": "ok", "annotate": "ok", "strategy": "ok",
                  "drafts": "skipped", "ideas": "ok"}
    assert db.count("posts") == 24 and len(db.list_ideas("candidate")) == 1
    assert not list((settings.data_dir / "inbox").glob("*.jsonl"))  # moved to done/
    assert len(list((settings.data_dir / "inbox" / "done").glob("*.jsonl"))) == 1
    digest = (settings.data_dir / "digest" / "latest.md").read_text()
    assert "fewer chunks" in digest and "(new)" in digest and "brand ideas review" in digest
    assert not (settings.data_dir / ".daily.lock").exists()


def test_second_run_does_only_new_work(env):
    settings, db = env
    _add_note(settings)
    run_daily(db, settings, _cheap(), _strong(db), max_pending=1)
    cheap = _cheap()
    st = _status(run_daily(db, settings, cheap, _strong(db), max_pending=1))
    assert st["import inbox"] == "skipped" and st["annotate"] == "skipped" and st["strategy"] == "skipped"
    assert st["ideas"] == "skipped"  # 1 candidate already waiting
    assert cheap.calls == []


def test_ideas_only_when_something_is_new(env):
    import os
    import time

    settings, db = env
    _add_note(settings)
    run_daily(db, settings, _cheap(), _strong(db))
    st = _status(run_daily(db, settings, _cheap(), _strong(db)))
    assert st["ideas"] == "skipped"  # same note, same research: would repeat
    note = settings.notes_dir / "2026-11-20.md"
    later = time.time() + 5
    os.utime(note, (later, later))  # you edited the note
    assert _status(run_daily(db, settings, _cheap(), _strong(db)))["ideas"] == "ok"


def test_no_notes_means_no_ideas(env):
    settings, db = env
    strong = _strong(db)
    result = run_daily(db, settings, _cheap(), strong)
    assert _status(result)["ideas"] == "skipped" and strong.calls == []
    assert "Add a note" in result.digest_path.read_text()


def test_a_failing_step_does_not_stop_the_rest(env):
    settings, db = env
    _add_note(settings)

    class Broken:
        model_name = "broken"

        def complete_json(self, *a, **k):
            raise RuntimeError("boom")

    result = run_daily(db, settings, _cheap(), Broken())
    st = _status(result)
    assert st["annotate"] == "ok" and st["strategy"] == "ok" and st["ideas"] == "failed"
    assert result.failed and "Some steps failed" in result.digest_path.read_text()


def test_overlapping_runs_are_refused(env):
    settings, db = env
    (settings.data_dir / ".daily.lock").write_text("123")
    with pytest.raises(AlreadyRunning):
        run_daily(db, settings, _cheap(), None)
