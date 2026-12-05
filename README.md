# Code Review Agent

An AI code reviewer that reports only evidence-backed bugs, security flaws, unhandled
exceptions and logic errors. Retrieval (RAG) supplies context, an LLM proposes findings,
and a deterministic evidence gate plus an independent LLM validator reject anything the
code does not prove.

Status: under construction, built step by step. Not usable for reviews yet.

## Setup

Runtime needs Python 3.9+ and the standard library only. The dev tools are for tests and linting:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install pytest ruff mypy
cp .env.example .env    # then add the key for the provider you use
```

## Usage

```bash
python3 code_review_engine.py ./my-repo      # a folder
python3 code_review_engine.py ./repo.zip     # a zip archive
python3 code_review_engine.py ./repo --dry-run   # what each chunk would send, with token estimates
```

Without `--dry-run` this lists the files that would be reviewed and what was skipped, and why.
`--dry-run` makes no model calls: for each chunk it shows the context that would be sent
(imports, called functions, callers, similar code) and an estimated token count.
Exit codes: `0` success, `2` bad input (one-line message on stderr). The review itself comes in later steps.

## Checks

```bash
pytest -q                               # uses a local stub LLM: no network, no API key
ruff check . && ruff format --check .
mypy code_review_engine.py
```
