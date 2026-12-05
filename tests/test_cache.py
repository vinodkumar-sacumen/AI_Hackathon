from __future__ import annotations

import os

import pytest

from code_review_engine import (
    Completion,
    ModelConfig,
    ProviderError,
    ReplyCache,
    Usage,
    cache_dir,
    complete_with_retries,
    open_cache,
)

OK = {
    "content": [{"type": "text", "text": "ok"}],
    "usage": {"input_tokens": 12, "output_tokens": 3},
}


def config(stub, *, key="test-key", model="model-x", temperature=0.0):
    return ModelConfig("anthropic", model, stub.url, key, temperature=temperature)


def call(stub, cache, usage, *, user="chunk", **settings):
    return complete_with_retries(
        config(stub, **settings), "rules", user, usage, cache=cache, sleep=lambda _: None
    )


def stored_files(directory):
    return sorted(p.name for p in directory.glob("*.json"))


def test_the_second_identical_call_is_served_from_the_cache(stub_llm, tmp_path):
    stub_llm.script((200, OK))
    cache, usage = ReplyCache(tmp_path / "cache"), Usage()

    first = call(stub_llm, cache, usage)
    second = call(stub_llm, cache, usage)

    assert first == second == Completion("ok", 12, 3)
    assert len(stub_llm.requests) == 1  # the stub was asked once
    assert (usage.calls, usage.cache_hits) == (1, 1)
    assert usage.input_tokens == 12  # the hit adds no tokens


def test_a_changed_chunk_misses_the_cache(stub_llm, tmp_path):
    stub_llm.script((200, OK), (200, OK))
    cache, usage = ReplyCache(tmp_path / "cache"), Usage()
    call(stub_llm, cache, usage, user="a = 1")
    call(stub_llm, cache, usage, user="a = 2")
    assert len(stub_llm.requests) == 2
    assert usage.cache_hits == 0


def test_a_changed_model_misses_the_cache(stub_llm, tmp_path):
    stub_llm.script((200, OK), (200, OK))
    cache, usage = ReplyCache(tmp_path / "cache"), Usage()
    call(stub_llm, cache, usage, model="model-x")
    call(stub_llm, cache, usage, model="model-y")
    assert len(stub_llm.requests) == 2


def test_the_api_key_is_neither_in_the_key_nor_in_the_file(stub_llm, tmp_path):
    secret = "sk-SECRET-VALUE-123"
    stub_llm.script((200, OK))
    cache = ReplyCache(tmp_path / "cache")
    call(stub_llm, cache, Usage(), key=secret)

    assert ReplyCache.key(config(stub_llm, key=secret), "rules", "chunk") == ReplyCache.key(
        config(stub_llm, key="other"), "rules", "chunk"
    )
    for path in (tmp_path / "cache").iterdir():
        assert secret.encode() not in path.read_bytes()


@pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX-only")
def test_the_cache_folder_is_private_to_the_user(stub_llm, tmp_path):
    stub_llm.script((200, OK))
    directory = tmp_path / "cache"
    call(stub_llm, ReplyCache(directory), Usage())

    assert directory.stat().st_mode & 0o777 == 0o700
    [entry] = directory.iterdir()
    assert entry.stat().st_mode & 0o777 == 0o600


def test_cra_cache_0_turns_the_cache_off(tmp_path):
    assert open_cache({"CRA_CACHE": "0", "XDG_CACHE_HOME": str(tmp_path)}) is None


def test_the_cache_is_on_by_default_in_the_user_cache_folder(tmp_path):
    cache = open_cache({"XDG_CACHE_HOME": str(tmp_path)})
    assert cache is not None
    assert cache.directory == tmp_path / "cra"
    assert cache_dir({"XDG_CACHE_HOME": str(tmp_path)}) == tmp_path / "cra"


def test_a_corrupt_cache_file_is_a_miss_and_is_replaced(stub_llm, tmp_path):
    stub_llm.script((200, OK), (200, OK))
    directory = tmp_path / "cache"
    cache, usage = ReplyCache(directory), Usage()
    call(stub_llm, cache, usage)
    key = ReplyCache.key(config(stub_llm), "rules", "chunk")
    (directory / f"{key}.json").write_text("{not json")

    assert call(stub_llm, cache, usage) == Completion("ok", 12, 3)
    assert len(stub_llm.requests) == 2  # the corrupt entry was not trusted
    assert cache.get(key) == Completion("ok", 12, 3)  # and has been repaired


def test_a_failed_call_is_not_cached(stub_llm, tmp_path):
    stub_llm.script((401, {"error": "bad key"}), (200, OK))
    cache, usage = ReplyCache(tmp_path / "cache"), Usage()
    with pytest.raises(ProviderError):
        call(stub_llm, cache, usage)
    assert stored_files(tmp_path / "cache") == []

    assert call(stub_llm, cache, usage) == Completion("ok", 12, 3)
    assert len(stub_llm.requests) == 2


def test_a_sampled_reply_is_never_cached(stub_llm, tmp_path):
    stub_llm.script((200, OK), (200, OK))
    cache = ReplyCache(tmp_path / "cache")
    call(stub_llm, cache, Usage(), temperature=0.7)
    call(stub_llm, cache, Usage(), temperature=0.7)
    assert len(stub_llm.requests) == 2
    assert stored_files(tmp_path / "cache") == []


def test_a_cache_that_cannot_be_written_does_not_stop_the_review(stub_llm, tmp_path):
    stub_llm.script((200, OK))
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("a file is in the way")  # mkdir will fail with OSError
    assert call(stub_llm, ReplyCache(blocker), Usage()) == Completion("ok", 12, 3)
