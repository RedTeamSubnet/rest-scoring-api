"""Stage 2: check that the submission follows the challenge rules."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..logger import logger
from ..schema import ComparisonLog
from . import internal_client
from .context import EvaluationContext


@dataclass(frozen=True)
class ValidationOutput:
    """Validation payload plus independently persisted named checks."""

    data: dict
    checks: dict[str, dict] = field(default_factory=dict)

    @property
    def is_valid(self) -> bool:
        return bool(self.data.get("is_valid", False))


def validate(ctx: EvaluationContext) -> ValidationOutput:
    commit = ctx.miner_commit
    miner_output = commit.scoring_logs[0].miner_output or {}
    script_identifier = ctx.challenge_info.get("script_path_identifier")
    miner_script = miner_output.get(script_identifier)
    if not miner_script:
        logger.warning(f"Miner {commit.miner_hotkey} has no valid script output.")
        return ValidationOutput({"is_valid": False, "reason": "Missing script output"})

    try:
        challenge_type = ctx.challenge_info.get("challenge_type", "default")
        response = internal_client.post(
            f"/check/challenge/{challenge_type}/",
            {"miner_script": miner_script, "user_id": commit.docker_hub_id},
            timeout=ctx.challenge_info.get("challenge_compare_timeout", 240),
        )
        data = response.json().get("data", {})
        if not isinstance(data, dict):
            raise ValueError("Validation response data must be an object")
        logger.info(f"Validation response data: {data}")
    except Exception as exc:
        logger.error(f"Error in validation request: {exc}")
        return ValidationOutput({"is_valid": False, "reason": str(exc)})

    commit.scoring_logs[0].validation_output = data
    checks: dict[str, dict] = {}
    for check_name, check in data.items():
        if check_name in {"is_valid", "reason", "failed_at"}:
            continue
        if isinstance(check, bool):
            checks[check_name] = {"is_valid": check}
        elif isinstance(check, dict) and ("is_good" in check or "is_valid" in check):
            checks[check_name] = check
    if not checks:
        failed_at = data.get("failed_at", "UNKNOWN")
        reason = data.get("reason", "No reason provided")
        checks[failed_at] = {"is_valid": False, "reason": reason}
    output = ValidationOutput(data=data, checks=checks)
    if output.is_valid:
        logger.success("Submission passed validation")
    return output


def store_validation_output(ctx: EvaluationContext, output: ValidationOutput) -> None:
    ctx.result_publisher.publish_validation(ctx.commit_context, output.data)
    for check_name, check in output.checks.items():
        ctx.result_publisher.publish_validation(
            ctx.commit_context, check, check_name=check_name
        )


def reject_invalid_submission(ctx: EvaluationContext) -> None:
    commit = ctx.miner_commit
    logger.warning(
        f"Skipping comparison for miner {commit.miner_hotkey} "
        "due to invalid submission."
    )
    log = commit.scoring_logs[0]
    log.score = 0.0
    error = "Invalid submission"
    log.error = f"{log.error} | {error}" if log.error else error
    commit.comparison_logs["check/validation"] = [
        ComparisonLog(similarity_score=1, reason=error)
    ]


__all__ = [
    "ValidationOutput",
    "reject_invalid_submission",
    "store_validation_output",
    "validate",
]
