from backend.app.api_youtube import _create_state, _validate_state


def test_oauth_state_is_valid_for_matching_cookie():
    state = _create_state("a-client-secret-with-enough-entropy", now=1_800_000_000)
    assert _validate_state(
        "a-client-secret-with-enough-entropy",
        state,
        state,
        now=1_800_000_030,
    )


def test_oauth_state_rejects_mismatched_cookie():
    state = _create_state("a-client-secret-with-enough-entropy", now=1_800_000_000)
    assert not _validate_state(
        "a-client-secret-with-enough-entropy",
        state,
        "different-cookie-value",
        now=1_800_000_030,
    )


def test_oauth_state_expires():
    state = _create_state("a-client-secret-with-enough-entropy", now=1_800_000_000)
    assert not _validate_state(
        "a-client-secret-with-enough-entropy",
        state,
        state,
        now=1_800_000_601,
    )
