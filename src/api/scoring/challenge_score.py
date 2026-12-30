"""Stage 4: score the submission in the challenge container."""

from __future__ import annotations

import requests

from ..config.containers import containers_config
from ..logger import logger
from .context import EvaluationContext


def score(ctx: EvaluationContext) -> None:
    """Score the miner on new inputs, unless the similarity gate already rejects it."""
    commit = ctx.miner_commit
    scoring_log = commit.scoring_logs[0]
    miner_output = scoring_log.miner_output
    highest_similarity = commit.get_higest_comparison_score()
    if (
        highest_similarity >= ctx.comparison_min_acceptable_score
        or highest_similarity == 0.0
    ):
        if highest_similarity == 0.0:
            message = (
                "Skipped scoring: comparison check failed or returned no similarity."
            )
        else:
            message = "Skipped scoring due to high comparison score."
        logger.warning(
            f"{message} miner={commit.miner_hotkey} similarity={highest_similarity}"
        )
        scoring_log.score = 0.0
        scoring_log.error = (
            f"{scoring_log.error} | {message}" if scoring_log.error else message
        )
    else:
        scoring_log.score = (
            _score_challenge(ctx, miner_output) if miner_output is not None else 0.0
        )

    # Results and telemetry are still collected when scoring was skipped,
    # matching the original flow.
    if miner_output is not None:
        _collect_challenge_extras(ctx, miner_output)


def _score_challenge(ctx: EvaluationContext, miner_output: dict) -> float:
    """POST the miner output to the challenge's /score endpoint."""
    protocol, ssl_verify = ctx.check_protocol(is_challenger=True)
    try:
        # No timeout: scoring time depends on the challenge.
        response = requests.post(  # nosec B113
            f"{protocol}://localhost:{containers_config.CHALLENGE_DOCKER_PORT}/score",
            verify=ssl_verify,
            json=miner_output,
            headers=ctx.challenge_info.get("scoring_headers", {}),
        )
        score = response.json()
    except Exception as exc:
        logger.error(f"Score challenge failed: {exc}")
        score = 0.0
    if isinstance(score, int):
        return float(score)
    if not isinstance(score, float):
        return 0.0
    return score


def _collect_challenge_extras(ctx: EvaluationContext, miner_output: dict) -> None:
    """Fetch the challenge's results (stored) and telemetry (attached to output)."""
    miner_output["scoring_results"] = _challenge_data(
        ctx,
        ctx.challenge_info.get("results_path", "/results"),
        headers=_results_headers(),
    )
    ctx.result_publisher.publish_output(
        ctx.commit_context, miner_output["scoring_results"]
    )

    telemetry_path = ctx.challenge_info.get("telemetry_path", "/telemetry")
    if telemetry_path:
        miner_output["telemetry"] = _challenge_data(ctx, telemetry_path)


def _challenge_data(
    ctx: EvaluationContext, path: str, headers: dict | None = None
) -> dict:
    protocol, ssl_verify = ctx.check_protocol(is_challenger=True)
    url = f"{protocol}://localhost:{containers_config.CHALLENGE_DOCKER_PORT}/{path.lstrip('/')}"
    try:
        response = requests.get(
            url, timeout=5, verify=ssl_verify, headers=headers or {}
        )
        response.raise_for_status()
        return response.json() if response.content else {}
    except Exception as exc:
        logger.error(f"Unable to fetch {path}: {exc}")
        return {}


def _results_headers() -> dict:
    api_key = containers_config.CHALLENGE_API_KEY
    return {"X-API-Key": api_key} if api_key else {}


__all__ = ["score"]
