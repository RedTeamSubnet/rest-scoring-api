"""Stage 3: look for copied work.

Order: gate -> accepted commits -> baseline scripts. The same-score comparison
runs later, once the submission has a score.
"""

from __future__ import annotations

import logging
import traceback
from typing import Any

from ...schema import ComparisonLog
from ..context import EvaluationContext
from .baseline import compare_with_baseline
from .gate import HIGH_COMPARISON_SKIP_THRESHOLD, check_comparison_score
from .reference import compare_with_references
from .same_score import compare_same_score

logger = logging.getLogger(__name__)


def compare(ctx: EvaluationContext) -> None:
    """Gate on the global comparison check, then run reference + baseline."""
    commit = ctx.miner_commit
    max_score = check_comparison_score(ctx)
    if max_score >= HIGH_COMPARISON_SKIP_THRESHOLD:
        logger.info(
            f"[CONTROLLER] Miner {commit.miner_hotkey} has high comparison score "
            f"{max_score}, skipping reference comparison."
        )
        commit.comparison_logs = {
            "skipped": [
                ComparisonLog(
                    similarity_score=max_score,
                    reason="high similarity detected",
                )
            ]
        }
        return
    if not compare_with_references(ctx):
        compare_with_baseline(ctx)


def store_comparison_summary(ctx: EvaluationContext) -> None:
    logs_by_key = ctx.miner_commit.comparison_logs
    if not logs_by_key:
        return
    summary: dict[str, Any] = {
        key: [
            {
                "similarity_score": log.similarity_score,
                "reason": getattr(log, "reason", None),
            }
            for log in logs
            if log.similarity_score is not None
        ]
        for key, logs in logs_by_key.items()
    }
    try:
        ctx.result_publisher.update_result_meta(
            ctx.commit_context, {"comparisons": summary}
        )
    except Exception:
        logger.warning(
            f"[CONTROLLER] Failed to update commit_result with comparison data: "
            f"{traceback.format_exc()}"
        )


__all__ = ["compare", "compare_same_score", "store_comparison_summary"]
