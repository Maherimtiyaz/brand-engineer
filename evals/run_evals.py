"""Evals: is the pipeline getting better or worse after a prompt or model change?

Two modes:

  python evals/run_evals.py
      Offline. Runs the hard checks over evals/cases.jsonl (hand-labelled good
      and bad hooks) and reports whether each is classified correctly. Run it
      after editing brand/generate/checks.py.

  python evals/run_evals.py --annotate [--model qwen2.5:3b]
      Uses your LLM. Labels the 24 demo posts and scores hook_type against
      hand-labelled answers in evals/annotation_gold.jsonl. Use it to pick the
      model for LLM_CHEAP_MODEL: compare accuracy and seconds per post.

  python evals/run_evals.py --live [--runs 3]
      Uses your configured LLM. Builds a throwaway database from the demo
      sample, runs annotate -> strategy -> ideas generate with the fixed note
      in evals/note.md, and prints pass rates. Run it before and after a
      prompt change and compare the numbers.
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from brand.generate.checks import check_idea_text  # noqa: E402


def offline() -> int:
    cases = [json.loads(line) for line in (ROOT / "evals" / "cases.jsonl").read_text().splitlines() if line.strip()]
    wrong = 0
    for c in cases:
        sources = {"src": c["source"]} if c.get("source") else {}
        r = check_idea_text(c["hook"], c["angle"], sources)
        got = "pass" if r.passed else "fail"
        ok = got == c["expect"]
        wrong += not ok
        mark = "ok  " if ok else "MISS"
        print(f"{mark} {c['id']:<12} expected {c['expect']}, got {got}  {'; '.join(r.failures)[:90]}")
    print(f"\n{len(cases) - wrong}/{len(cases)} classified correctly")
    return 1 if wrong else 0


def annotate_eval(model: str | None) -> int:
    import time
    from collections import Counter
    from dataclasses import replace

    from brand.analyze.annotate import annotate_post
    from brand.collect.manual import JsonlCollector
    from brand.config import llm_config
    from brand.llm import LLMClient, LLMError
    from brand.models import Post

    cfg = llm_config("cheap")
    if model:
        cfg = replace(cfg, model=model)
    llm = LLMClient(config=cfg)
    gold = [json.loads(l) for l in (ROOT / "evals" / "annotation_gold.jsonl").read_text().splitlines() if l.strip()]
    posts = JsonlCollector(ROOT / "data" / "imports" / "sample_demo.jsonl").fetch()
    print(f"model={llm.model_name}  posts={len(gold)}")
    right, labels, times = 0, Counter(), []
    for g in gold:
        p = posts[g["post"] - 1]
        start = time.monotonic()
        try:
            ann = annotate_post(llm, Post(id=f"p_{g['post']:03d}", **p.model_dump()))
        except LLMError as e:
            print(f"ERR  p_{g['post']:03d} {e}")
            return 1
        times.append(time.monotonic() - start)
        ok = ann.hook_type in g["hook_type"]
        right += ok
        labels[ann.hook_type] += 1
        mark = "ok  " if ok else "MISS"
        expect = "" if ok else f"  (expected {'/'.join(g['hook_type'])})"
        print(f"{mark} p_{g['post']:03d} {times[-1]:5.1f}s {ann.hook_type:<18} {p.text[:50]}{expect}")
    acc = right / len(gold)
    print(f"\nhook_type accuracy: {right}/{len(gold)} = {acc:.0%}")
    print(f"distinct labels used: {len(labels)}  most common: {labels.most_common(1)[0][0]} "
          f"({labels.most_common(1)[0][1]}/{len(gold)})")
    print(f"seconds per post: median {sorted(times)[len(times) // 2]:.1f}, first {times[0]:.1f}")
    print("Rough guide: 75%+ is good enough for the strategy report; under 60% the report is noise.")
    return 0


def live(runs: int) -> int:
    from brand.analyze.annotate import annotate_pending
    from brand.analyze.strategy import build_report
    from brand.collect.base import store
    from brand.collect.manual import JsonlCollector
    from brand.db import Database
    from brand.generate.checks import banned_hits
    from brand.generate.context import Note, Profile
    from brand.generate.critique import generate_ideas, hard_check
    from brand.generate.ideate import build_context, generate_candidates, resolve
    from brand.llm import LLMClient

    note = Note(id="note.md", text=(ROOT / "evals" / "note.md").read_text(encoding="utf-8"))
    profile = Profile(role="AI engineer", audience="Engineers shipping LLM features", pillars=["RAG", "evals", "agents"])
    cheap, strong = LLMClient("cheap"), LLMClient("strong")
    print(f"cheap={cheap.model_name} strong={strong.model_name}")

    with tempfile.TemporaryDirectory() as tmp:
        db = Database(Path(tmp) / "eval.db")
        store(db, JsonlCollector(ROOT / "data" / "imports" / "sample_demo.jsonl").fetch())
        stats = annotate_pending(db, cheap)
        print(f"annotated {stats.done}, errors {len(stats.errors)}")
        ctx = build_context(db, build_report(db), profile, [note])

        raw_rates, final_counts, scores = [], [], []
        for i in range(1, runs + 1):
            # 1) raw ideator output, before the critic: how good is the prompt alone?
            outs = generate_candidates(strong, ctx, 10)
            ideas = [resolve(o, ctx, f"r{i}_{k}") for k, o in enumerate(outs)]
            checks = [hard_check(idea, ctx) for idea in ideas]
            raw = {
                "pass_hard_checks": mean(c.passed for c in checks),
                "no_banned_phrases": mean(not banned_hits(f"{x.hook} {x.angle}") for x in ideas),
                "has_valid_source": mean(bool(x.sources) for x in ideas),
                "cites_note": mean(bool(x.from_notes) for x in ideas),
                "max_copy_sim": max((c.copy_sim for c in checks), default=0),
            }
            raw_rates.append(raw)
            # 2) full loop with critic
            run = generate_ideas(db, strong, cheap, ctx, n=10, keep=5, save=False)
            final_counts.append(len(run.kept))
            scores += [x.critique.score for x in run.kept if x.critique and x.critique.score]
            print(f"run {i}: raw pass {raw['pass_hard_checks']:.0%}, kept {len(run.kept)}/10")
            for x in run.kept:
                print(f"    {x.critique.score}  {x.hook}")

    print("\nRaw ideator output (before critic), mean over runs:")
    for key in raw_rates[0]:
        val = mean(r[key] for r in raw_rates)
        print(f"  {key:<20} {val:.0%}" if key != "max_copy_sim" else f"  {key:<20} {val:.2f}")
    print(f"After critic: {mean(final_counts):.1f} ideas kept per run, mean editor score "
          f"{mean(scores) if scores else 0:.2f}/5")
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--live", action="store_true")
    p.add_argument("--annotate", action="store_true")
    p.add_argument("--model", help="override the cheap model for --annotate")
    p.add_argument("--runs", type=int, default=2)
    a = p.parse_args()
    if a.annotate:
        sys.exit(annotate_eval(a.model))
    sys.exit(live(a.runs) if a.live else offline())
