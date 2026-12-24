"""One challenge evaluation for one miner commit.

The whole flow lives here so it can be read top to bottom:

    run()
      prepare challenge container
      run miner container
      collect miner output (submit + store files)
      validate submission
        invalid -> reject
        valid   -> compare (gate + reference + baseline)
                -> score (new inputs + same-score comparison)
      finalize (accepted / penalty / score)
      cleanup containers
"""

from __future__ import annotations

import logging
import math
import os
import time
import traceback
from dataclasses import dataclass, field
from typing import Any

import requests

from ..config.containers import containers_config
from ..config.internal_services import internal_services_config
from ..schema import ComparisonLog, ScoringLog
from ..commit_context import ReferenceCommit, ScoringCommit, ScoringWorkItem
from ..result_publisher import ResultPublisher
from ..utils import docker as docker_utils

logger = logging.getLogger(__name__)

# Gate values that were hard-coded in the original flow.
_HIGH_COMPARISON_SKIP_THRESHOLD = 0.6
_SIMILARITY_PENALTY_START = 0.4


@dataclass(frozen=True)
class ValidationOutput:
    """Validation payload plus independently persisted named checks."""

    data: dict
    checks: dict[str, dict] = field(default_factory=dict)

    @property
    def is_valid(self) -> bool:
        return bool(self.data.get("is_valid", False))


def _ease_circle_in_out_shifted(value: float) -> float:
    value = value**1.5
    if value < 0.5:
        return 0.5 * (1 - math.sqrt(1 - (2 * value) ** 2))
    return 0.5 * (math.sqrt(1 - (2 * value - 2) ** 2) + 1)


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


def adjust_score_by_similarity(raw_score: float, similarity: float | None) -> float:
    """Reduce a score only when comparison provides evidence of copying."""
    if similarity is None or similarity < _SIMILARITY_PENALTY_START:
        return raw_score
    return raw_score * (1 - _scaling_from_similarity(similarity))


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
        self.challenge_name = challenge_name
        self.challenge_info = challenge_info
        self.miner_commit: ScoringCommit = work_item.commit
        self.context = work_item.context
        self.reference_comparison_commits = reference_comparison_commits
        self.miners_docker_info = miners_docker_info
        self.result_publisher = result_publisher

        self.failed = False
        self.docker_client = docker_utils.create_docker_client()
        self.local_network = "redteam_local"
        self.miner_ip: str | None = None
        self.challenge_container = None

        comparison_config = challenge_info.get("comparison_config", {})
        self.max_self_comparison_score = comparison_config.get(
            "max_self_comparison_score", 0.9
        )
        self.challenge_min_acceptable_score = challenge_info.get(
            "challenge_min_acceptable_score", 0.9
        )
        self.comparison_min_acceptable_score = comparison_config.get(
            "min_acceptable_score", 0.7
        )

    # ------------------------------------------------------------------
    # Pipeline
    # ------------------------------------------------------------------

    def run(self) -> None:
        """Run every stage for this commit and always clean up containers."""
        commit = self.miner_commit
        try:
            self._prepare_challenge()
            try:
                self._run_miner()
                self._collect_output()

                self._set_commit_state("VALIDATING")
                validation = self._validate()
                self._store_validation_output(validation)
                if not validation.is_valid:
                    self._reject_invalid_submission()
                else:
                    self._set_commit_state("COMPARING")
                    self._compare()
                    self._update_result_with_comparisons()

                    self._set_commit_state("SCORING")
                    self._score()
                    self._same_score_comparison()

                self._finalize()
            except Exception as exc:
                self.failed = True
                logger.error(
                    f"Error while processing miner {commit.miner_uid} - "
                    f"{commit.miner_hotkey}: {exc}"
                )
                logger.error(traceback.format_exc())
                if not commit.scoring_logs:
                    commit.scoring_logs.append(
                        ScoringLog(miner_input=None, miner_output=None, score=0, error=str(exc))
                    )
        finally:
            self._cleanup()

    # ------------------------------------------------------------------
    # Containers
    # ------------------------------------------------------------------

    def _prepare_challenge(self) -> None:
        """Start the challenge container on an isolated network and wait for health."""
        docker_utils.remove_container(
            client=self.docker_client,
            container_name=self.challenge_name,
            stop_timeout=10,
            force=True,
            remove_volumes=True,
        )
        docker_utils.create_network(
            client=self.docker_client,
            network_name=self.local_network,
            allow_internet=False,
        )
        self.challenge_container = docker_utils.run_container(
            client=self.docker_client,
            image=self.challenge_info["challenge_image"],
            detach=True,
            ports={f"{containers_config.CHALLENGE_DOCKER_PORT}/tcp": containers_config.CHALLENGE_DOCKER_PORT},
            **self.challenge_info.get("challenge_container_run_kwargs", {}),
        )
        logger.info(
            f"[CONTROLLER] Challenge container started: {self.challenge_container.status}"
        )
        protocol, ssl_verify = self._check_protocol(is_challenger=True)
        docker_utils.check_container_alive(
            container=self.challenge_container,
            health_port=containers_config.CHALLENGE_DOCKER_PORT,
            protocol=protocol,
            ssl_verify=ssl_verify,
        )

    def _run_miner(self) -> None:
        """Start the miner image, record its IP, and wait for it to answer."""
        commit = self.miner_commit
        if not docker_utils.is_image_digest_format_valid(commit.docker_hub_id):
            raise ValueError("Invalid image format")

        docker_utils.remove_container_by_port(
            client=self.docker_client,
            port=containers_config.MINER_DOCKER_PORT,
        )
        logger.info(
            f"[CONTROLLER] Running miner {commit.miner_uid} - {commit.docker_hub_id}"
        )

        start_time = time.time()
        miner_docker_info = self.miners_docker_info.get(str(commit.miner_uid), {})
        miner_container = docker_utils.run_container(
            is_miner=True,
            client=self.docker_client,
            image=commit.docker_hub_id,
            detach=True,
            miner_docker_info=miner_docker_info,
            **self.challenge_info.get("miner_container_run_kwargs", {}),
        )
        miner_container.reload()
        network = miner_container.attrs["NetworkSettings"]["Networks"].get(
            self.local_network, None
        )
        self.miner_ip = network.get("IPAddress", None) if network else "localhost"

        protocol, ssl_verify = self._check_protocol(is_challenger=False)
        docker_utils.check_container_alive(
            container=miner_container,
            health_port=containers_config.MINER_DOCKER_PORT,
            protocol=protocol,
            ssl_verify=ssl_verify,
            timeout=self.challenge_info.get("docker_run_timeout", 600),
            start_time=start_time,
            ip=self.miner_ip,
        )

    def _cleanup(self) -> None:
        docker_utils.remove_container_by_port(
            client=self.docker_client,
            port=containers_config.MINER_DOCKER_PORT,
        )
        docker_utils.clean_docker_resources(
            client=self.docker_client,
            remove_containers=True,
            remove_images=True,
        )
        logger.debug("[CONTROLLER] Challenge completed, cleaning up container")
        docker_utils.remove_container(
            client=self.docker_client,
            container_name=self.challenge_name,
            stop_timeout=10,
            force=True,
            remove_volumes=True,
        )
        docker_utils.clean_docker_resources(
            client=self.docker_client,
            remove_containers=True,
            remove_images=False,
        )

    # ------------------------------------------------------------------
    # Stage 1: collect miner output
    # ------------------------------------------------------------------

    def _collect_output(self) -> None:
        """Ask the miner to solve, record the result, and store its commit files."""
        miner_output, error_message = self._submit_challenge_to_miner()
        self._record_scoring_log(miner_output, error_message)
        self._store_commit_files(miner_output)

    def _submit_challenge_to_miner(self) -> tuple[dict | None, str]:
        error_message = ""
        try:
            protocol, ssl_verify = self._check_protocol(is_challenger=False)
            response = requests.post(
                f"{protocol}://{self.miner_ip}:{containers_config.MINER_DOCKER_PORT}/solve",
                timeout=self.challenge_info.get("challenge_solve_timeout", 60),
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

    def _record_scoring_log(self, miner_output: dict | None, error_message: str) -> None:
        commit = self.miner_commit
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

    def _store_commit_files(self, miner_output: dict | None) -> None:
        commit_files = (miner_output or {}).get("commit_files")
        if not isinstance(commit_files, list):
            raise ValueError("Miner output must contain a commit_files list")
        for index, commit_file in enumerate(commit_files):
            if not isinstance(commit_file, dict):
                raise ValueError(f"Commit file {index} must be an object")
            self.result_publisher.publish_file(self.context, commit_file, index)

    # ------------------------------------------------------------------
    # Stage 2: validation
    # ------------------------------------------------------------------

    def _validate(self) -> ValidationOutput:
        commit = self.miner_commit
        miner_output = commit.scoring_logs[0].miner_output or {}
        script_identifier = self.challenge_info.get("script_path_identifier")
        miner_script = miner_output.get(script_identifier)
        if not miner_script:
            logger.warning(
                f"[CONTROLLER] Miner {commit.miner_hotkey} has no valid script output."
            )
            return ValidationOutput({"is_valid": False, "reason": "Missing script output"})

        try:
            base_url = str(internal_services_config.API_URL).rstrip("/")
            challenge_type = self.challenge_info.get("challenge_type", "default")
            response = requests.post(
                f"{base_url}/check/challenge/{challenge_type}/",
                timeout=self.challenge_info.get("challenge_compare_timeout", 240),
                verify=False,  # nosec
                json={"miner_script": miner_script, "user_id": commit.docker_hub_id},
                headers=self._internal_headers(),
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
        return ValidationOutput(data=data, checks=checks)

    def _reject_invalid_submission(self) -> None:
        commit = self.miner_commit
        logger.warning(
            f"[CONTROLLER] Skipping comparison for miner {commit.miner_hotkey} "
            "due to invalid submission."
        )
        log = commit.scoring_logs[0]
        log.score = 0.0
        error = "Invalid submission"
        log.error = f"{log.error} | {error}" if log.error else error
        commit.comparison_logs["check/validation"] = [
            ComparisonLog(similarity_score=1, reason=error)
        ]

    def _store_validation_output(self, output: ValidationOutput) -> None:
        self.result_publisher.publish_validation(self.context, output.data)
        for check_name, check in output.checks.items():
            self.result_publisher.publish_validation(
                self.context, check, check_name=check_name
            )

    # ------------------------------------------------------------------
    # Stage 3: comparison
    # ------------------------------------------------------------------

    def _compare(self) -> None:
        """Gate on the global comparison check, then run reference + baseline."""
        commit = self.miner_commit
        max_score = self._check_comparison_score()
        if max_score >= _HIGH_COMPARISON_SKIP_THRESHOLD:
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
        self._reference_comparisons()

    def _check_comparison_score(self) -> float:
        """Fast pre-check against every reference commit. Returns the max similarity."""
        commit = self.miner_commit
        max_score = 0.0
        comparisons: list[tuple[str, dict]] = []
        try:
            miner_files = commit.scoring_logs[0].miner_output.get("commit_files")
            headers = self._internal_headers()
            for reference in self._limited_reference_commits():
                if reference.miner_uid == commit.miner_uid:
                    continue
                response = requests.post(
                    f"{internal_services_config.API_URL}/compare/all",
                    json={
                        "challenge_type": self.challenge_info.get("challenge_type", None),
                        "miner_script": miner_files,
                        "reference_script": reference.files,
                        "user_id": commit.docker_hub_id,
                    },
                    timeout=100,
                    verify=False,  # nosec
                    headers=headers,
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
            logger.info(f"Max comparison score for miner {commit.miner_hotkey}: {max_score}")
        except Exception as exc:
            logger.error(f"[CONTROLLER] Error while checking comparison score: {exc}")

        for target_commit_id, result in comparisons:
            self.result_publisher.publish_comparison(self.context, target_commit_id, result)
        return max_score

    def _reference_comparisons(self) -> None:
        """Compare against reference commits until one is too similar, then baseline."""
        for reference in self._limited_reference_commits():
            if self._reference_comparison(reference):
                return
        self._baseline_comparison()

    def _reference_comparison(self, reference: ReferenceCommit) -> bool:
        """Returns True when similarity is high enough to stop further comparisons."""
        commit = self.miner_commit
        key = self._unique_commit_key(reference)
        logger.info(f"[CONTROLLER] Running comparison with reference commit {key}")
        commit.comparison_logs.setdefault(key, [])

        if not reference.files or not commit.scoring_logs or commit.scoring_logs[0].miner_output is None:
            logger.warning(
                f"[CONTROLLER] Skipping comparison with {reference.commit_id} "
                "because files or miner output are missing."
            )
            return False

        miner_output = commit.scoring_logs[0].miner_output.copy()
        reference_output = {"commit_files": reference.files}
        result = self._compare_outputs(miner_output, reference.files, commit.docker_hub_id)
        similarity = result.get("similarity_score", 1.0)
        reason = result.get("reason", "Unknown")
        self._exclude_output_keys(miner_output, reference_output)
        self.result_publisher.publish_comparison(self.context, reference.commit_id, result)

        if (
            commit.miner_hotkey == reference.miner_hotkey
            and similarity < self.max_self_comparison_score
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

        min_acceptable = self.challenge_info["comparison_config"].get(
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

    def _compare_outputs(
        self, miner_output: dict, reference_files: list[dict], user_id: str | None
    ) -> dict:
        """POST one pairwise comparison to the internal /compare endpoint."""
        payload = {
            "challenge_type": self.challenge_info.get("challenge_type", None),
            "challenge_name": self.challenge_info.get("name", None),
            "miner_script": miner_output.get("commit_files"),
            "reference_script": reference_files,
            "identifier": self.challenge_info.get("script_path_identifier", None),
            "user_id": user_id,
        }
        try:
            response = requests.post(
                f"{internal_services_config.API_URL}/compare",
                timeout=self._compare_timeout(),
                verify=False,  # nosec
                json=payload,
                headers=self._internal_headers(),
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

    def _baseline_comparison(self) -> None:
        commit = self.miner_commit
        try:
            miner_output = commit.scoring_logs[0].miner_output.copy()
            if not miner_output:
                raise ValueError("Miner output is None or empty.")
            identifier = self.challenge_info.get("script_path_identifier", None)
            payload = {
                "challenge_type": self.challenge_info.get("challenge_type", None),
                "miner_script": miner_output.get(identifier, None),
                "identifier": identifier,
                "user_id": commit.docker_hub_id,
            }
            base_url = str(internal_services_config.API_URL).rstrip("/")
            response = requests.post(
                f"{base_url}/compare/baseline-scripts",
                timeout=self._compare_timeout(default=240),
                verify=False,  # nosec
                json=payload,
                headers=self._internal_headers(),
            )
            data = response.json().get("data", {})
            if not data:
                logger.warning(
                    f"[CONTROLLER] No baseline comparison data for {commit.miner_hotkey}."
                )
                return
            self._store_baseline_results(data, miner_output)
        except Exception as exc:
            logger.error(f"Error in baseline comparison request: {exc}")

    def _store_baseline_results(self, data: list, miner_output: dict) -> None:
        baseline_commit_id = self.result_publisher.get_or_create_baseline_commit(
            self.context.challenge_id, self.context.miner_id
        )
        results: list[dict] = []
        max_similarity = 0.0
        for outputs in data:
            target = outputs.get("target", "script_1")
            similarity = outputs.get("similarity_score", 1.0)
            if isinstance(similarity, int):
                similarity = float(similarity)
            elif not isinstance(similarity, float):
                similarity = 1.0
            self.miner_commit.comparison_logs.setdefault(f"baseline_{target}", []).append(
                ComparisonLog(
                    miner_output=miner_output,
                    similarity_score=similarity,
                    reason=outputs.get("reason", "Unknown"),
                )
            )
            results.append(outputs)
            max_similarity = max(max_similarity, similarity)

        if results:
            self.result_publisher.publish_comparison(
                self.context,
                baseline_commit_id,
                {
                    "similarity_score": max_similarity,
                    "reason": "baseline comparison",
                    "baseline_results": results,
                },
            )

    def _same_score_comparison(self) -> None:
        """Check the miner's score against reference commits with a similar score."""
        commit = self.miner_commit
        if not commit.scoring_logs:
            logger.warning(
                f"[CONTROLLER] No scoring logs for {commit.miner_hotkey}; "
                "skipping same score comparison."
            )
            return
        scoring_log = commit.scoring_logs[0]
        score = scoring_log.score
        if score is None or score <= self.challenge_min_acceptable_score:
            return

        in_range = [
            ref
            for ref in self.reference_comparison_commits
            if abs(ref.score - score) <= 0.1
        ]
        if not in_range:
            logger.info(
                f"[CONTROLLER] No reference commits in score range for "
                f"{commit.miner_hotkey}; skipping same score comparison."
            )
            return

        for ref in in_range[:3]:
            self._same_score_pair(ref, scoring_log)

    def _same_score_pair(self, ref: ReferenceCommit, scoring_log: ScoringLog) -> None:
        commit = self.miner_commit
        result = self._same_score_request(scoring_log.miner_output, ref)
        similarity = result.get("similarity_score") if isinstance(result, dict) else None
        if similarity is None or similarity < self.comparison_min_acceptable_score:
            return

        if commit.miner_hotkey == ref.miner_hotkey and similarity < self.max_self_comparison_score:
            logger.info(
                f"[CONTROLLER] Skipping same-score self-comparison for {commit.miner_hotkey}: "
                f"similarity {similarity} below {self.max_self_comparison_score}."
            )
            return

        key = self._unique_commit_key(ref)
        commit.comparison_logs[key] = [
            ComparisonLog(
                similarity_score=similarity,
                reason=result.get("reason", "similarity score above threshold"),
            )
        ]
        self.result_publisher.publish_comparison(self.context, ref.commit_id, result)

    def _same_score_request(self, miner_output: dict, ref: ReferenceCommit) -> dict:
        """POST to /compare/same-score. Returns the response data dict."""
        payload = {
            "challenge_type": self.challenge_info.get("challenge_type", None),
            "challenge_name": self.challenge_info.get("name", None),
            "miner_script": miner_output.get("commit_files"),
            "reference_script": ref.files,
            "miner_metadata": {
                "score": miner_output.get("score", 0),
                "telemetry": miner_output.get("telemetry", {}),
            },
            "reference_metadata": {"score": ref.score, "telemetry": {}},
            "user_id": self.miner_commit.docker_hub_id,
        }
        try:
            response = requests.post(
                f"{internal_services_config.API_URL}/compare/same-score",
                timeout=self._compare_timeout(),
                verify=False,  # nosec
                json=payload,
                headers=self._internal_headers(),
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

    # ------------------------------------------------------------------
    # Stage 4: scoring
    # ------------------------------------------------------------------

    def _score(self) -> None:
        """Score the miner on new inputs, unless the similarity gate already rejects it."""
        commit = self.miner_commit
        scoring_log = commit.scoring_logs[0]
        miner_output = scoring_log.miner_output
        highest_similarity = commit.get_higest_comparison_score()
        if (
            highest_similarity >= self.comparison_min_acceptable_score
            or highest_similarity == 0.0
        ):
            logger.info(
                f"[CONTROLLER] Skipping scoring for {commit.miner_hotkey} "
                f"due to comparison score: {highest_similarity}"
            )
            scoring_log.score = 0.0
            message = "Skipped scoring due to high comparison score."
            scoring_log.error = f"{scoring_log.error} | {message}" if scoring_log.error else message
        else:
            scoring_log.score = (
                self._score_challenge(miner_output) if miner_output is not None else 0.0
            )

        # Results and telemetry are still collected when scoring was skipped,
        # matching the original flow.
        if miner_output is not None:
            self._collect_challenge_extras(miner_output)

    def _collect_challenge_extras(self, miner_output: dict) -> None:
        """Fetch the challenge's results (stored) and telemetry (attached to output)."""
        miner_output["scoring_results"] = self._challenge_data(
            self.challenge_info.get("results_path", "/results"),
            headers=self._results_headers(),
        )
        self.result_publisher.publish_output(self.context, miner_output["scoring_results"])

        telemetry_path = self.challenge_info.get("telemetry_path", "/telemetry")
        if telemetry_path:
            miner_output["telemetry"] = self._challenge_data(telemetry_path)

    def _score_challenge(self, miner_output: dict) -> float:
        """POST the miner output to the challenge's /score endpoint."""
        protocol, ssl_verify = self._check_protocol(is_challenger=True)
        try:
            response = requests.post(
                f"{protocol}://localhost:{containers_config.CHALLENGE_DOCKER_PORT}/score",
                verify=ssl_verify,
                json=miner_output,
                headers=self.challenge_info.get("scoring_headers", {}),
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

    # ------------------------------------------------------------------
    # Stage 5: finalize
    # ------------------------------------------------------------------

    def _finalize(self) -> None:
        """Turn scoring and comparison logs into accepted / penalty / score."""
        commit = self.miner_commit
        if not commit.scoring_logs:
            raise ValueError("Scoring produced no scoring logs")

        raw_score = float(commit.get_higest_scoring_score())
        penalty = float(commit.get_higest_comparison_score()) if commit.comparison_logs else None
        commit.penalty = penalty
        commit.accepted = raw_score >= self.challenge_min_acceptable_score and (
            penalty is None or 0 <= penalty <= self.comparison_min_acceptable_score
        )
        commit.score = adjust_score_by_similarity(raw_score, penalty)

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------

    def _set_commit_state(self, state: str) -> None:
        try:
            self.result_publisher.client.update(
                f"/commits/{self.context.commit_id}", {"state": state}
            )
        except Exception:
            logger.warning(
                f"[CONTROLLER] Failed to set commit state to {state}: "
                f"{traceback.format_exc()}"
            )

    def _update_result_with_comparisons(self) -> None:
        logs_by_key = self.miner_commit.comparison_logs
        if not logs_by_key:
            return
        summary: dict[str, Any] = {
            key: [
                {"similarity_score": log.similarity_score, "reason": getattr(log, "reason", None)}
                for log in logs
                if log.similarity_score is not None
            ]
            for key, logs in logs_by_key.items()
        }
        try:
            self.result_publisher.update_result_meta(self.context, {"comparisons": summary})
        except Exception:
            logger.warning(
                f"[CONTROLLER] Failed to update commit_result with comparison data: "
                f"{traceback.format_exc()}"
            )

    def _limited_reference_commits(self) -> list[ReferenceCommit]:
        references = self.reference_comparison_commits
        limit = self.challenge_info["comparison_config"].get("max_unique_commits", None)
        return references[:limit] if limit else references

    @staticmethod
    def _unique_commit_key(reference: ReferenceCommit) -> str:
        return f"{reference.miner_uid}_{reference.commit_id[:10]}"

    def _compare_timeout(self, default: int = 300) -> int:
        return self.challenge_info.get("challenge_compare_timeout", default)

    @staticmethod
    def _internal_headers() -> dict:
        return {
            "Content-Type": "application/json",
            "X-API-KEY": internal_services_config.API_KEY,
        }

    @staticmethod
    def _results_headers() -> dict:
        api_key = os.environ.get("RT_CHALLENGE_API_KEY")
        return {"X-API-Key": api_key} if api_key else {}

    def _exclude_output_keys(self, miner_output: dict, reference_output: dict) -> None:
        """Remove large challenge-specific fields from stored comparison outputs."""
        default_keys = ["commit_files", "scoring_results"]
        if self.challenge_info.get("challenge_type") == "ada":
            default_keys.append("telemetry")
        for key in self.challenge_info.get("excluded_output_keys", default_keys):
            miner_output[key] = None
            reference_output[key] = None

    def _check_protocol(self, is_challenger: bool = True) -> tuple[str, bool | None]:
        """Return (scheme, ssl_verify) for the challenge or miner container."""
        protocol = "http"
        ssl_verify: bool | None = None
        protocols = self.challenge_info.get("protocols")
        if protocols:
            side = "challenger" if is_challenger else "miner"
            protocol = protocols.get(side, protocol)
            ssl_verify = protocols.get(f"{side}_ssl_verify", ssl_verify)
        return protocol, ssl_verify

    def _challenge_data(self, path: str, headers: dict | None = None) -> dict:
        protocol, ssl_verify = self._check_protocol(is_challenger=True)
        url = f"{protocol}://localhost:{containers_config.CHALLENGE_DOCKER_PORT}/{path.lstrip('/')}"
        try:
            response = requests.get(url, timeout=5, verify=ssl_verify, headers=headers or {})
            response.raise_for_status()
            return response.json() if response.content else {}
        except Exception as exc:
            logger.error(f"[CONTROLLER] Unable to fetch {path}: {exc}")
            return {}


__all__ = ["Evaluation", "ValidationOutput", "adjust_score_by_similarity"]
