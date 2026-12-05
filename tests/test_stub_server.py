from __future__ import annotations

import json
import urllib.error
import urllib.request


def post(url: str, payload: dict) -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "x-api-key": "test-key"},
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode()


def test_replies_in_order_and_records_requests(stub_llm):
    stub_llm.script((200, {"findings": []}), (429, {"error": "slow down"}), (200, "not json"))

    assert post(stub_llm.url + "/v1/messages", {"n": 1}) == (200, '{"findings": []}')
    assert post(stub_llm.url + "/v1/messages", {"n": 2})[0] == 429
    assert post(stub_llm.url + "/v1/messages", {"n": 3}) == (200, "not json")

    first = stub_llm.requests[0]
    assert first["path"] == "/v1/messages"
    assert first["body"] == {"n": 1}
    assert first["headers"]["x-api-key"] == "test-key"


def test_exhausted_script_fails_loudly(stub_llm):
    assert post(stub_llm.url + "/v1/chat/completions", {})[0] == 500
