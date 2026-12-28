"""Stage 5: turn scores and similarities into the final decision."""

from __future__ import annotations

import math

from .context import EvaluationContext

# Similarity from which the score starts to be reduced.
_SIMILARITY_PENALTY_START = 0.4


def finalize(ctx: EvaluationContext) -> None:
    """Turn scoring and comparison logs into accepted / penalty / score."""
    commit = ctx.miner_commit
    if not commit.scoring_logs:
        raise ValueError("Scoring produced no scoring logs")

    raw_score = float(commit.get_higest_scoring_score())
    penalty = (
        float(commit.get_higest_comparison_score()) if commit.comparison_logs else None
    )
    commit.penalty = penalty
    commit.accepted = raw_score >= ctx.challenge_min_acceptable_score and (
        penalty is None or 0 <= penalty <= ctx.comparison_min_acceptable_score
    )
    commit.score = adjust_score_by_similarity(raw_score, penalty)


def adjust_score_by_similarity(raw_score: float, similarity: float | None) -> float:
    """Reduce a score only when comparison provides evidence of copying."""
    if similarity is None or similarity < _SIMILARITY_PENALTY_START:
        return raw_score
    return raw_score * (1 - _scaling_from_similarity(similarity))


def _scaling_from_similarity(similarity: float) -> float:
    max_similarity = 0.4
    break_point = 0.6
    max_input = 1.0

    if similarity <= break_point:
        progress = (similarity - max_similarity) / (break_point - max_similarity)
        normalized_break = (break_point - max_similarity) / (max_input - max_similarity)
        value_break = _ease_circle_in_out_shifted(normalized_break)
        return progress * value_break

    progress = (similarity - max_similarity) / (max_input - max_similarity)
    return _ease_circle_in_out_shifted(progress)


def _ease_circle_in_out_shifted(value: float) -> float:
    value = value**1.5
    if value < 0.5:
        return 0.5 * (1 - math.sqrt(1 - (2 * value) ** 2))
    return 0.5 * (math.sqrt(1 - (2 * value - 2) ** 2) + 1)


__all__ = ["adjust_score_by_similarity", "finalize"]
