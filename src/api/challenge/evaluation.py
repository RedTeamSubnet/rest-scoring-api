"""One challenge evaluation for one miner commit.

Start reading at ``Evaluation._run_stages``. Each stage has its own module:

    docker_utilities  start / clean up the challenge and miner containers
    submission        1. ask the miner to solve, store its files
    validation        2. check the submission follows the rules
    comparison        3. look for copied work
    scoring           4. score it in the challenge container
    finalization      5. decide penalty, score and accepted / rejected

``context`` holds the state the stages share.
"""

from __future__ import annotations

import logging
import traceback

from ..core_api import ResultPublisher
from ..models import ReferenceCommit, ScoringWorkItem
from ..schema import ScoringLog
from .comparison import compare, compare_same_score, store_comparison_summary
from .context import EvaluationContext
from .docker_utilities import EvaluationContainers
from .finalization import finalize
from .scoring import score
from .submission import collect_submission
from .validation import reject_invalid_submission, store_validation_output, validate

logger = logging.getLogger(__name__)


class Evaluation:
    """Evaluate one queued commit end to end and persist its results."""

    def __init__(
        self,
        challenge_name: str,
        challenge_info: dict,
        work_item: ScoringWorkItem,
        reference_comparison_commits: list[ReferenceCommit],
        miners_docker_info: dict[str, dict],
        result_publisher: ResultPublisher,
    ):
        self.ctx = EvaluationContext(
            challenge_name=challenge_name,
            challenge_info=challenge_info,
            miner_commit=work_item.commit,
            commit_context=work_item.context,
            reference_comparison_commits=reference_comparison_commits,
            miners_docker_info=miners_docker_info,
            result_publisher=result_publisher,
        )
        self.containers = EvaluationContainers(self.ctx)
        self.failed = False

    def run(self) -> None:
        """Run every stage for this commit and always clean up containers."""
        try:
            self.containers.start_challenge()
            try:
                self._run_stages()
            except Exception as exc:
                self._record_failure(exc)
        finally:
            self.containers.cleanup()

    def _run_stages(self) -> None:
        ctx = self.ctx
        self.containers.start_miner()
        collect_submission(ctx)

        ctx.set_commit_state("VALIDATING")
        validation = validate(ctx)
        store_validation_output(ctx, validation)

        if validation.is_valid:
            ctx.set_commit_state("COMPARING")
            compare(ctx)
            store_comparison_summary(ctx)

            ctx.set_commit_state("SCORING")
            score(ctx)
            compare_same_score(ctx)
        else:
            reject_invalid_submission(ctx)

        finalize(ctx)

    def _record_failure(self, exc: Exception) -> None:
        self.failed = True
        commit = self.ctx.miner_commit
        logger.error(
            f"Error while processing miner {commit.miner_uid} - "
            f"{commit.miner_hotkey}: {exc}"
        )
        logger.error(traceback.format_exc())
        if not commit.scoring_logs:
            commit.scoring_logs.append(
                ScoringLog(miner_input=None, miner_output=None, score=0, error=str(exc))
            )


__all__ = ["Evaluation"]
