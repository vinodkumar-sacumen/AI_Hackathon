from __future__ import annotations

import pytest

from code_review_engine import InputError, ModelConfig, ProviderError, complete, load_config

ANTHROPIC_OK = {
    "content": [{"type": "text", "text": "ok"}],
    "usage": {"input_tokens": 12, "output_tokens": 3},
}
OPENAI_OK = {
    "choices": [{"message": {"content": "ok"}}],
    "usage": {"prompt_tokens": 10, "completion_tokens": 2},
}


def config(stub, provider, key="test-key"):
    return ModelConfig(provider, "model-x", stub.url, key)


def test_anthropic_format(stub_llm):
    stub_llm.script((200, ANTHROPIC_OK))
    result = complete(config(stub_llm, "anthropic"), "rules", "chunk")

    assert result.text == "ok"
    assert (result.input_tokens, result.output_tokens) == (12, 3)
    sent = stub_llm.requests[0]
    assert sent["path"] == "/v1/messages"
    assert sent["headers"]["x-api-key"] == "test-key"
    assert "anthropic-version" in sent["headers"]
    assert sent["body"]["system"] == "rules"  # rules go in the system field only
    assert sent["body"]["messages"] == [{"role": "user", "content": "chunk"}]
    assert sent["body"]["temperature"] == 0
    assert sent["body"]["max_tokens"] == 1024


@pytest.mark.parametrize("provider", ["openai", "openrouter", "openai-compatible"])
def test_openai_format_for_every_compatible_provider(stub_llm, provider):
    stub_llm.script((200, OPENAI_OK))
    result = complete(config(stub_llm, provider), "rules", "chunk")

    assert result.text == "ok"
    assert result.input_tokens == 10
    sent = stub_llm.requests[0]
    assert sent["path"] == "/chat/completions"
    assert sent["headers"]["authorization"] == "Bearer test-key"
    assert sent["body"]["messages"][0] == {"role": "system", "content": "rules"}
    assert sent["body"]["messages"][1] == {"role": "user", "content": "chunk"}


def test_401_is_authentication_failed_and_hides_the_key(stub_llm):
    stub_llm.script((401, {"error": "invalid key test-key"}))
    with pytest.raises(ProviderError) as err:
        complete(config(stub_llm, "anthropic"), "rules", "chunk")
    assert err.value.status == 401
    assert "authentication failed" in str(err.value)
    assert "test-key" not in str(err.value)


def test_a_key_echoed_in_an_error_body_is_masked(stub_llm):
    stub_llm.script((500, {"error": "boom test-key"}))
    with pytest.raises(ProviderError) as err:
        complete(config(stub_llm, "anthropic"), "rules", "chunk")
    assert "boom ***" in str(err.value)
    assert "test-key" not in str(err.value)


def test_non_json_reply_is_a_provider_error(stub_llm):
    stub_llm.script((200, "<html>oops</html>"))
    with pytest.raises(ProviderError, match="not JSON"):
        complete(config(stub_llm, "anthropic"), "rules", "chunk")


def test_network_failure_is_a_provider_error_without_the_key():
    cfg = ModelConfig("anthropic", "m", "http://127.0.0.1:9", "test-key")  # nothing listens
    with pytest.raises(ProviderError) as err:
        complete(cfg, "rules", "chunk")
    assert err.value.status is None
    assert "network error" in str(err.value)
    assert "test-key" not in str(err.value)


def test_missing_key_names_the_variable_not_a_value():
    with pytest.raises(InputError, match="ANTHROPIC_API_KEY"):
        load_config(env={"CRA_PROVIDER": "anthropic", "CRA_MODEL": "m"})


def test_key_is_never_in_the_repr():
    cfg = load_config(
        env={"CRA_PROVIDER": "openai", "CRA_MODEL": "m", "OPENAI_API_KEY": "sk-SECRET"}
    )
    assert "sk-SECRET" not in repr(cfg)
    assert cfg.base_url == "https://api.openai.com/v1"


def test_an_explicit_argument_beats_the_environment():
    env = {
        "CRA_PROVIDER": "anthropic",
        "CRA_MODEL": "env-model",
        "ANTHROPIC_API_KEY": "a",
        "OPENAI_API_KEY": "k",
    }
    assert load_config(env=env, provider="openai").provider == "openai"
    assert load_config(env=env, provider="openai").model == "env-model"
    assert load_config(env=env, model="flag-model").model == "flag-model"


def test_no_model_is_an_error():
    with pytest.raises(InputError, match="no model"):
        load_config(env={"CRA_PROVIDER": "openai", "OPENAI_API_KEY": "k"})


def test_unknown_provider_is_an_error():
    with pytest.raises(InputError, match="unknown provider"):
        load_config(env={}, provider="gemini")


def test_compatible_server_needs_a_base_url_but_no_key():
    with pytest.raises(InputError, match="base URL"):
        load_config(env={"CRA_PROVIDER": "openai-compatible", "CRA_MODEL": "m"})
    cfg = load_config(
        env={"CRA_PROVIDER": "openai-compatible", "CRA_MODEL": "m", "CRA_BASE_URL": "http://x/"}
    )
    assert cfg.api_key is None
    assert cfg.base_url == "http://x"
