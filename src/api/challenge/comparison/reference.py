"""Compare the submission with previously accepted commits."""

from __future__ import annotations

import logging
from typing import Any

from ...models import ReferenceCommit
from ...schema import ComparisonLog
from .. import internal_client
from ..context import EvaluationContext

logger = logging.getLogger(__name__)


def compare_with_references(ctx: EvaluationContext) -> bool:
    """Compare until one reference is too similar. Returns True when that happens."""
    for reference in ctx.limited_reference_commits():
        if _compare_with_reference(ctx, reference):
            return True
    return False


def _compare_with_reference(ctx: EvaluationContext, reference: ReferenceCommit) -> bool:
    """Returns True when similarity is high enough to stop further comparisons."""
    commit = ctx.miner_commit
    key = ctx.unique_commit_key(reference)
    logger.info(f"[CONTROLLER] Running comparison with reference commit {key}")
    commit.comparison_logs.setdefault(key, [])

    if (
        not reference.files
        or not commit.scoring_logs
        or commit.scoring_logs[0].miner_output is None
    ):
        logger.warning(
            f"[CONTROLLER] Skipping comparison with {reference.commit_id} "
            "because files or miner output are missing."
        )
        return False

    miner_output = commit.scoring_logs[0].miner_output.copy()
    reference_output = {"commit_files": reference.files}
    result = _request_comparison(
        ctx, miner_output, reference.files, commit.docker_hub_id
    )
    similarity = result.get("similarity_score", 1.0)
    reason = result.get("reason", "Unknown")
    _exclude_output_keys(ctx, miner_output, reference_output)
    ctx.result_publisher.publish_comparison(
        ctx.commit_context, reference.commit_id, result
    )

    if (
        commit.miner_hotkey == reference.miner_hotkey
        and similarity < ctx.max_self_comparison_score
    ):
        logger.warning(
            f"[CONTROLLER] Skipping self-comparison for {commit.miner_hotkey} "
            f"with {reference.miner_hotkey} due to low similarity score {similarity}"
        )
        commit.comparison_logs.pop(key, None)
        return False

    commit.comparison_logs[key].append(
        ComparisonLog(
            miner_input=None,
            miner_output=miner_output,
            reference_output=reference_output,
            reference_hotkey=reference.miner_hotkey,
            reference_similarity_score=reference.penalty,
            similarity_score=similarity,
            reason=reason,
        )
    )

    min_acceptable = ctx.challenge_info["comparison_config"].get(
        "min_acceptable_score", 0.6
    )
    if similarity > min_acceptable:
        logger.warning(
            "[CONTROLLER] Stopping comparison: similarity threshold reached, "
            f"similarity score {similarity}"
        )
        return True

    if key in commit.comparison_logs and not commit.comparison_logs[key]:
        logger.info(f"[CONTROLLER] Removing empty comparison logs for {key}.")
        del commit.comparison_logs[key]
    return False


def _request_comparison(
    ctx: EvaluationContext,
    miner_output: dict,
    reference_files: list[dict],
    user_id: str | None,
) -> dict:
    """POST one pairwise comparison to the internal /compare endpoint."""
    payload = {
        "challenge_type": ctx.challenge_info.get("challenge_type", None),
        "challenge_name": ctx.challenge_info.get("name", None),
        "miner_script": miner_output.get("commit_files"),
        "reference_script": reference_files,
        "identifier": ctx.challenge_info.get("script_path_identifier", None),
        "user_id": user_id,
    }
    try:
        response = internal_client.post(
            "/compare", payload, timeout=ctx.compare_timeout()
        )
        if response.status_code == 404:
            logger.warning("No accepted submission to compare against.")
            data: Any = {
                "similarity_score": 0.0,
                "reason": "No accepted submission to compare against.",
            }
        else:
            data = response.json().get("data", {})
        if not isinstance(data, dict):
            raise ValueError("Comparison response data must be an object")
        return data
    except Exception as exc:
        logger.error(f"Error in comparison request: {exc}")
        return {
            "target": "Error while comparing outputs",
            "similarity_score": 0.0,
            "reason": f"Error: {exc}",
        }


def _exclude_output_keys(
    ctx: EvaluationContext, miner_output: dict, reference_output: dict
) -> None:
    """Remove large challenge-specific fields from stored comparison outputs."""
    default_keys = ["commit_files", "scoring_results"]
    if ctx.challenge_info.get("challenge_type") == "ada":
        default_keys.append("telemetry")
    for key in ctx.challenge_info.get("excluded_output_keys", default_keys):
        miner_output[key] = None
        reference_output[key] = None


__all__ = ["compare_with_references"]
