# Brand Engineer

Researches what's happening in tech and AI every day, writes X posts with your take on it in your voice, and lets you talk drafts through before posting. It also studies what strong technical creators post, to learn which hook patterns perform, and turns your own notes into original posts.

It's a fixed pipeline of small stages, not an agent system. Each stage saves its output to `data/brand.db`, so when a post comes out generic you can see which stage caused it.

```
RESEARCH                       WEEKLY RUN                        LEARNING
1 collect   -> posts           4 ideate   -> 10 candidates       9 metrics -> pattern report
2 annotate  -> labels (LLM)    5 critique -> best 5
3 strategy  -> report (Python) 6 review   -> you pick
                               7 write    -> 2 variants (LLM)
                               8 publish  -> you post, record URL
```

## Setup

Python 3.10+.

```bash
python -m venv .venv
```

Windows: `.venv\Scripts\activate` · macOS/Linux: `source .venv/bin/activate`

```bash
pip install -e ".[dev]"
```

```bash
brand init
```

`brand init` creates `data/profile.yaml`, `data/notes/` and `.env` (it never overwrites an existing file). Your existing `.env` keeps working: `LLM_MODEL`, `LLM_BASE_URL` and `LLM_API_KEY` are used for every stage unless you set per-role overrides (`LLM_CHEAP_*`, `LLM_STRONG_*`, see `.env.example`).

```bash
brand doctor
```

If you'd rather not install the package, use `python -m brand.cli.main` wherever this README says `brand`.

## First run

```bash
brand research import data/imports/sample_demo.jsonl
```

```bash
brand research annotate
```

```bash
brand research strategy
```

```bash
brand ideas generate
```

`sample_demo.jsonl` contains synthetic posts by fictional `demo_*` accounts, so you can try the pipeline end to end. Your older file imports as-is, because the importer accepts `content`/`text`, `author`/`creator`, `date`/`published_at` and so on:

```bash
brand research import data/creator_research/sample.jsonl
```

## Weekly routine (about 20 minutes)

1. **Write notes** in `data/notes/` (any `.md` or `.txt` file, e.g. `2026-11-26.md`): what you built, measured, debugged or got wrong, with real numbers. This is the most important input. Ideas that don't cite a note are rejected by the critic.
2. **Add research** as you read X. Each post takes about 30 seconds:
   ```bash
   brand research add https://x.com/someone/status/123 --likes 1200 --reposts 140 --replies 40
   ```
   Then `brand research annotate` (only new posts are sent to the LLM) and `brand research strategy`.
3. **Generate and review:**
   ```bash
   brand ideas generate
   ```
   ```bash
   brand ideas review
   ```
   When you reject an idea, give a reason. Recent reasons are fed back into the next generation.
4. **Write:**
   ```bash
   brand content generate i_2026w48_01
   ```
5. **Post on X, then record it:**
   ```bash
   brand publish record d_2026w48_01_1 --variant 1 --url https://x.com/you/status/456
   ```
   If you edited the text, add `--text-file final.txt`.
6. **Monthly:** export the CSV from X Analytics, then:
   ```bash
   brand metrics import account_analytics_content.csv
   ```
   ```bash
   brand metrics report
   ```

## Daily automation

Every day `brand daily` researches what's happening in tech/AI and writes drafts for you to post:

1. **topics**: pulls the day's stories from Hacker News (last 36 hours, 40+ points), Hugging Face daily papers, and any RSS/Atom feeds under `feeds:` in `profile.yaml`. Free, no API keys.
2. **rank**: keeps only tech/AI stories (built-in keywords plus your `topics:` in `profile.yaml`), ranked by relevance to you, popularity within its source, and freshness. At most 2 from any one source.
3. **drafts**: for the best 3 (`--drafts N`), writes your take on the story, 2 variants each, in your voice, using the hook patterns from your research. It never invents numbers or claims you tried something unless a note says so. Off-topic stories are skipped. It stops writing new drafts once 9 are waiting unposted (`--max-unposted`).
4. Also: imports `data/inbox/*.jsonl`, syncs X if `X_BEARER_TOKEN` is set, annotates new posts, rebuilds the strategy report, and generates ideas from your notes when there's a new note.
5. **digest**: `data/digest/latest.md` with today's drafts first, each with an "open in X" link, then ideas, then what ran.

One failing step (for example Ollama not running) is recorded in the digest and the rest still run. Logs go to `data/logs/`.

Your part each day, about 10 minutes:

```bash
brand digest
```

```bash
brand chat d_2026w50_01_1
```

`brand chat` is a conversation about one draft: ask what the story is about, push back on the angle, say "shorter", "more opinionated", "make it a thread". `/save` keeps the new version as another variant, `/post` opens X, `/quit` leaves.

```bash
brand post d_2026w50_01_1 --variant 1
```

`brand post` opens x.com with the text already in the compose box (free, no API). For a thread it prints the remaining posts to reply with. Paste the post URL afterwards and it's recorded for metrics.

On demand: `brand topics fetch`, `brand topics list`, then `brand draft t_012` for any story you want to write about.

Schedule it on Windows (daily at 08:40; pass `-Time "07:15"` to change):

```bash
powershell -ExecutionPolicy Bypass -File scripts\schedule_daily.ps1
```

```bash
Start-ScheduledTask -TaskName BrandEngineerDaily
```

The second command runs it once now as a test. Read the result with `brand digest`. Remove the schedule with `scripts\schedule_daily.ps1 -Remove`.

Drafts use the strong model, three calls a day minimum. On a laptop without a GPU use `LLM_STRONG_MODEL=qwen2.5:3b` (or a hosted model); an 8B model on CPU can take minutes per call.

## How the key parts work

- **Sources can't be made up.** The LLM only returns post ids (`p_013`). Creator, URL and topic come from the database. Ids that don't exist, or that weren't shown to the model, are dropped.
- **Fixed labels.** `brand/analyze/taxonomy.py` lists every hook type, structure and so on. The annotator must pick from those lists (enforced through a JSON schema). If you change a list, bump `TAXONOMY_VERSION`; posts are then re-annotated.
- **"What works" is relative.** Each post is scored as engagement divided by that creator's median engagement, so a big account's average post doesn't beat a small account's best one. Only patterns that reach the top third are passed to idea generation. Without engagement numbers, the report falls back to ranking by frequency and says so.
- **The critic is a loop with a limit.** Python hard checks (banned phrases, hook ≤ 120 chars, title case, copy overlap with source posts, at least one source and note) run first. Then an LLM rubric. A failing idea gets one rewrite with the reasons, and is dropped if it still fails.
- **Slow or stuck local models.** Every request has an output cap (`LLM_MAX_TOKENS`, default 2048) and a timeout (`LLM_TIMEOUT`, default 600s). If the model hits the cap without finishing, the request is retried in a looser JSON mode. A timeout stops the run with a clear message. `brand doctor --structured` times one real annotation call. For Ollama, set `OLLAMA_CONTEXT_LENGTH=8192` and restart it, so long prompts aren't silently cut off.
- **Model roles.** `cheap` (annotation, rubric) and `strong` (ideas, writing). Both default to `LLM_MODEL`. If ideas read flat, try a stronger model for `LLM_STRONG_MODEL` only.

## Real X data

`brand research sync` pulls recent posts for the `creators:` list in `profile.yaml` from the X API (pay-per-use). Set `X_BEARER_TOKEN` in `.env`. It asks for confirmation with a cost estimate, and after the first sync only fetches posts newer than the last one stored. Check current prices at https://docs.x.com/x-api/getting-started/pricing.

## Evals

```bash
python evals/run_evals.py
```

Offline. Checks that the hard checks classify `evals/cases.jsonl` correctly.

```bash
python evals/run_evals.py --live --runs 3
```

Uses your LLM. Prints pass rates for the raw ideator output and for the result after the critic. Run it before and after a prompt change in `brand/generate/prompts/` and compare.

## Tests

```bash
pytest
```

The tests use a fake LLM, so they run offline in about a second.

## Layout

```
brand/
  config.py          .env (loaded by absolute path), model roles
  db.py              SQLite: posts, annotations, ideas, drafts, published, metrics
  models.py          Pydantic shapes passed between stages
  llm.py             OpenAI-compatible client: JSON schema -> json_object fallback, validation, retry
  collect/           manual.py (JSONL, single posts) · x_api.py (pay-per-use)
  analyze/           taxonomy.py · annotate.py · strategy.py
  generate/          context.py (profile, notes) · ideate.py · critique.py · write.py · checks.py
    prompts/         annotate.md ideate.md revise.md critique.md write.md
  track/metrics.py   X Analytics CSV import and report
  cli/main.py        the `brand` command
data/                brand.db (git-ignored), profile.yaml, notes/, imports/
evals/  tests/  templates/
```

The older `app/` package (if present) is independent of `brand/`. Nothing in `brand/` imports it, so you can delete it once you've moved over.
