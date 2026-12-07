from base64 import b64decode, b64encode
import json

import pytest
from fastapi.testclient import TestClient

from app.conf.chat_model_catalog import ChatModelCatalog
from app.lm import lm_utils
from app.query_process.api import chat_model_settings, query_service
from app.query_process.api.query_service import app
from test.query_process.test_chat_models import chat_client
from test.query_process.test_provider_connection import json_completion, provider_json, serve_provider


RealChatOpenAI = lm_utils.ChatOpenAI
MODEL = "shared-model"


@pytest.fixture(autouse=True)
def isolated_catalog(monkeypatch, tmp_path):
    monkeypatch.setattr(query_service, "load_query_collections", lambda: None)
    catalog = ChatModelCatalog(
        tmp_path / "models.sqlite3",
        protect=lambda key: b64encode(key.encode()).decode(),
        unprotect=lambda key: b64decode(key).decode(),
    )
    monkeypatch.setattr(query_service, "chat_model_catalog", catalog)
    monkeypatch.setattr(chat_model_settings, "chat_model_catalog", catalog)
    return catalog


def local_client():
    return TestClient(app, base_url="http://127.0.0.1:8001", client=("127.0.0.1", 51800))


def test_model_settings_are_available_to_the_local_workbench():
    with local_client() as client:
        response = client.get("/settings/models")

    assert response.status_code == 200
    assert response.json()["providers"][0]["id"] == "local-env"


def test_model_settings_reject_a_different_origin():
    with local_client() as client:
        response = client.get("/settings/models", headers={"Origin": "https://example.test"})

    assert response.status_code == 403


def provider_response(label):
    def respond(method, path, payload):
        if method == "GET" and path.endswith("/models"):
            return provider_json({"data": [{"id": MODEL}]})

        if payload.get("stream"):
            chunk = {
                "id": "local-stream",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": payload["model"],
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": label}, "finish_reason": "stop"}],
            }
            body = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()
            return 200, {"Content-Type": "text/event-stream"}, body

        content = (
            json.dumps({"ok": True, "item_names": [], "rewritten_query": "Question"})
            if payload.get("response_format") else label
        )
        data = json_completion(content)
        data.update(id="local-reply", created=1, model=payload["model"])
        return provider_json(data)

    return respond


def add_provider(client, name, base_url, api_key):
    response = client.post("/settings/models/providers", json={
        "name": name, "base_url": base_url, "api_key": api_key, "models": [MODEL],
    })
    assert response.status_code == 200, response.text
    assert api_key not in response.text
    return response.json()["providers"][-1]


def test_two_providers_route_the_same_model_id_to_the_selected_connection(chat_client, monkeypatch, serve_provider):
    # Chat storage and retrieval use the isolated chat fixture. The SDK makes real HTTP requests to both endpoints.
    monkeypatch.setattr(lm_utils, "ChatOpenAI", RealChatOpenAI)
    first_url, first_calls = serve_provider(provider_response("First provider answer"))
    second_url, second_calls = serve_provider(provider_response("Second provider answer"))

    with local_client() as client:
        discovered = client.post("/settings/models/discover", json={"base_url": first_url, "api_key": "provider-key-one"})
        assert discovered.json() == {"models": [MODEL]}
        first = add_provider(client, "First", first_url, "provider-key-one")
        second = add_provider(client, "Second", second_url, "provider-key-two")
        first_id = first["models"][0]["id"]
        second_id = second["models"][0]["id"]
        assert first_id != second_id
        assert {first_id, second_id} <= set(client.get("/models").json()["models"])
        default = client.put("/settings/models/default", json={"model": second_id})
        assert default.json()["default_model"] == second_id
        assert client.get("/models").json()["default_model"] == second_id
        first_calls.clear()
        second_calls.clear()

        blocked = client.post("/query", json={"query": "Blocked cross-origin request"}, headers={"Origin": "https://example.test"})
        assert blocked.status_code == 403
        assert not second_calls

        response = client.post("/query", json={"query": "Use first", "session_id": "settings-routing", "model": first_id})
        assert response.status_code == 200, response.text
        assert response.json()["answer"] == "First provider answer"
        assert response.json()["model_label"] == f"{MODEL} · First"

        response = client.post("/query", json={"query": "Use default", "session_id": "settings-routing", "is_stream": True})
        assert response.status_code == 200, response.text
        assert response.json()["model_label"] == f"{MODEL} · Second"
        events = client.get("/stream/settings-routing").text
        assert "event: final" in events and "Second provider answer" in events

    assert len(first_calls) == len(second_calls) == 3
    for calls, key in [(first_calls, "provider-key-one"), (second_calls, "provider-key-two")]:
        assert all(call[2] == f"Bearer {key}" and call[3]["model"] == MODEL for call in calls)
        assert any(call[3].get("response_format") for call in calls)


def test_failed_validation_does_not_save_and_edited_address_requires_a_key(serve_provider):
    base_url, _ = serve_provider(provider_response("OK"))
    reject_url, reject_calls = serve_provider(lambda *args: provider_json({"error": "bad-key"}, status=403))

    with local_client() as client:
        provider = add_provider(client, "First", base_url, "provider-key-one")
        changed = client.post("/settings/models/discover", json={"id": provider["id"], "base_url": reject_url})
        assert changed.status_code == 422
        assert not reject_calls

        rejected = client.post("/settings/models/providers", json={
            "name": "Rejected", "base_url": reject_url, "api_key": "bad-key", "models": [MODEL],
        })
        assert rejected.status_code == 403
        assert "bad-key" not in rejected.text
        assert [entry["id"] for entry in client.get("/settings/models").json()["providers"]] == ["local-env", provider["id"]]


def test_resaving_a_provider_revalidates_models_even_when_the_key_is_unchanged(serve_provider):
    valid_response = provider_response("OK")
    reject = False

    def respond(*args):
        return provider_json({"error": "revoked"}, status=403) if reject else valid_response(*args)

    base_url, _ = serve_provider(respond)
    with local_client() as client:
        provider = add_provider(client, "Before", base_url, "provider-key-one")
        reject = True
        result = client.post("/settings/models/providers", json={
            "id": provider["id"], "name": "After", "base_url": base_url, "models": [MODEL],
        })
        assert result.status_code == 403
        assert client.get("/settings/models").json()["providers"][-1]["name"] == "Before"


def test_can_enter_a_replacement_key_when_the_previous_windows_key_cannot_be_opened(
    isolated_catalog, monkeypatch, serve_provider,
):
    def unprotect(value):
        decoded = b64decode(value).decode()
        if decoded == "provider-key-one":
            raise OSError("protected by previous account")
        return decoded

    base_url, _ = serve_provider(provider_response("OK"))
    with local_client() as client:
        provider = add_provider(client, "Original", base_url, "provider-key-one")
        monkeypatch.setattr(isolated_catalog, "_unprotect", unprotect)
        default_model = provider["models"][0]["id"]
        assert client.put("/settings/models/default", json={"model": default_model}).status_code == 200
        result = client.post("/settings/models/providers", json={
            "id": provider["id"], "name": "Updated", "base_url": base_url,
            "api_key": "provider-key-two", "models": [MODEL],
        })
        assert result.status_code == 200, result.text
        assert result.json()["default_model"] == default_model
        assert isolated_catalog.resolve(None).provider.api_key == "provider-key-two"
