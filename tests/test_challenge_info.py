from src.api.utils.challenge_info import prepare_challenge_info


def test_prepare_challenge_info_expands_env(monkeypatch):
    monkeypatch.setenv("CHALLENGE_TOKEN", "loaded-secret")
    monkeypatch.setenv("EMPTY_CHALLENGE_TOKEN", "")
    challenge_info = {
        "headers": {
            "token": "Bearer ${CHALLENGE_TOKEN}",  # nosec B105
            "missing": "${MISSING_CHALLENGE_TOKEN}",
            "default": "${MISSING_CHALLENGE_TOKEN:-fallback}",
            "empty": "${EMPTY_CHALLENGE_TOKEN:-empty-fallback}",
        },
        "challenge_container_run_kwargs": {
            "environment": {"TASKS": '["one","${CHALLENGE_TOKEN}"]'}
        },
    }

    prepared = prepare_challenge_info(challenge_info)

    assert prepared["headers"] == {
        "token": "Bearer loaded-secret",  # nosec B105
        "missing": "${MISSING_CHALLENGE_TOKEN}",
        "default": "fallback",
        "empty": "empty-fallback",
    }
    assert prepared["challenge_container_run_kwargs"]["environment"]["TASKS"] == (
        '["one","loaded-secret"]'
    )
    assert challenge_info["headers"]["token"] == "Bearer ${CHALLENGE_TOKEN}"
