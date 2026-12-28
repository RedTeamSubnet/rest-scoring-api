"""Compare a scored submission with commits that got a similar score."""

from __future__ import annotations

import logging

from ...models import ReferenceCommit
from ...schema import ComparisonLog, ScoringLog
from .. import internal_client
from ..context import EvaluationContext

logger = logging.getLogger(__name__)


def compare_same_score(ctx: EvaluationContext) -> None:
    """Check the miner's score against reference commits with a similar score."""
    commit = ctx.miner_commit
    if not commit.scoring_logs:
        logger.warning(
            f"[CONTROLLER] No scoring logs for {commit.miner_hotkey}; "
            "skipping same score comparison."
        )
        return
    scoring_log = commit.scoring_logs[0]
    score = scoring_log.score
    if score is None or score <= ctx.challenge_min_acceptable_score:
        return

    in_range = [
        ref for ref in ctx.reference_comparison_commits if abs(ref.score - score) <= 0.1
    ]
    if not in_range:
        logger.info(
            f"[CONTROLLER] No reference commits in score range for "
            f"{commit.miner_hotkey}; skipping same score comparison."
        )
        return

    for ref in in_range[:3]:
        _compare_same_score_pair(ctx, ref, scoring_log)


def _compare_same_score_pair(
    ctx: EvaluationContext, ref: ReferenceCommit, scoring_log: ScoringLog
) -> None:
    commit = ctx.miner_commit
    result = _request_same_score(ctx, scoring_log.miner_output, ref)
    similarity = result.get("similarity_score") if isinstance(result, dict) else None
    if similarity is None or similarity < ctx.comparison_min_acceptable_score:
        return

    if (
        commit.miner_hotkey == ref.miner_hotkey
        and similarity < ctx.max_self_comparison_score
    ):
        logger.info(
            f"[CONTROLLER] Skipping same-score self-comparison for {commit.miner_hotkey}: "
            f"similarity {similarity} below {ctx.max_self_comparison_score}."
        )
        return

    key = ctx.unique_commit_key(ref)
    commit.comparison_logs[key] = [
        ComparisonLog(
            similarity_score=similarity,
            reason=result.get("reason", "similarity score above threshold"),
        )
    ]
    ctx.result_publisher.publish_comparison(ctx.commit_context, ref.commit_id, result)


def _request_same_score(
    ctx: EvaluationContext, miner_output: dict, ref: ReferenceCommit
) -> dict:
    """POST to /compare/same-score. Returns the response data dict."""
    payload = {
        "challenge_type": ctx.challenge_info.get("challenge_type", None),
        "challenge_name": ctx.challenge_info.get("name", None),
        "miner_script": miner_output.get("commit_files"),
        "reference_script": ref.files,
        "miner_metadata": {
            "score": miner_output.get("score", 0),
            "telemetry": miner_output.get("telemetry", {}),
        },
        "reference_metadata": {"score": ref.score, "telemetry": {}},
        "user_id": ctx.miner_commit.docker_hub_id,
    }
    try:
        response = internal_client.post(
            "/compare/same-score", payload, timeout=ctx.compare_timeout()
        )
        if response.status_code == 404:
            logger.warning("No accepted submission to compare against.")
            return {
                "similarity_score": 0.0,
                "reason": "No accepted submission to compare against.",
            }
        return response.json().get("data", {})
    except Exception as exc:
        logger.error(f"Error in same-score comparison request: {exc}")
        return {
            "target": "Error while comparing outputs",
            "similarity_score": 0.0,
            "reason": f"Error: {exc}",
        }


__all__ = ["compare_same_score"]
