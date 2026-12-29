"""Shared state passed to every evaluation stage."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..core_api import ResultPublisher
from ..models import CommitContext, ReferenceCommit, ScoringCommit


@dataclass
class EvaluationContext:
    """Everything the stages share while one commit is evaluated."""

    challenge_name: str
    challenge_info: dict
    miner_commit: ScoringCommit
    commit_context: CommitContext
    reference_comparison_commits: list[ReferenceCommit]
    miners_docker_info: dict[str, dict]
    result_publisher: ResultPublisher
    # Neuron that owns the baseline commits (not the submitting miner).
    baseline_neuron_id: str

    # Set once the miner container is running.
    miner_ip: str | None = None

    # Thresholds read from the challenge config.
    max_self_comparison_score: float = field(init=False)
    challenge_min_acceptable_score: float = field(init=False)
    comparison_min_acceptable_score: float = field(init=False)

    def __post_init__(self) -> None:
        comparison_config = self.challenge_info.get("comparison_config", {})
        self.max_self_comparison_score = comparison_config.get(
            "max_self_comparison_score", 0.9
        )
        self.challenge_min_acceptable_score = self.challenge_info.get(
            "challenge_min_acceptable_score", 0.9
        )
        self.comparison_min_acceptable_score = comparison_config.get(
            "min_acceptable_score", 0.7
        )

    def set_commit_state(self, state: str) -> None:
        self.result_publisher.set_commit_state(self.commit_context.commit_id, state)

    def limited_reference_commits(self) -> list[ReferenceCommit]:
        references = self.reference_comparison_commits
        limit = self.challenge_info["comparison_config"].get("max_unique_commits", None)
        return references[:limit] if limit else references

    @staticmethod
    def unique_commit_key(reference: ReferenceCommit) -> str:
        return f"{reference.miner_uid}_{reference.commit_id[:10]}"

    def compare_timeout(self, default: int = 300) -> int:
        return self.challenge_info.get("challenge_compare_timeout", default)

    def check_protocol(self, is_challenger: bool = True) -> tuple[str, bool | None]:
        """Return (scheme, ssl_verify) for the challenge or miner container."""
        protocol = "http"
        ssl_verify: bool | None = None
        protocols = self.challenge_info.get("protocols")
        if protocols:
            side = "challenger" if is_challenger else "miner"
            protocol = protocols.get(side, protocol)
            ssl_verify = protocols.get(f"{side}_ssl_verify", ssl_verify)
        return protocol, ssl_verify


__all__ = ["EvaluationContext"]
