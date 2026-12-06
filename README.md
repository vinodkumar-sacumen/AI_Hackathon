# Code Review Agent

An AI code reviewer that reports only evidence-backed bugs, security flaws, unhandled
exceptions and logic errors. Retrieval (RAG) supplies context, an LLM proposes findings,
and a deterministic evidence gate plus an independent LLM validator reject anything the
code does not prove.

**Status: under construction.** The input, scanning, chunking, indexing, context and
model-client layers are built and tested. The review itself (detection, evidence gate,
validation, reports) is not built yet, so the tool produces candidates, not findings.

## Contents

- [How it works](#how-it-works)
- [Setup](#setup)
- [Usage](#usage)
- [Configuration](#configuration)
- [How the code is organised](#how-the-code-is-organised)
- [Limits and decisions](#limits-and-decisions)
- [Checks](#checks)
- [Build status](#build-status)

## How it works

The review is a pipeline. Each stage either passes a finding on or rejects it with a reason.

```
repo input ──► scan ──► chunk ──► index ──► context ──► detect ──► evidence gate ──► validate ──► report
 folder        skip      80-line    TF-IDF     imports,    LLM      quote must       independent   Markdown
 zip           rules     windows,   + symbol   callees,   (Stage 1) exist in file   LLM check     + JSON
 Git URL                 by         table      callers,                                            
                         function                similar                                             
```

Stages up to Stage 1 detection exist today. Retrieval never decides what is a bug: it only
supplies the code a reviewer would look at. A finding can only reach the report after
two independent checks pass it, one deterministic and one by a second model call.

## Setup

Runtime needs Python 3.9+ and the standard library only. The dev tools are for tests and linting:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install pytest ruff mypy
cp .env.example .env    # then add the key for the provider you use
```

`.env` is gitignored. Never commit it. Real environment variables override values in `.env`.

Git URLs need `git` installed. Everything else needs nothing beyond Python.

## Usage

```bash
python3 code_review_engine.py ./my-repo --provider anthropic --model <model-id>   # review
python3 code_review_engine.py ./my-repo --list          # files to review and what was skipped; no model calls
python3 code_review_engine.py ./repo.zip --list         # the same, for a zip archive
python3 code_review_engine.py https://host/org/repo.git --list   # shallow clone, then list
python3 code_review_engine.py ./repo --dry-run          # what each chunk would send, with token estimates
python3 code_review_engine.py ./repo --provider openai --model <model-id> --limit 2   # first 2 chunks only
```

- **A plain run reviews.** Each chunk gets one Stage 1 call. The output shows one line per
  chunk (`reviewed`, or `not reviewed` with the reason), then the totals: reviewed and not
  reviewed counts, candidates (split into evidence-backed and rejected), and calls, tokens,
  retries and cache hits. Evidence-backed candidates still await Stage 2 validation.
- **Evidence gate.** A candidate's `evidence_quote` must appear exactly on its claimed lines.
  Only CRLF line endings and trailing spaces are forgiven. Different spacing, indentation or
  wrong lines are rejected with a reason. The gate never adds a candidate.
- **`--show-rejected`** prints each rejected candidate with its reason. Review runs only.
- **`--provider`, `--model`, `--base-url`** override the environment for one run. The model
  is always named; there is no default.
- **`--limit N`** reviews only the first N chunks, a cost guard for a first run.
- **`--list`** prints each file it would review (language and size) and the skip counts by
  reason. It makes no model calls.
- **`--dry-run`** makes no model calls. For each chunk it prints the location, the symbol,
  the context that would be sent (with labels such as `defines helper()` or
  `calls helper()` on the exact call line), and an estimated token count. It ends with a
  total and the average per chunk.

**Exit codes:** `0` the run finished (chunks that were not reviewed are reported, not hidden),
`2` bad input (one line on stderr, nothing else).

### Git URLs

Accepted: `https://`, `ssh://`, `file://`, and scp-style `git@host:path`.
Refused with a one-line message: anything else, including Git's `ext::` and `fd::`
transports, and any argument starting with `-`. Credentials in a URL are replaced with
`***` in every message. Clones are shallow (latest commit of the default branch only),
run without password prompts, and time out after 300 seconds.

### Zip archives

Every member is checked before anything is written. Names that would land outside the
extraction folder (`../`, absolute paths) and symlinks make the whole archive fail, and
nothing is extracted. Extracted data is capped at 500 MB.

## Configuration

Settings come from the environment or `.env`. The model is never defaulted, so results
cannot drift silently when a provider changes its default.

| Variable | Meaning |
|---|---|
| `CRA_PROVIDER` | `anthropic`, `openai`, `openrouter` or `openai-compatible` |
| `CRA_MODEL` | the model id, e.g. the exact id your provider lists (required) |
| `CRA_BASE_URL` | server address; defaults per provider, required for `openai-compatible` |
| `ANTHROPIC_API_KEY` | key for `anthropic` |
| `OPENAI_API_KEY` | key for `openai` |
| `OPENROUTER_API_KEY` | key for `openrouter` |
| `CRA_API_KEY` | optional key for an `openai-compatible` server (many local servers need none) |
| `CRA_CACHE` | set to `0` to turn the reply cache off (on by default) |

Keys are read only from the environment, never from command-line flags, so they stay out of
shell history and the process list. A key never appears in an error message, a repr, or a report.

The review run reads these settings. Each one can also be given as a flag for a single run
(`--provider`, `--model`, `--base-url`); a flag beats the environment. Keys are never flags.

## How the code is organised

Everything is in one module, [code_review_engine.py](code_review_engine.py), as CLAUDE.md
requires. The sections, in order:

| Section | What it does |
|---|---|
| `load_dotenv` | reads `.env` without overriding real environment variables |
| `scan_repo` | walks the folder; skips vendored, minified, binary, oversized and symlinked files; counts every skip by reason |
| `safe_join` | refuses any path that resolves outside the repository |
| `extract_zip`, `resolve_source` | zip input with member checks; routes folder, zip and URL inputs |
| `validate_git_url`, `redact`, `clone_repo` | Git URL allowlist, credential redaction, shallow clone with limits |
| `chunk_text`, `chunk_by_pattern`, `chunk_file` | Python by AST; other languages by declaration patterns; 80-line windows overlapping by 10 lines |
| `tokenize`, `build_index`, `Index` | TF-IDF vectors, cosine similarity (`similar`), symbol table (`lookup`) |
| `build_links`, `build_context` | the code a chunk is sent with: imports, called definitions, callers, similar code, within 6,000 characters |
| `dry_run` | prints the plan and token estimates without calling a model |
| `ModelConfig`, `load_config` | provider settings from the environment, with clear errors for missing values |
| `complete` | sends one system prompt and one user prompt; Anthropic format and OpenAI format; returns the reply and token counts |

### Key constants

| Constant | Value | Why |
|---|---|---|
| `MAX_CHUNK_LINES` | 80 | keeps one call small |
| `OVERLAP_LINES` | 10 | a bug on a window edge still appears whole in one window |
| `DEFAULT_MAX_BYTES` | 200 KB | files larger than this are skipped, not chunked |
| `CONTEXT_BUDGET` | 6,000 characters | about 1,500 tokens of context per chunk |
| `MAX_CALLEES` / `MAX_CALLERS` / `SIMILAR_K` | 3 / 2 / 2 | limits per kind, so one busy chunk cannot fill the budget |
| `MAX_DEFINITIONS` | 3 | a name defined more often is too ambiguous to link |
| `SIMILAR_THRESHOLD` | 0.2 | weaker matches are noise; to be tuned against the answer key |
| `CLONE_TIMEOUT_S` | 300 s | a hung clone is abandoned |

## Limits and decisions

- **Chunk boundaries are heuristics** for every language except Python. A wrong boundary
  can split a function and cost recall. It cannot create a finding, because the evidence
  gate (not built yet) will reject any quote that is not in the file.
- **C/C++ functions written with the return type first** have no keyword and fall back to
  fixed windows. Long classes in brace languages are split into windows, not by method.
- **Similarity is TF-IDF, not a neural model.** It matches exact identifiers well and
  synonyms poorly (`fetch` does not match `load`). It keeps the runtime dependency-free
  and the code on your machine.
- **Token estimates are characters ÷ 4.** They are planning figures. The provider's real
  counts will calibrate them.
- **Git URL arguments appear in the process list** while `git` runs. Use SSH keys or a
  credential helper rather than a token in the URL.
- **Clones run your own Git filters** (for example Git LFS) during checkout. A cloned repo
  cannot add filters, but any filter already in your Git configuration will run.
- **Model replies must be bare JSON.** A reply wrapped in a Markdown code fence, or cut off
  by `max_tokens`, makes its chunk "not reviewed" with the reason. Nothing is guessed.
- **Only model replies are cached**, in `~/.cache/cra` (or `$XDG_CACHE_HOME/cra`), never inside
  a reviewed repo. Only temperature-0 replies are kept, and the key covers the provider, model,
  base URL, settings and both prompts, never the API key. The index is rebuilt on every run.

## Checks

```bash
pytest -q                               # 199 tests; no network, no API key (a local stub stands in for the model)
ruff check . && ruff format --check .
mypy code_review_engine.py
```

Tests cover: zip and symlink safety, the size caps, the Git allowlist and redaction, shallow
cloning (against local repositories), chunk boundaries for each language family, TF-IDF
ranking, the symbol table, context labels and budgets, the dry run, and the provider request
formats against a stub server.

## Build status

| Phase | Step | Status |
|---|---|---|
| 1 Foundation | project setup, `.env`, stub LLM | done |
| 1 Foundation | folder, zip, Git URL input, skip rules | done |
| 1 Foundation | chunking: Python and other languages | done |
| 2 Retrieval | embeddings and index, symbol table | done |
| 2 Retrieval | context: imports, callees, callers, similar code, dry run | done |
| 3 Review | model client: configuration and two request formats | done |
| 3 Review | retries with backoff, Retry-After, usage counting | done |
| 3 Review | response cache | done |
| 3 Review | Stage 1 rules file, prompts, strict JSON parsing, per-chunk status | done (7a) |
| 3 Review | Stage 1 command: `--provider`, `--model`, `--base-url`, `--limit`, review run | done (7b) |
| 3 Review | evidence gate: quote must match its claimed lines, `--show-rejected` | done (8) |
| 3 Review | Stage 2 validator: verdict parsing, status rules (downgrade only) | done (9a) |
| 3 Review | Stage 2 wiring into the review run, validated totals, `--show-rejected` | next (9b) |
| 3 Review | agent tools loop (read-only, 5-call cap) | planned |
| 4 Reports | de-duplication, Markdown and JSON reports, CI exit codes | planned |
| 4 Reports | prompt-injection defences, API-key leak checks | planned |
| 5 Evaluation | planted-bug repo, swiss-cheese, Trivy; precision and recall | planned |

