"""Fast similarity pre-check that can skip the slower comparisons."""

from __future__ import annotations

import logging

from .. import internal_client
from ..context import EvaluationContext

logger = logging.getLogger(__name__)

# At or above this similarity the detailed comparisons are skipped.
HIGH_COMPARISON_SKIP_THRESHOLD = 0.6


def check_comparison_score(ctx: EvaluationContext) -> float:
    """Fast pre-check against every reference commit. Returns the max similarity."""
    commit = ctx.miner_commit
    max_score = 0.0
    comparisons: list[tuple[str, dict]] = []
    try:
        miner_files = commit.scoring_logs[0].miner_output.get("commit_files")
        for reference in ctx.limited_reference_commits():
            if reference.miner_uid == commit.miner_uid:
                continue
            response = internal_client.post(
                "/compare/all",
                {
                    "challenge_type": ctx.challenge_info.get("challenge_type", None),
                    "miner_script": miner_files,
                    "reference_script": reference.files,
                    "user_id": commit.docker_hub_id,
                },
                timeout=100,
            )
            response.raise_for_status()
            similarity = response.json().get("data", {}).get("similarity_score", 0.0)
            if similarity:
                max_score = max(max_score, similarity)
            comparisons.append(
                (
                    reference.commit_id,
                    {"similarity_score": similarity, "reason": "Initial comparison"},
                )
            )
        logger.info(
            f"Max comparison score for miner {commit.miner_hotkey}: {max_score}"
        )
    except Exception as exc:
        logger.error(f"[CONTROLLER] Error while checking comparison score: {exc}")

    for target_commit_id, result in comparisons:
        ctx.result_publisher.publish_comparison(
            ctx.commit_context, target_commit_id, result
        )
    return max_score


__all__ = ["HIGH_COMPARISON_SKIP_THRESHOLD", "check_comparison_score"]
