"""Loads the author's own material: profile.yaml and notes/.

Notes are the raw substance of original posts: things you built, debugged,
measured or were surprised by. Each note file gets an id (its filename) that
ideas cite in `from_notes`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import yaml


@dataclass
class Profile:
    name: str = ""
    role: str = ""
    expertise: list[str] = field(default_factory=list)
    audience: str = ""
    pillars: list[str] = field(default_factory=list)
    voice: str = ""
    avoid: list[str] = field(default_factory=list)
    voice_samples: list[str] = field(default_factory=list)
    creators: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)  # keywords for daily research
    feeds: list[str] = field(default_factory=list)  # extra RSS/Atom feeds for daily research

    def as_prompt(self) -> str:
        lines = []
        if self.role:
            lines.append(f"Role: {self.role}")
        if self.expertise:
            lines.append("Expertise: " + ", ".join(self.expertise))
        if self.audience:
            lines.append(f"Audience: {self.audience}")
        if self.pillars:
            lines.append("Content pillars: " + ", ".join(self.pillars))
        if self.voice:
            lines.append(f"Voice: {self.voice}")
        if self.avoid:
            lines.append("Never: " + "; ".join(self.avoid))
        return "\n".join(lines) or "(no profile set)"


def load_profile(path: Path) -> Profile:
    if not path.exists():
        return Profile()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    known = {k: v for k, v in data.items() if k in Profile.__dataclass_fields__}
    for key in ("expertise", "pillars", "avoid", "voice_samples", "creators", "topics", "feeds"):
        if key in known and known[key] is None:
            known[key] = []
    return Profile(**known)


@dataclass
class Note:
    id: str
    text: str


def load_notes(notes_dir: Path, days: int = 30, max_chars: int = 6000) -> list[Note]:
    """Recent notes (by modified time), newest first, capped in total size.

    Files whose name starts with '_' or 'README' are ignored, so you can keep
    instructions or templates in the folder.
    """
    if not notes_dir.exists():
        return []
    cutoff = datetime.now() - timedelta(days=days)
    files = [
        f for f in notes_dir.iterdir()
        if f.is_file() and f.suffix.lower() in {".md", ".txt"}
        and not f.name.startswith("_") and not f.name.upper().startswith("README")
        and datetime.fromtimestamp(f.stat().st_mtime) >= cutoff
    ]
    files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    notes, total = [], 0
    for f in files:
        text = f.read_text(encoding="utf-8").strip()
        if not text:
            continue
        if total + len(text) > max_chars:
            text = text[: max(0, max_chars - total)]
            if not text:
                break
        notes.append(Note(id=f.name, text=text))
        total += len(text)
    return notes
