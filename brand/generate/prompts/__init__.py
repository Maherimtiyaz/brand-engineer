"""Prompt templates live as .md files next to this module so they can be
edited and diffed like code. Placeholders use $name (string.Template)."""
from __future__ import annotations

from pathlib import Path
from string import Template

_DIR = Path(__file__).resolve().parent


def load(name: str) -> tuple[str, str]:
    """Return (system, user_template) from `<name>.md`.

    The file is split on a line containing only `=== USER ===`.
    """
    raw = (_DIR / f"{name}.md").read_text(encoding="utf-8")
    system, _, user = raw.partition("\n=== USER ===\n")
    return system.strip(), user.strip()


def render(template: str, **values) -> str:
    return Template(template).substitute(**{k: str(v) for k, v in values.items()})
