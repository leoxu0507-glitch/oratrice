"""Q6 API delivery behavior without model or service startup."""

from __future__ import annotations

import json
from types import SimpleNamespace
import time

import pytest
from fastapi.testclient import TestClient

from oratrice_api import create_api
from providers import ChatChunk, ChatResponse


class DeliveryFacade:
    def __init__(self, *, chat_responses=(), streams=()):
        self.chat_responses = iter(chat_responses)
        self.streams = iter(streams)

    def chat(self, **_kwargs):
        return next(self.chat_responses)

    def stream(self, **_kwargs):
        yield from next(self.streams)


def _client(facade):
    return TestClient(
        create_api(application=SimpleNamespace(facade=facade)),
        raise_server_exceptions=False,
    )


def _events(body: str):
    events = []
    for block in body.split("\n\n"):
        event = None
        data = None
        for line in block.splitlines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if event is not None:
            events.append((event, data))
    return events


def _wait_for_idle(client):
    deadline = time.monotonic() + 1
    while time.monotonic() < deadline:
        if client.get("/status").json()["state"] != "busy":
            return
        time.sleep(0.005)
    pytest.fail("chat operation did not release admission")


@pytest.mark.parametrize(
    ("content", "finish_reason", "code"),
    [
        ("", "stop", "empty_response"),
        ("", "length", "empty_truncated"),
        (" \t\n ", "stop", "empty_response"),
    ],
)
def test_chat_empty_response_is_safe_failed_and_releases_admission(
    content, finish_reason, code
):
    facade = DeliveryFacade(chat_responses=[
        ChatResponse(
            content=content,
            finish_reason=finish_reason,
            raw={"prompt": "private prompt", "reasoning": "private reasoning"},
        ),
        ChatResponse(content="recovered reply", finish_reason="stop"),
    ])
    with _client(facade) as client:
        response = client.post("/chat", json={"message": "hello"})

        assert response.status_code == 502
        error = response.json()["error"]
        assert error["code"] == code
        assert error["message"] == ("The reply reached its length limit before returning visible text."
                                    if code == "empty_truncated" else "The model returned no visible final answer.")
        assert error["request_id"]
        assert set(error) == {"code", "message", "request_id"}
        assert "private prompt" not in response.text
        assert "private reasoning" not in response.text

        status = client.get("/status").json()
        assert status["state"] == "error"
        assert status["error_code"] == "operation_failed"

        recovered = client.post("/chat", json={"message": "hello again"})
        assert recovered.status_code == 200
        assert recovered.json()["content"] == "recovered reply"
        assert client.get("/status").json()["error_code"] != "operation_failed"


@pytest.mark.parametrize(
    ("chunks", "finish_reason", "code"),
    [
        ([""], "stop", "empty_response"),
        ([""], "length", "empty_truncated"),
        ([" \t", "\n"], "stop", "empty_response"),
    ],
)
def test_stream_empty_response_ends_in_safe_error_and_recovers_admission(
    chunks, finish_reason, code
):
    empty_stream = [
        ChatChunk(
            content=part,
            finish_reason=finish_reason if index == len(chunks) - 1 else None,
            raw={"prompt": "private prompt", "reasoning": "private reasoning"},
        )
        for index, part in enumerate(chunks)
    ]
    facade = DeliveryFacade(streams=[
        empty_stream,
        [ChatChunk(content="recovered reply", finish_reason="stop")],
    ])
    with _client(facade) as client:
        response = client.post("/chat/stream", json={"message": "hello"})
        events = _events(response.text)

        assert response.status_code == 200
        assert events[0][0] == "start"
        assert [event for event, _ in events][-1] == "error"
        assert "complete" not in [event for event, _ in events]
        terminal = events[-1][1]
        assert terminal["error"] == {
            "code": code,
            "message": ("The reply reached its length limit before returning visible text."
                        if code == "empty_truncated" else "The model returned no visible final answer."),
            "request_id": events[0][1]["request_id"],
        }
        assert terminal["work_may_continue"] is False
        assert "private prompt" not in response.text
        assert "private reasoning" not in response.text

        _wait_for_idle(client)
        status = client.get("/status").json()
        assert status["state"] == "error"
        assert status["error_code"] == "operation_failed"

        recovered = client.post("/chat/stream", json={"message": "hello again"})
        recovery_events = _events(recovered.text)
        assert recovered.status_code == 200
        assert [event for event, _ in recovery_events][-1] == "complete"
        assert "recovered reply" == "".join(
            data["text"] for event, data in recovery_events if event == "delta"
        )
        assert client.get("/status").json()["error_code"] != "operation_failed"


def test_nonempty_length_replies_keep_existing_chat_and_stream_behavior():
    facade = DeliveryFacade(
        chat_responses=[ChatResponse(content="partial reply", finish_reason="length")],
        streams=[[ChatChunk(content="partial reply", finish_reason="length")]],
    )
    with _client(facade) as client:
        chat = client.post("/chat", json={"message": "hello"})
        stream = client.post("/chat/stream", json={"message": "hello"})

    assert chat.status_code == 200
    assert chat.json()["content"] == "partial reply"
    assert chat.json()["finish_reason"] == "length"
    stream_events = _events(stream.text)
    assert [event for event, _ in stream_events] == ["start", "delta", "complete"]
    assert stream_events[-1][1] == {"finish_reason": "length"}
