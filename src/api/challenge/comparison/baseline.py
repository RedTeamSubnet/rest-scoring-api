"""Compare the submission with our own baseline scripts.

The scripts live in internal services. rest-core needs a target commit for every
comparison, so results are stored against a dummy commit per challenge.
"""

from __future__ import annotations


from ...logger import logger
from ...schema import ComparisonLog
from .. import internal_client
from ..context import EvaluationContext


def compare_with_baseline(ctx: EvaluationContext) -> None:
    commit = ctx.miner_commit
    try:
        miner_output = commit.scoring_logs[0].miner_output.copy()
        if not miner_output:
            raise ValueError("Miner output is None or empty.")
        identifier = ctx.challenge_info.get("script_path_identifier", None)
        payload = {
            "challenge_type": ctx.challenge_info.get("challenge_type", None),
            "miner_script": miner_output.get(identifier, None),
            "identifier": identifier,
            "user_id": commit.docker_hub_id,
        }
        response = internal_client.post(
            "/compare/baseline-scripts",
            payload,
            timeout=ctx.compare_timeout(default=240),
        )
        data = response.json().get("data", {})
        if not data:
            logger.warning(f"No baseline comparison data for {commit.miner_hotkey}.")
            return
        _store_baseline_results(ctx, data, miner_output)
    except Exception as exc:
        logger.error(f"Error in baseline comparison request: {exc}")


def _store_baseline_results(
    ctx: EvaluationContext, data: list, miner_output: dict
) -> None:
    results: list[dict] = []
    max_similarity = 0.0
    for outputs in data:
        target = outputs.get("target", "script_1")
        similarity = outputs.get("similarity_score", 1.0)
        if isinstance(similarity, int):
            similarity = float(similarity)
        elif not isinstance(similarity, float):
            similarity = 1.0
        ctx.miner_commit.comparison_logs.setdefault(f"baseline_{target}", []).append(
            ComparisonLog(
                miner_output=miner_output,
                similarity_score=similarity,
                reason=outputs.get("reason", "Unknown"),
            )
        )
        results.append(outputs)
        max_similarity = max(max_similarity, similarity)

    if results:
        # Look this up last: if it fails, the similarities above still count.
        baseline_commit_id = ctx.result_publisher.get_or_create_baseline_commit(
            ctx.commit_context.challenge_id, ctx.baseline_neuron_id
        )
        ctx.result_publisher.publish_comparison(
            ctx.commit_context,
            baseline_commit_id,
            {
                "similarity_score": max_similarity,
                "reason": "baseline comparison",
                "baseline_results": results,
            },
        )


__all__ = ["compare_with_baseline"]
