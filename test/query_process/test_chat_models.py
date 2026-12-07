import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.conf.chat_model_catalog import ChatModelCatalog
from app.conf.lm_config import lm_config
from app.lm import lm_utils
from app.query_process.agent.nodes import (
    node_answer_output,
    node_item_name_confirm,
    node_rerank,
    node_search_embedding,
    node_search_embedding_hyde,
    node_web_search_mcp,
)
from app.query_process.api import query_service
from app.utils.sse_utils import get_sse_queue
from app.utils.task_utils import get_task_status


IMAGE_URL = "https://example.test/manual.png"
DOCUMENT_TEXT = "Manual reference for model selection tests"


@pytest.fixture(autouse=True)
def isolated_legacy_catalog(monkeypatch, tmp_path):
    monkeypatch.setattr(query_service, "chat_model_catalog", ChatModelCatalog(tmp_path / "models.sqlite3"))


@pytest.fixture
def chat_client(monkeypatch):
    monkeypatch.setattr(query_service, "load_query_collections", lambda: None)
    monkeypatch.setattr(lm_config, "llm_model", "model-default")
    monkeypatch.setattr(lm_config, "chat_models", " model-other, , model-other, model-broken ", raising=False)
    monkeypatch.setattr(lm_config, "api_key", "offline-test-key")
    monkeypatch.setattr(lm_config, "base_url", "https://example.test/v1")
    monkeypatch.setattr(lm_utils, "_llm_client_cache", {})
    calls = []
    saved_messages = []

    class OfflineChat:
        def __init__(self, model, model_kwargs, **kwargs):
            self.model = model
            self.json_mode = "response_format" in model_kwargs

        def invoke(self, prompt):
            if self.json_mode:
                calls.append(("rewrite", self.model))
                return SimpleNamespace(content='{"item_names": [], "rewritten_query": "Example question"}')
            if DOCUMENT_TEXT not in prompt:
                calls.append(("hyde", self.model))
                return SimpleNamespace(content="Hypothetical document")
            calls.append(("answer", self.model))
            if self.model == "model-broken":
                raise RuntimeError("provider diagnostic")
            return SimpleNamespace(content=f"Answer from {self.model}")

        def stream(self, prompt):
            assert DOCUMENT_TEXT in prompt
            calls.append(("answer-stream", self.model))
            if self.model == "model-broken":
                yield SimpleNamespace(content="Partial")
                raise RuntimeError("provider diagnostic")
            yield SimpleNamespace(content="Answer from ")
            yield SimpleNamespace(content=self.model)

    def record_message(*args, **kwargs):
        role = kwargs.get("role") if "role" in kwargs else args[1]
        text = kwargs.get("text") if "text" in kwargs else args[2]
        if not kwargs.get("message_id"):
            saved_messages.append((role, text))
        return "test-message"

    async def web_search(query):
        page = {"snippet": DOCUMENT_TEXT, "url": IMAGE_URL, "title": "Manual"}
        return SimpleNamespace(content=[SimpleNamespace(text=json.dumps({"pages": [page]}))])

    monkeypatch.setattr(lm_utils, "ChatOpenAI", OfflineChat)
    monkeypatch.setattr(node_item_name_confirm, "get_recent_messages", lambda *args, **kwargs: [])
    monkeypatch.setattr(node_item_name_confirm, "save_chat_message", record_message)
    monkeypatch.setattr(node_answer_output, "save_chat_message", record_message)
    monkeypatch.setattr(node_search_embedding, "generate_embeddings", lambda texts: {"dense": [[0.1]], "sparse": [{}]})
    monkeypatch.setattr(node_search_embedding_hyde, "step_2_search_embedding_hyde", lambda **kwargs: [])
    monkeypatch.setattr(node_rerank, "get_reranker_model", lambda: SimpleNamespace(compute_score=lambda pairs: [1.0]))
    monkeypatch.setattr(node_web_search_mcp, "MCP_URL", "https://example.test/mcp")
    monkeypatch.setattr(node_web_search_mcp, "mcp_call_streamable", web_search)

    with TestClient(query_service.app) as client:
        yield client, calls, saved_messages


def test_model_list_exposes_deduplicated_configured_models_and_default(chat_client):
    client, _, _ = chat_client
    response = client.get("/models")

    assert response.status_code == 200
    assert response.json() == {
        "default_model": "model-default",
        "models": ["model-other", "model-broken", "model-default"],
    }


def test_model_list_uses_existing_fallback_if_unconfigured(chat_client, monkeypatch):
    client, _, _ = chat_client
    monkeypatch.setattr(lm_config, "llm_model", "")
    monkeypatch.setattr(lm_config, "chat_models", "", raising=False)

    assert client.get("/models").json() == {"default_model": "qwen3-32b", "models": ["qwen3-32b"]}


def test_unknown_model_does_not_start_query(chat_client):
    client, calls, _ = chat_client
    response = client.post(
        "/query",
        json={"query": "Question", "model": "unknown", "session_id": "rejected-model", "is_stream": True},
    )

    assert response.status_code == 422
    assert calls == []
    assert get_task_status("rejected-model") == ""
    assert get_sse_queue("rejected-model") is None


@pytest.mark.parametrize("model", [None, "model-other"])
def test_nonstream_query_uses_requested_model_in_every_text_stage(chat_client, model):
    client, calls, _ = chat_client
    payload = {"query": "Question"}
    if model is not None:
        payload["model"] = model

    response = client.post("/query", json=payload)
    expected = model or "model-default"

    assert response.status_code == 200
    assert response.json()["model"] == expected
    assert response.json()["answer"] == f"Answer from {expected}"
    assert response.json()["image_urls"] == [IMAGE_URL]
    assert "切片搜索" in response.json()["done_list"]
    assert "生成答案" in response.json()["done_list"]
    assert calls == [("rewrite", expected), ("hyde", expected), ("answer", expected)]


def test_stream_query_uses_requested_model_then_returns_to_default(chat_client):
    client, calls, _ = chat_client
    started = client.post("/query", json={"query": "Question", "model": "model-other", "is_stream": True})
    assert started.status_code == 200
    assert started.json()["model"] == "model-other"

    events = client.get(f"/stream/{started.json()['session_id']}")
    assert events.status_code == 200
    assert "event: final\n" in events.text
    assert "Answer from model-other" in events.text
    assert IMAGE_URL in events.text
    assert calls == [("rewrite", "model-other"), ("hyde", "model-other"), ("answer-stream", "model-other")]

    followup = client.post("/query", json={"query": "Follow up", "session_id": started.json()["session_id"]})
    assert followup.json()["answer"] == "Answer from model-default"


def test_failed_nonstream_query_cannot_return_previous_answer(chat_client):
    client, _, _ = chat_client
    payload = {"query": "Question", "session_id": "previous-answer"}
    assert client.post("/query", json=payload).json()["answer"] == "Answer from model-default"

    response = client.post("/query", json={**payload, "model": "model-broken"})
    assert response.status_code == 502
    assert "answer" not in response.json()
    assert "provider diagnostic" not in response.text
    assert get_task_status("previous-answer") == "failed"


def test_failed_stream_reports_one_error_without_saving_partial_answer(chat_client):
    client, _, saved_messages = chat_client
    started = client.post("/query", json={"query": "Question", "model": "model-broken", "is_stream": True})
    assert started.status_code == 200
    assert started.json()["model"] == "model-broken"

    events = client.get(f"/stream/{started.json()['session_id']}")
    assert events.status_code == 200
    assert events.text.count("event: error\n") == 1
    assert "event: final\n" not in events.text
    assert "provider diagnostic" not in events.text
    assert get_task_status(started.json()["session_id"]) == "failed"
    assert all(role != "assistant" for role, _ in saved_messages)


def test_success_persists_one_user_turn_and_the_final_answer(chat_client):
    client, _, saved_messages = chat_client
    response = client.post("/query", json={"query": "Question"})

    assert response.status_code == 200
    assert saved_messages == [("user", "Question"), ("assistant", "Answer from model-default")]


def test_same_session_cannot_replace_an_active_query(chat_client, monkeypatch):
    client, _, _ = chat_client
    started = Event()
    continue_query = Event()
    invoke = lm_utils.ChatOpenAI.invoke

    def pause_selected_answer(self, prompt):
        if not self.json_mode and self.model == "model-other" and DOCUMENT_TEXT in prompt:
            started.set()
            assert continue_query.wait(timeout=5)
        return invoke(self, prompt)

    monkeypatch.setattr(lm_utils.ChatOpenAI, "invoke", pause_selected_answer)
    payload = {"query": "Question", "session_id": "busy-chat"}
    with ThreadPoolExecutor(max_workers=1) as executor:
        active = executor.submit(client.post, "/query", json={**payload, "model": "model-other"})
        try:
            assert started.wait(timeout=5)
            assert client.post("/query", json=payload).status_code == 409
            independent = client.post("/query", json={**payload, "session_id": "independent-chat"})
            assert independent.json()["answer"] == "Answer from model-default"
        finally:
            continue_query.set()
        assert active.result(timeout=5).json()["answer"] == "Answer from model-other"


def test_history_returns_503_when_the_database_read_fails(chat_client, monkeypatch):
    client, _, _ = chat_client

    def read_history(session_id, limit, *, raise_on_error=False):
        if raise_on_error:
            raise ConnectionError("database diagnostic")
        return []

    monkeypatch.setattr(query_service, "get_recent_messages", read_history)

    response = client.get("/history/example")
    assert response.status_code == 503
    assert "database diagnostic" not in response.text
