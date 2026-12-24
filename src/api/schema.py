"""Per-commit scoring and comparison records.

Field layout matches the former redteam_core models so the stored shape
does not change.
"""

import hashlib
import json
from typing import Any, Optional

from pydantic import BaseModel


def _input_hash(miner_input: Optional[dict]) -> Optional[str]:
    if not miner_input:
        return None
    return hashlib.sha256(json.dumps(miner_input).encode("utf-8")).hexdigest()


class ScoringLog(BaseModel):
    score: Optional[float] = None
    miner_input: Optional[dict] = None
    miner_output: Optional[dict] = None
    validation_output: Optional[dict] = None
    error: Optional[str] = None
    baseline_score: Optional[float] = None
    input_hash: Optional[str] = None

    def model_post_init(self, __context: Any) -> None:
        self.input_hash = _input_hash(self.miner_input)


class ComparisonLog(BaseModel):
    similarity_score: Optional[float] = None
    miner_input: Optional[dict] = None
    miner_output: Optional[dict] = None
    reference_output: Optional[dict] = None
    error: Optional[str] = None
    input_hash: Optional[str] = None
    reason: Optional[str] = None

    reference_hotkey: Optional[str] = None
    reference_similarity_score: Optional[float] = None

    def model_post_init(self, __context: Any) -> None:
        self.input_hash = _input_hash(self.miner_input)


__all__ = ["ScoringLog", "ComparisonLog"]
