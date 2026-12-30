"""Every scoring step, run against fake core-api, internal services and containers.

Tests follow the order of ``Evaluation._run_stages``. The last section runs a
whole ``ScoringApi.forward`` pass.
"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
import requests.adapters

import src.api.__main__ as scoring_app
from src.api.config import containers_config, internal_services_config
from src.api.core_api import CoreApiClient, ResultPublisher
from src.api.models import CommitContext, ReferenceCommit, ScoringCommit
from src.api.schema import ScoringLog
from src.api.scoring import docker_utilities
from src.api.scoring.challenge_score import score
from src.api.scoring.comparison import (
    compare,
    compare_same_score,
    store_comparison_summary,
)
from src.api.scoring.context import EvaluationContext
from src.api.scoring.docker_utilities import EvaluationContainers
from src.api.scoring.finalization import finalize
from src.api.scoring.submission import collect_submission
from src.api.scoring.validation import (
    reject_invalid_submission,
    store_validation_output,
    validate,
)
from src.api.utils.docker import is_container_alive

from .fakes import FakeCoreApi, FakeHttp, FakeService

CORE_URL = "http://core.test/api/v1"
INTERNAL_URL = "http://internal.test/api/v1"
MINER_HOST = "miner.test"
IMAGE = f"registry/miner@sha256:{'a' * 64}"
FILES = [
    {"file_name": "main.py", "content": "print('miner')"},
    {"file_name": "utils.py", "content": "x = 1"},
]
REFERENCE_FILES = [{"file_name": "main.py", "content": "print('reference')"}]
CHALLENGE_INFO = {
    "name": "challenge",
    "challenge_image": "challenge:latest",
    "challenge_type": "ada",
    "script_path_identifier": "commit_files",
    "scoring_headers": {"X-Score-Key": "score-secret"},
    "comparison_config": {},
}


# MARK: Fixtures


@pytest.fixture
def services(monkeypatch):
    """Route all HTTP traffic to fakes and fail on any request nobody expected."""
    http = FakeHttp()
    fakes = SimpleNamespace(
        core=FakeCoreApi(api_key="core-secret"),
        internal=FakeService(),
        challenge=FakeService(),
        miner=FakeService(),
    )
    http.mount(CORE_URL, fakes.core)
    http.mount(INTERNAL_URL, fakes.internal)
    http.mount(
        f"http://localhost:{containers_config.CHALLENGE_DOCKER_PORT}", fakes.challenge
    )
    http.mount(
        f"http://{MINER_HOST}:{containers_config.MINER_DOCKER_PORT}", fakes.miner
    )
    monkeypatch.setattr(
        requests.adapters.HTTPAdapter,
        "send",
        lambda _adapter, request, **_kwargs: http.send(request),
    )
    monkeypatch.setattr(internal_services_config, "API_URL", INTERNAL_URL)
    monkeypatch.setattr(internal_services_config, "API_KEY", "internal-secret")
    monkeypatch.setattr(containers_config, "CHALLENGE_API_KEY", "challenge-secret")

    # Happy path. Each test overrides only the reply it is about.
    fakes.miner.reply("POST", "/solve", {"commit_files": FILES})
    fakes.internal.reply(
        "POST",
        "/check/challenge/ada/",
        {"data": {"is_valid": True, "format": True}},
    )
    for path in ("/compare/all", "/compare", "/compare/same-score"):
        fakes.internal.reply("POST", path, similarity(0.3))
    fakes.internal.reply("POST", "/compare/baseline-scripts", {"data": []})
    fakes.challenge.reply("POST", "/score", 0.95)
    fakes.challenge.reply("GET", "/results", {"detected": 3})
    fakes.challenge.reply("GET", "/telemetry", {"clicks": 7})

    yield fakes

    assert http.unexpected == []


@pytest.fixture
def docker(monkeypatch):
    """Replace the Docker helpers, keeping the image format check real."""
    helpers = Mock()
    helpers.is_image_digest_format_valid = (
        docker_utilities.docker_utils.is_image_digest_format_valid
    )
    helpers.run_container.return_value.attrs = {
        "NetworkSettings": {"Networks": {"redteam_local": {"IPAddress": MINER_HOST}}}
    }
    monkeypatch.setattr(docker_utilities, "docker_utils", helpers)
    return helpers


@pytest.fixture
def make_ctx(services):
    """Build the state a step receives. Steps publish to the fake core-api."""

    def _make_ctx(
        *, output=None, step_score=None, similarities=(), references=(), **info
    ):
        commit = ScoringCommit(
            miner_uid=1,
            miner_hotkey="hotkey-a",
            challenge_name="challenge",
            docker_hub_id=IMAGE,
            encrypted_commit="cipher-a",
        )
        if output is not None or step_score is not None:
            commit.scoring_logs = [ScoringLog(miner_output=output, score=step_score)]
        if similarities:
            commit.comparison_logs = {
                "previous": [SimpleNamespace(similarity_score=s) for s in similarities]
            }
        services.core.add("commits", id="commit-a", state="VALIDATING")
        services.core.add("commit-results", id="result-a", commit_id="commit-a")
        return EvaluationContext(
            challenge_name="challenge",
            challenge_info={**CHALLENGE_INFO, **info},
            miner_commit=commit,
            commit_context=CommitContext(
                "commit-a", "result-a", "challenge-a", "miner-a"
            ),
            reference_comparison_commits=list(references),
            miners_docker_info={"1": {"dockerhub_username": "miner"}},
            result_publisher=ResultPublisher(CoreApiClient(CORE_URL, "core-secret")),
            baseline_neuron_id="baseline-neuron",
            miner_ip=MINER_HOST,
        )

    return _make_ctx


def similarity(value, reason="Compared"):
    return {"data": {"similarity_score": value, "reason": reason}}


def reference(commit_id="reference-a", **overrides):
    values = {
        "commit_id": commit_id,
        "miner_uid": 2,
        "miner_hotkey": "hotkey-b",
        "files": REFERENCE_FILES,
        "score": 0.9,
        "penalty": 0.1,
        **overrides,
    }
    return ReferenceCommit(**values)


def submission():
    return {"commit_files": FILES}


# MARK: Containers


def test_containers_start_challenge_then_miner(docker, make_ctx):
    ctx = make_ctx()
    ctx.miner_ip = None
    containers = EvaluationContainers(ctx)

    containers.start_challenge()
    containers.start_miner()

    challenge_run, miner_run = docker.run_container.call_args_list
    assert challenge_run.kwargs["image"] == "challenge:latest"
    assert miner_run.kwargs["image"] == IMAGE
    assert miner_run.kwargs["miner_docker_info"] == {"dockerhub_username": "miner"}
    assert docker.create_network.call_args.kwargs["allow_internet"] is False
    assert docker.check_container_alive.call_count == 2
    assert ctx.miner_ip == MINER_HOST


def test_containers_reject_image_without_digest(docker, make_ctx):
    ctx = make_ctx()
    ctx.miner_commit.docker_hub_id = "registry/miner:latest"

    with pytest.raises(ValueError, match="Invalid image format"):
        EvaluationContainers(ctx).start_miner()

    docker.run_container.assert_not_called()


@pytest.mark.parametrize(
    "error, expected",
    [
        (None, True),
        (requests.ConnectionError(), False),
        (requests.ReadTimeout(), False),
    ],
)
def test_health_check_treats_no_answer_as_not_ready(services, error, expected):
    services.challenge.reply("GET", "/health", error or {})

    port = containers_config.CHALLENGE_DOCKER_PORT
    assert is_container_alive(port=port, ip="localhost") is expected


# MARK: 1. Submission


def test_submission_stores_every_miner_file_in_core(services, make_ctx):
    ctx = make_ctx()

    collect_submission(ctx)

    assert ctx.miner_commit.scoring_logs[0].miner_output == submission()
    stored = services.core.rows("commit-files", commit_id="commit-a")
    assert [(f["role"], f["orig_filename"], f["data"]) for f in stored] == [
        ("submission-0", "main.py", "print('miner')"),
        ("submission-1", "utils.py", "x = 1"),
    ]


def test_submission_retry_updates_files_instead_of_duplicating(services, make_ctx):
    ctx = make_ctx()
    collect_submission(ctx)
    changed = [{**FILES[0], "content": "print('new')"}, FILES[1]]
    services.miner.reply("POST", "/solve", {"commit_files": changed})

    collect_submission(ctx)

    stored = services.core.rows("commit-files", commit_id="commit-a")
    assert [f["data"] for f in stored] == ["print('new')", "x = 1"]


@pytest.mark.parametrize(
    "reply, expected_error",
    [
        ({"body": "boom", "status": 500}, "HTTP 500: boom"),
        ({"body": requests.Timeout()}, "Timeout occurred"),
        ({"body": requests.ConnectionError("refused")}, "refused"),
    ],
)
def test_submission_records_miner_failure(services, make_ctx, reply, expected_error):
    ctx = make_ctx()
    services.miner.reply("POST", "/solve", **reply)

    with pytest.raises(ValueError, match="commit_files list"):
        collect_submission(ctx)

    log = ctx.miner_commit.scoring_logs[0]
    assert log.miner_output is None
    assert expected_error in log.error
    assert services.core.rows("commit-files") == []


@pytest.mark.parametrize("output", [{}, {"commit_files": "x"}, {"commit_files": ["x"]}])
def test_submission_rejects_malformed_output(services, make_ctx, output):
    services.miner.reply("POST", "/solve", output)

    with pytest.raises(ValueError, match="[Cc]ommit.file"):
        collect_submission(make_ctx())

    assert services.core.rows("commit-files") == []


# MARK: 2. Validation


def test_validation_sends_files_and_stores_each_check(services, make_ctx):
    data = {
        "is_valid": True,
        "format": True,
        "prompt_injection": {"is_good": True, "reason": "Clean"},
    }
    services.internal.reply("POST", "/check/challenge/ada/", {"data": data})
    ctx = make_ctx(output=submission())

    result = validate(ctx)
    store_validation_output(ctx, result)

    assert result.is_valid is True
    [call] = services.internal.calls
    assert call.headers["X-API-KEY"] == "internal-secret"
    assert call.json == {"miner_script": FILES, "user_id": IMAGE}
    stored = services.core.rows("commit-validation-outputs", commit_id="commit-a")
    assert [(row["check_name"], row["is_valid"]) for row in stored] == [
        ("SUBMISSION", True),
        ("FORMAT", True),
        ("PROMPT-INJECTION", True),
    ]


def test_validation_stores_failed_check(services, make_ctx):
    services.internal.reply(
        "POST",
        "/check/challenge/ada/",
        {"data": {"is_valid": False, "reason": "Too long", "failed_at": "format"}},
    )
    ctx = make_ctx(output=submission())

    result = validate(ctx)
    store_validation_output(ctx, result)

    assert result.is_valid is False
    stored = services.core.rows("commit-validation-outputs")
    assert [(r["check_name"], r["is_valid"], r["reason"]) for r in stored] == [
        ("SUBMISSION", False, "Too long"),
        ("FORMAT", False, "Too long"),
    ]


def test_validation_without_files_skips_the_request(services, make_ctx):
    result = validate(make_ctx(output={"commit_files": []}))

    assert result.data == {"is_valid": False, "reason": "Missing script output"}
    assert services.internal.calls == []


@pytest.mark.parametrize(
    "reply",
    [
        {"body": requests.ConnectionError("down")},
        {"body": "<html>error</html>", "status": 502},
        {"body": {"data": ["not", "an", "object"]}},
    ],
)
def test_validation_is_invalid_when_service_breaks(services, make_ctx, reply):
    services.internal.reply("POST", "/check/challenge/ada/", **reply)

    result = validate(make_ctx(output=submission()))

    assert result.is_valid is False
    assert result.data["reason"]


def test_invalid_submission_is_scored_zero(make_ctx):
    ctx = make_ctx(output=submission())

    reject_invalid_submission(ctx)

    assert ctx.miner_commit.scoring_logs[0].score == 0.0
    assert ctx.miner_commit.scoring_logs[0].error == "Invalid submission"
    assert ctx.miner_commit.get_higest_comparison_score() == 1


# MARK: 3. Comparison


def test_comparison_runs_gate_then_references_then_baseline(services, make_ctx):
    ctx = make_ctx(output=submission(), references=[reference()])

    compare(ctx)

    assert [call.path for call in services.internal.calls] == [
        "/compare/all",
        "/compare",
        "/compare/baseline-scripts",
    ]
    for call in services.internal.calls[:2]:
        assert call.json["miner_script"] == FILES
        assert call.json["reference_script"] == REFERENCE_FILES
    # The gate and the detailed comparison share one core record.
    [stored] = services.core.rows("commit-comparisons")
    assert stored["source_commit_id"] == "commit-a"
    assert stored["target_commit_id"] == "reference-a"
    assert (stored["similarity_score"], stored["reason"]) == (0.3, "Compared")
    assert ctx.miner_commit.get_higest_comparison_score() == 0.3


def test_comparison_gate_skips_detailed_checks_on_high_similarity(services, make_ctx):
    services.internal.reply("POST", "/compare/all", similarity(0.6))
    ctx = make_ctx(output=submission(), references=[reference()])

    compare(ctx)

    assert [call.path for call in services.internal.calls] == ["/compare/all"]
    assert list(ctx.miner_commit.comparison_logs) == ["skipped"]
    assert ctx.miner_commit.get_higest_comparison_score() == 0.6
    [stored] = services.core.rows("commit-comparisons")
    assert stored["reason"] == "Initial comparison"


def test_comparison_gate_ignores_the_miners_own_commits(services, make_ctx):
    own = reference("own", miner_uid=1, miner_hotkey="hotkey-a")

    compare(make_ctx(output=submission(), references=[own, reference()]))

    assert len(services.internal.calls_to("/compare/all")) == 1


def test_comparison_stops_at_first_copied_reference(services, make_ctx):
    services.internal.reply("POST", "/compare", similarity(0.8, "Copied"))
    ctx = make_ctx(output=submission(), references=[reference("r1"), reference("r2")])

    compare(ctx)

    assert len(services.internal.calls_to("/compare")) == 1
    assert services.internal.calls_to("/compare/baseline-scripts") == []
    assert list(ctx.miner_commit.comparison_logs) == ["2_r1"]


@pytest.mark.parametrize("value, is_kept", [(0.8, False), (0.95, True)])
def test_self_comparison_counts_only_when_nearly_identical(
    services, make_ctx, value, is_kept
):
    services.internal.reply("POST", "/compare", similarity(value))
    own = reference("own", miner_uid=1, miner_hotkey="hotkey-a")
    ctx = make_ctx(output=submission(), references=[own])

    compare(ctx)

    assert ("1_own" in ctx.miner_commit.comparison_logs) is is_kept


def test_comparison_respects_reference_limit(services, make_ctx):
    ctx = make_ctx(
        output=submission(),
        references=[reference("r1"), reference("r2")],
        comparison_config={"max_unique_commits": 1},
    )

    compare(ctx)

    assert len(services.internal.calls_to("/compare")) == 1


@pytest.mark.parametrize(
    "reply, expected_reason",
    [
        ({"body": {}, "status": 404}, "No accepted submission"),
        ({"body": requests.ConnectionError("down")}, "Error: down"),
        ({"body": {"message": "Internal error"}, "status": 500}, "Error: 500"),
        ({"body": {"message": "Unauthorized"}, "status": 401}, "Error: 401"),
    ],
)
def test_comparison_without_a_result_counts_as_zero(
    services, make_ctx, reply, expected_reason
):
    services.internal.reply("POST", "/compare", **reply)
    ctx = make_ctx(output=submission(), references=[reference()])

    compare(ctx)

    [log] = ctx.miner_commit.comparison_logs["2_reference-"]
    assert log.similarity_score == 0.0
    assert expected_reason in log.reason
    [stored] = services.core.rows("commit-comparisons")
    assert stored["similarity_score"] == 0.0
    assert expected_reason in stored["reason"]


def test_comparison_survives_gate_failure(services, make_ctx):
    services.internal.reply("POST", "/compare/all", {}, status=500)
    ctx = make_ctx(output=submission(), references=[reference()])

    compare(ctx)

    assert ctx.miner_commit.get_higest_comparison_score() == 0.3


def test_baseline_results_use_one_dummy_commit_per_challenge(services, make_ctx):
    results = [
        {"target": "bot_a", "similarity_score": 0.2, "reason": "Low"},
        {"target": "bot_b", "similarity_score": 0.5, "reason": "Some"},
    ]
    services.internal.reply("POST", "/compare/baseline-scripts", {"data": results})
    ctx = make_ctx(output=submission())

    compare(ctx)
    # A new publisher has no cached ID, so it must find the commit in core.
    ctx.result_publisher = ResultPublisher(CoreApiClient(CORE_URL, "core-secret"))
    compare(ctx)

    [baseline] = services.core.rows("commits", note="baseline-dummy")
    assert baseline["miner_id"] == "baseline-neuron"
    assert baseline["state"] == "DONE"
    [stored] = services.core.rows("commit-comparisons")
    assert stored["target_commit_id"] == baseline["id"]
    assert stored["similarity_score"] == 0.5
    assert stored["meta"]["baseline_results"] == results
    assert set(ctx.miner_commit.comparison_logs) == {"baseline_bot_a", "baseline_bot_b"}


def test_comparison_summary_is_stored_on_the_result(services, make_ctx):
    ctx = make_ctx(output=submission(), references=[reference()])
    compare(ctx)

    store_comparison_summary(ctx)

    [result] = services.core.rows("commit-results", id="result-a")
    assert result["meta"] == {
        "comparisons": {
            "2_reference-": [{"similarity_score": 0.3, "reason": "Compared"}]
        }
    }


# MARK: 4. Score


def test_score_posts_submission_and_stores_results(services, make_ctx):
    ctx = make_ctx(output=submission(), similarities=[0.3])

    score(ctx)

    log = ctx.miner_commit.scoring_logs[0]
    assert log.score == 0.95
    [score_call] = services.challenge.calls_to("/score")
    assert score_call.json == submission()
    assert score_call.headers["X-Score-Key"] == "score-secret"
    [results_call] = services.challenge.calls_to("/results")
    assert results_call.headers["X-API-Key"] == "challenge-secret"
    assert log.miner_output["telemetry"] == {"clicks": 7}
    [stored] = services.core.rows("commit-outputs", commit_id="commit-a")
    assert stored["data"] == '{"detected": 3}'


@pytest.mark.parametrize("highest_similarity", [0.0, 0.7, 1.0])
def test_score_is_skipped_but_results_are_kept(services, make_ctx, highest_similarity):
    """0.0 means the comparison gave no evidence; skipping it is intentional."""
    ctx = make_ctx(output=submission(), similarities=[highest_similarity])

    score(ctx)

    assert ctx.miner_commit.scoring_logs[0].score == 0.0
    assert ctx.miner_commit.scoring_logs[0].error.startswith("Skipped scoring")
    assert services.challenge.calls_to("/score") == []
    assert len(services.core.rows("commit-outputs")) == 1


@pytest.mark.parametrize(
    "body, expected",
    [
        (1, 1.0),
        ("not json", 0.0),
        ({"score": 0.9}, 0.0),
        (None, 0.0),
        (requests.ConnectionError("down"), 0.0),
    ],
)
def test_score_handles_unusual_challenge_replies(services, make_ctx, body, expected):
    services.challenge.reply("POST", "/score", body)
    ctx = make_ctx(output=submission(), similarities=[0.3])

    score(ctx)

    assert ctx.miner_commit.scoring_logs[0].score == expected


def test_score_survives_missing_results_and_telemetry(services, make_ctx):
    services.challenge.reply("GET", "/results", {}, status=500)
    services.challenge.reply("GET", "/telemetry", {}, status=404)
    ctx = make_ctx(output=submission(), similarities=[0.3])

    score(ctx)

    log = ctx.miner_commit.scoring_logs[0]
    assert log.score == 0.95
    assert (log.miner_output["scoring_results"], log.miner_output["telemetry"]) == (
        {},
        {},
    )


# MARK: 4b. Same-score comparison


def test_same_score_stores_a_copied_commit(services, make_ctx):
    services.internal.reply("POST", "/compare/same-score", similarity(0.8, "Copied"))
    ctx = make_ctx(output=submission(), step_score=0.95, references=[reference()])

    compare_same_score(ctx)

    [call] = services.internal.calls
    assert call.json["reference_metadata"] == {"score": 0.9, "telemetry": {}}
    assert ctx.miner_commit.get_higest_comparison_score() == 0.8
    [stored] = services.core.rows("commit-comparisons")
    assert (stored["similarity_score"], stored["reason"]) == (0.8, "Copied")


def test_same_score_ignores_low_similarity(services, make_ctx):
    ctx = make_ctx(output=submission(), step_score=0.95, references=[reference()])

    compare_same_score(ctx)

    assert ctx.miner_commit.comparison_logs == {}
    assert services.core.rows("commit-comparisons") == []


@pytest.mark.parametrize(
    "step_score, reference_score",
    [(0.9, 0.9), (0.95, 0.5)],
    ids=["score not above minimum", "no reference with a similar score"],
)
def test_same_score_is_not_requested(services, make_ctx, step_score, reference_score):
    ctx = make_ctx(
        output=submission(),
        step_score=step_score,
        references=[reference(score=reference_score)],
    )

    compare_same_score(ctx)

    assert services.internal.calls == []


def test_same_score_checks_at_most_three_references(services, make_ctx):
    references = [reference(f"r{i}") for i in range(5)]
    ctx = make_ctx(output=submission(), step_score=0.95, references=references)

    compare_same_score(ctx)

    assert len(services.internal.calls) == 3


# MARK: 5. Finalization


@pytest.mark.parametrize(
    "raw_score, similarities, accepted, keeps_full_score",
    [
        (0.95, [], True, True),
        (0.9, [0.3], True, True),
        (0.89, [0.3], False, True),
        (0.95, [0.2, 0.5], True, False),
        (0.95, [0.7], True, False),
        (0.95, [0.71], False, False),
    ],
)
def test_finalize_decides_acceptance_and_score(
    make_ctx, raw_score, similarities, accepted, keeps_full_score
):
    ctx = make_ctx(output=submission(), step_score=raw_score, similarities=similarities)

    finalize(ctx)

    commit = ctx.miner_commit
    assert commit.accepted is accepted
    assert commit.penalty == (max(similarities) if similarities else None)
    assert (commit.score == raw_score) is keeps_full_score
    assert 0 <= commit.score <= raw_score


def test_finalize_needs_a_scoring_log(make_ctx):
    with pytest.raises(ValueError, match="no scoring logs"):
        finalize(make_ctx())


# MARK: Full pass


@pytest.fixture
def app(services, docker):
    """A ScoringApi with one queued commit and one accepted reference in core."""
    core = services.core
    core.add(
        "challenges",
        id="challenge-a",
        name="challenge",
        end_at=None,
        config={"spec": CHALLENGE_INFO},
    )
    core.add("neurons", id="miner-a", uid=1, hotkey_address="hotkey-a")
    core.add("neurons", id="miner-b", uid=2, hotkey_address="hotkey-b")
    core.add(
        "commits",
        id="commit-a",
        state="QUEUED",
        challenge_id="challenge-a",
        miner_id="miner-a",
        cipher_commit="cipher-a",
        plain_commit=f"key---{IMAGE}",
    )
    core.add(
        "commits",
        id="reference-a",
        state="DONE",
        challenge_id="challenge-a",
        miner_id="miner-b",
    )
    core.add(
        "commit-results",
        commit_id="reference-a",
        miner_id="miner-b",
        status="ACCEPTED",
        evaluated_score=0.9,
        penalty_score=0.1,
    )
    core.add(
        "commit-files",
        commit_id="reference-a",
        role="submission-0",
        orig_filename="main.py",
        data=REFERENCE_FILES[0]["content"],
    )

    app = scoring_app.ScoringApi.__new__(scoring_app.ScoringApi)
    app.core_api = CoreApiClient(CORE_URL, "core-secret")
    app.result_publisher = ResultPublisher(app.core_api)
    app.baseline_neuron_id = "baseline-neuron"
    return app


def stored_result(services):
    [result] = services.core.rows("commit-results", commit_id="commit-a")
    return result


def test_forward_accepts_a_good_commit(services, app):
    app.forward()

    assert services.core.commit_states("commit-a") == [
        "VALIDATING",
        "VALIDATING",
        "COMPARING",
        "SCORING",
        "DONE",
    ]
    result = stored_result(services)
    assert result["status"] == "ACCEPTED"
    assert (result["evaluated_score"], result["final_score"]) == (0.95, 0.95)
    assert result["penalty_score"] == 0.3
    assert len(services.core.rows("commit-files", commit_id="commit-a")) == 2
    assert len(services.core.rows("commit-outputs", commit_id="commit-a")) == 1
    assert len(services.core.rows("commit-validation-outputs")) == 2
    assert len(services.core.rows("commit-comparisons")) == 1


def test_forward_rejects_an_invalid_submission(services, app):
    services.internal.reply(
        "POST",
        "/check/challenge/ada/",
        {"data": {"is_valid": False, "reason": "Bad", "failed_at": "format"}},
    )

    app.forward()

    assert stored_result(services)["status"] == "REJECTED"
    assert stored_result(services)["final_score"] == 0.0
    assert services.core.commit_states("commit-a")[-1] == "DONE"
    assert services.challenge.calls == []


def test_forward_rejects_a_copied_submission(services, app):
    services.internal.reply("POST", "/compare/all", similarity(0.95))

    app.forward()

    assert stored_result(services)["status"] == "REJECTED"
    assert stored_result(services)["penalty_score"] == 0.95
    assert services.challenge.calls_to("/score") == []


def test_forward_scores_zero_when_comparison_service_fails(services, app):
    services.internal.reply(
        "POST", "/compare", {"message": "Internal error"}, status=500
    )

    app.forward()

    result = stored_result(services)
    assert result["status"] == "REJECTED"
    assert (result["final_score"], result["penalty_score"]) == (0.0, 0.0)
    assert services.challenge.calls_to("/score") == []


def test_forward_fails_the_commit_when_the_miner_breaks(services, app, docker):
    services.miner.reply("POST", "/solve", "boom", status=500)

    app.forward()

    assert stored_result(services)["status"] == "FAILED"
    assert services.core.commit_states("commit-a")[-1] == "FAILED"
    assert docker.clean_docker_resources.called


def test_forward_fails_the_commit_when_core_rejects_a_write(services, app):
    services.core.reply("POST", "/commit-outputs/", {}, status=500)

    app.forward()

    assert stored_result(services)["status"] == "FAILED"
    assert services.core.commit_states("commit-a")[-1] == "FAILED"


def test_forward_does_not_rescore_a_finished_commit(services, app):
    app.forward()
    services.core.rows("commits", id="commit-a")[0]["state"] = "QUEUED"

    app.forward()

    assert len(services.miner.calls) == 1
    assert services.core.commit_states("commit-a")[-1] == "DONE"
