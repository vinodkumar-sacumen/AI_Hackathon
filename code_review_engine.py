"""AI code review agent: LLM + RAG + two-stage validation.

Standard library only. See CLAUDE.md for rules and README.md for usage.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def load_dotenv(path: str | Path = ".env") -> list[str]:
    """Load KEY=VALUE lines from a .env file into os.environ.

    Variables already set in the environment win. A missing file is not an
    error. Values are never echoed: the return value lists only the names set.
    """
    env_path = Path(path)
    if not env_path.is_file():
        return []
    loaded: list[str] = []
    for lineno, raw in enumerate(env_path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or not key.isidentifier():
            # Report the line number only: the line may hold a secret.
            raise ValueError(f"{env_path}:{lineno}: expected KEY=VALUE")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. The review pipeline is added in later steps."""
    load_dotenv()
    return 0


if __name__ == "__main__":
    sys.exit(main())
