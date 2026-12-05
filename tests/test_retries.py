from __future__ import annotations

import pytest

from code_review_engine import (
    Completion,
    ModelConfig,
    ProviderError,
    Usage,
    complete_with_retries,
    retry_delay,
)

OK = {
    "content": [{"type": "text", "text": "ok"}],
    "usage": {"input_tokens": 12, "output_tokens": 3},
}


def config(stub):
    return ModelConfig("anthropic", "model-x", stub.url, "test-key")


def run(stub, usage, waits, *, jitter=0.0):
    """Call with a recorded sleep instead of a real one, so the tests run instantly."""
    return complete_with_retries(
        config(stub), "rules", "chunk", usage, sleep=waits.append, jitter=lambda: jitter
    )


def test_a_rate_limit_is_retried_once_then_succeeds(stub_llm):
    stub_llm.script((429, {"error": "slow down"}), (200, OK))
    usage, waits = Usage(), []
    result = run(stub_llm, usage, waits)

    assert result == Completion("ok", 12, 3)
    assert waits == [1.0]
    assert len(stub_llm.requests) == 2
    assert (usage.calls, usage.retries, usage.failures) == (1, 1, 0)


def test_retry_after_from_the_server_is_the_minimum_wait(stub_llm):
    stub_llm.script((429, {"error": "slow"}, {"Retry-After": "7"}), (200, OK))
    waits = []
    run(stub_llm, Usage(), waits)
    assert waits == [7.0]  # longer than the 1 s backoff, so the server's value wins


def test_an_auth_failure_is_not_retried(stub_llm):
    stub_llm.script((401, {"error": "bad key"}))
    usage, waits = Usage(), []
    with pytest.raises(ProviderError) as err:
        run(stub_llm, usage, waits)
    assert err.value.status == 401
    assert len(stub_llm.requests) == 1
    assert waits == []
    assert (usage.retries, usage.failures) == (0, 1)


def test_a_non_json_reply_is_not_retried(stub_llm):
    stub_llm.script((200, "<html>oops</html>"))
    waits = []
    with pytest.raises(ProviderError, match="not JSON"):
        run(stub_llm, Usage(), waits)
    assert len(stub_llm.requests) == 1
    assert waits == []


def test_a_persistent_server_error_gives_up_after_four_attempts(stub_llm):
    stub_llm.script(*[(500, {"error": "boom"})] * 4)
    usage, waits = Usage(), []
    with pytest.raises(ProviderError) as err:
        run(stub_llm, usage, waits)
    assert err.value.status == 500
    assert len(stub_llm.requests) == 4  # MAX_ATTEMPTS
    assert usage.retries == 3
    assert usage.failures == 1


def test_backoff_waits_one_two_four_seconds(stub_llm):
    stub_llm.script(*[(503, {"error": "busy"})] * 4)
    waits = []
    with pytest.raises(ProviderError):
        run(stub_llm, Usage(), waits)
    assert waits == [1.0, 2.0, 4.0]


def test_a_network_failure_is_retried():
    cfg = ModelConfig("anthropic", "m", "http://127.0.0.1:9", "test-key")  # nothing listens
    usage, waits = Usage(), []
    with pytest.raises(ProviderError) as err:
        complete_with_retries(
            cfg, "rules", "chunk", usage, attempts=2, sleep=waits.append, jitter=lambda: 0.0
        )
    assert err.value.status is None
    assert "test-key" not in str(err.value)
    assert waits == [1.0]
    assert (usage.retries, usage.failures) == (1, 1)


def test_jitter_is_added_to_the_wait(stub_llm):
    stub_llm.script((500, {"error": "boom"}), (200, OK))
    waits = []
    run(stub_llm, Usage(), waits, jitter=0.25)
    assert waits == [1.25]


def test_retry_delay_is_capped_at_thirty_seconds():
    assert retry_delay(10, None, 0.0) == 30.0
    assert retry_delay(1, 999, 0.0) == 30.0


def test_retry_after_raises_the_wait_but_never_lowers_it():
    assert retry_delay(1, 10.0, 0.0) == 10.0
    assert retry_delay(3, 1.0, 0.0) == 4.0  # backoff already longer than Retry-After


def test_usage_adds_up_across_calls(stub_llm):
    stub_llm.script((200, OK), (200, OK))
    usage, waits = Usage(), []
    run(stub_llm, usage, waits)
    run(stub_llm, usage, waits)
    assert (usage.calls, usage.input_tokens, usage.output_tokens) == (2, 24, 6)
    assert (usage.retries, usage.failures) == (0, 0)
