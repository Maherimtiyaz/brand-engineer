from datetime import date

from brand.analyze.annotate import annotate_pending
from brand.analyze.strategy import build_report
from brand.generate.checks import (
    banned_hits, check_idea_text, check_post_texts, copy_similarity, longest_common_run, looks_title_case,
)
from brand.generate.context import Note, Profile
from brand.generate.critique import generate_ideas
from brand.generate.ideate import build_context, next_idea_ids, resolve
from brand.generate.write import write_draft
from brand.models import (
    AnnotationOut, DraftOut, DraftVariant, IdeaOut, IdeasOut, RubricOut,
)
from tests.conftest import FakeLLM

NOTE = Note(id="2026-11-20.md", text="Cut RAG chunks from 40 to 8 with a reranker. Eval accuracy 71% -> 83%.")


def _ctx(db, notes=(NOTE,)):
    ann = FakeLLM({AnnotationOut: lambda s, u: AnnotationOut(
        hook_type="contrarian_claim", structure="claim_reason_rule", value_type="engineering_lesson",
        depth="medium", format="short_post", topic="rag", pattern="Popular belief X is wrong; do Y")})
    annotate_pending(db, ann)
    return build_context(db, build_report(db), Profile(role="AI engineer"), list(notes))


def _good(source_id, **kw):
    base = dict(hook="Our RAG answers got better when we retrieved fewer chunks.",
                angle="Going from 40 to 8 chunks with a reranker took eval accuracy from 71% to 83%.",
                hook_type="contrarian_claim", structure="claim_reason_rule", format="short_post",
                from_notes=["2026-11-20.md"], source_ids=[source_id])
    base.update(kw)
    return IdeaOut(**base)


# ---------------------------------------------------------------- checks --

def test_banned_phrases_and_title_case():
    assert banned_hits("A Deep Dive into RAG") == ["Deep Dive"]
    assert banned_hits("Our evals were wrong") == []
    assert looks_title_case("Accelerating Retrieval-Augmented Generation With Novel Techniques")
    assert not looks_title_case("A bigger context window made our RAG worse")
    assert not looks_title_case("Your AI agent probably doesn't need another framework")


def test_headline_hooks_fail():
    r = check_idea_text("Building With the New LLM Framework: A Deep Dive into RAG Capabilities", "x", {})
    assert not r.passed
    assert any("banned" in f for f in r.failures)


def test_copy_detection():
    src = "The most reliable agent I've shipped is a for loop with a max of 3 iterations."
    assert copy_similarity("The most reliable agent I've shipped is a for loop", src) > 0.9
    assert longest_common_run("honestly the most reliable agent I've shipped is a for loop", src) >= 7
    assert not check_idea_text("Our support agent got simpler", "We removed two tools.", {"p_1": src}).failures
    assert check_idea_text("The most reliable agent I've shipped is a for loop", "", {"p_1": src}).failures


def test_post_length_check():
    assert check_post_texts(["x" * 281], {}).failures
    assert not check_post_texts(["short and fine"], {}).failures


# ---------------------------------------------------------- source join --

def test_resolve_keeps_only_real_sources_and_notes(loaded_db):
    ctx = _ctx(loaded_db)
    real = next(iter(ctx.posts))
    idea = resolve(_good(real, source_ids=[real, f"[{real}]", "p_999", "https://made.up/1"],
                         from_notes=["2026-11-20.md", "imaginary.md"]), ctx, "i_x")
    assert [s.post_id for s in idea.sources] == [real]
    post = ctx.posts[real]
    assert idea.sources[0].creator == post.creator and idea.sources[0].url == post.url
    assert idea.from_notes == ["2026-11-20.md"]
    assert idea.inspired_by == ["@" + post.creator]


def test_idea_ids_continue_within_week(loaded_db):
    d = date(2026, 11, 26)
    assert next_idea_ids(loaded_db, 2, d) == ["i_2026w48_01", "i_2026w48_02"]


# ---------------------------------------------------------- critic loop --

def test_generate_keeps_good_revises_bad_drops_hopeless(loaded_db):
    ctx = _ctx(loaded_db)
    real = next(iter(ctx.posts))
    candidates = IdeasOut(ideas=[
        _good(real),
        _good(real, hook="A Comprehensive Guide To RAG Best Practices"),  # fixed by revision
        _good("p_999", hook="Unlocking The Future Of Agents"),  # still bad after revision
    ])
    revisions = iter([
        _good(real, hook="Retrieving fewer chunks fixed our RAG accuracy."),
        _good("p_999", hook="Unlocking The Future Of Agents, Again"),
    ])
    ideator = FakeLLM({IdeasOut: lambda s, u: candidates, IdeaOut: lambda s, u: next(revisions)})
    critic = FakeLLM({RubricOut: lambda s, u: RubricOut(specific=4, defensible=4, uses_experience=5,
                                                        x_native=4, verdict="pass")})
    run = generate_ideas(loaded_db, ideator, critic, ctx, n=3, keep=5)
    assert len(run.kept) == 2 and len(run.dropped) == 1 and run.revisions == 2
    assert all(i.sources for i in run.kept)
    assert ideator.count(IdeaOut) == 2
    assert critic.count(RubricOut) == 2  # the rubric never sees ideas that fail hard checks
    stored = loaded_db.list_ideas("candidate")
    assert {i.id for i in stored} == {i.id for i in run.kept}
    assert stored[0].critique.score == 4.25


def test_idea_without_note_fails_when_notes_exist(loaded_db):
    ctx = _ctx(loaded_db)
    real = next(iter(ctx.posts))
    ideator = FakeLLM({IdeasOut: lambda s, u: IdeasOut(ideas=[_good(real, from_notes=[])]),
                       IdeaOut: lambda s, u: _good(real, from_notes=[])})
    run = generate_ideas(loaded_db, ideator, None, ctx, n=1, keep=5)
    assert not run.kept and "not grounded" in " ".join(run.dropped[0].critique.failures)


def test_rejection_reasons_reach_the_prompt(loaded_db):
    ctx = _ctx(loaded_db)
    real = next(iter(ctx.posts))
    ideator = FakeLLM({IdeasOut: lambda s, u: IdeasOut(ideas=[_good(real)])})
    run = generate_ideas(loaded_db, ideator, None, ctx, n=1)
    loaded_db.set_idea_status(run.kept[0].id, "rejected", "too obvious")
    ctx2 = _ctx(loaded_db)
    generate_ideas(loaded_db, ideator, None, ctx2, n=1)
    assert "too obvious" in ideator.calls[-1][1]


# ---------------------------------------------------------------- writer --

def test_writer_retries_once_then_saves_with_warnings(loaded_db):
    ctx = _ctx(loaded_db)
    real = next(iter(ctx.posts))
    idea = generate_ideas(loaded_db, FakeLLM({IdeasOut: lambda s, u: IdeasOut(ideas=[_good(real)])}),
                          None, ctx, n=1).kept[0]
    long = DraftOut(variants=[DraftVariant(format="short_post", posts=["y" * 300])])
    ok = DraftOut(variants=[DraftVariant(format="short_post", posts=["Fewer chunks, better answers."]),
                            DraftVariant(format="thread", posts=["One.", "Two.", "Three."])])
    replies = iter([long, ok])
    writer = FakeLLM({DraftOut: lambda s, u: next(replies)})
    draft = write_draft(loaded_db, writer, idea, Profile(), [NOTE])
    assert writer.count(DraftOut) == 2 and not draft.warnings
    assert "FIX THESE PROBLEMS" in writer.calls[1][1]
    assert loaded_db.get_idea(idea.id).status == "written"
    assert loaded_db.get_draft(draft.id).variants[1].posts == ["One.", "Two.", "Three."]
