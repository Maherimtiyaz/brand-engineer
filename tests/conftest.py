from __future__ import annotations

from pathlib import Path
from typing import Callable

import pytest

from brand.collect.base import store
from brand.collect.manual import JsonlCollector
from brand.db import Database

BACKEND = Path(__file__).resolve().parents[1]
SAMPLE = BACKEND / "data" / "imports" / "sample_demo.jsonl"


class FakeLLM:
    """Stands in for LLMClient. `handlers` maps a model class to a function
    (system, user) -> instance. Every call is recorded for assertions."""

    model_name = "fake-model"

    def __init__(self, handlers: dict[type, Callable]):
        self.handlers = handlers
        self.calls: list[tuple[str, str, type]] = []

    def complete_json(self, system, user, model_cls, temperature=None, max_tokens=None):
        self.calls.append((system, user, model_cls))
        return self.handlers[model_cls](system, user)

    def count(self, model_cls) -> int:
        return sum(1 for _, _, m in self.calls if m is model_cls)


@pytest.fixture
def db(tmp_path) -> Database:
    d = Database(tmp_path / "brand.db")
    yield d
    d.close()


@pytest.fixture
def loaded_db(db) -> Database:
    store(db, JsonlCollector(SAMPLE).fetch())
    return db
