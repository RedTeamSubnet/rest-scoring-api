"""Stage 1: ask the miner to solve and store its commit files."""

from __future__ import annotations

import logging

import requests

from ..config.containers import containers_config
from ..schema import ScoringLog
from .context import EvaluationContext

logger = logging.getLogger(__name__)


def collect_submission(ctx: EvaluationContext) -> None:
    """Ask the miner to solve, record the result, and store its commit files."""
    miner_output, error_message = _request_solution(ctx)
    _record_scoring_log(ctx, miner_output, error_message)
    _store_commit_files(ctx, miner_output)


def _request_solution(ctx: EvaluationContext) -> tuple[dict | None, str]:
    error_message = ""
    try:
        protocol, ssl_verify = ctx.check_protocol(is_challenger=False)
        response = requests.post(
            f"{protocol}://{ctx.miner_ip}:{containers_config.MINER_DOCKER_PORT}/solve",
            timeout=ctx.challenge_info.get("challenge_solve_timeout", 60),
            verify=ssl_verify,
            json={},
        )
        if not response.ok:
            error_message = f"HTTP {response.status_code}: {response.text}"
            logger.warning(error_message)
            return None, error_message
        return response.json(), error_message
    except requests.exceptions.Timeout:
        error_message = "Timeout occurred while trying to solve challenge."
        logger.error(error_message)
        return None, error_message
    except Exception as ex:
        error_message = f"Submit challenge to miner failed: {ex}"
        logger.error(error_message)
        return None, error_message


def _record_scoring_log(
    ctx: EvaluationContext, miner_output: dict | None, error_message: str
) -> None:
    commit = ctx.miner_commit
    if miner_output is None or error_message:
        logger.warning(
            f"[CONTROLLER] Miner {commit.miner_hotkey} failed to produce output: "
            f"{error_message}"
        )
        commit.scoring_logs.insert(
            0,
            ScoringLog(
                miner_output=None,
                error=(
                    f"[Not Accepted] {error_message}"
                    if error_message
                    else "[Not Accepted] No output from miner"
                ),
            ),
        )
        return
    commit.scoring_logs.insert(
        0, ScoringLog(miner_output=miner_output, error=error_message)
    )


def _store_commit_files(ctx: EvaluationContext, miner_output: dict | None) -> None:
    commit_files = (miner_output or {}).get("commit_files")
    if not isinstance(commit_files, list):
        raise ValueError("Miner output must contain a commit_files list")
    for index, commit_file in enumerate(commit_files):
        if not isinstance(commit_file, dict):
            raise ValueError(f"Commit file {index} must be an object")
        ctx.result_publisher.publish_file(ctx.commit_context, commit_file, index)


__all__ = ["collect_submission"]
