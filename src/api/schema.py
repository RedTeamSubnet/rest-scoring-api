"""Per-commit scoring and comparison records.

Field layout matches the former redteam_core models so the stored shape
does not change.
"""

import hashlib
import json
from typing import Any

from pydantic import BaseModel


def _input_hash(miner_input: dict | None) -> str | None:
    if not miner_input:
        return None
    return hashlib.sha256(json.dumps(miner_input).encode("utf-8")).hexdigest()


class ScoringLog(BaseModel):
    score: float | None = None
    miner_input: dict | None = None
    miner_output: dict | None = None
    validation_output: dict | None = None
    error: str | None = None
    baseline_score: float | None = None
    input_hash: str | None = None

    def model_post_init(self, __context: Any) -> None:
        self.input_hash = _input_hash(self.miner_input)


class ComparisonLog(BaseModel):
    similarity_score: float | None = None
    miner_input: dict | None = None
    miner_output: dict | None = None
    reference_output: dict | None = None
    error: str | None = None
    input_hash: str | None = None
    reason: str | None = None

    reference_hotkey: str | None = None
    reference_similarity_score: float | None = None

    def model_post_init(self, __context: Any) -> None:
        self.input_hash = _input_hash(self.miner_input)


__all__ = ["ScoringLog", "ComparisonLog"]
