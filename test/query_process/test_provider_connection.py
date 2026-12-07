import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import sleep

import pytest

from app.lm import provider_connection
from app.lm.provider_connection import (
    ProviderConnectionError,
    chat_provider_extra_body,
    discover_models,
    normalize_base_url,
    verify_model,
)


@pytest.fixture
def serve_provider():
    servers = []

    def start(respond):
        calls = []

        class ProviderHandler(BaseHTTPRequestHandler):
            def handle_request(self):
                raw_body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                body = json.loads(raw_body) if raw_body else None
                calls.append((self.command, self.path, self.headers.get("Authorization"), body))
                status, headers, response = respond(self.command, self.path, body)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                try:
                    for chunk in [response] if isinstance(response, bytes) else response:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                except ConnectionError:
                    pass

            do_GET = do_POST = handle_request

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), ProviderHandler)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        servers.append((server, thread))
        thread.start()
        return f"http://127.0.0.1:{server.server_port}/provider/v1", calls

    yield start
    for server, thread in reversed(servers):
        server.shutdown()
        server.server_close()
        thread.join(timeout=1)


def provider_json(data, status=200):
    return status, {"Content-Type": "application/json"}, json.dumps(data).encode()


def json_completion(content):
    return {
        "object": "chat.completion",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
    }


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        (" https://example.test/custom/V1/// ", "https://example.test/custom/V1"),
        ("https://example.test", "https://example.test"),
        ("http://localhost:11434/v1/", "http://localhost:11434/v1"),
        ("http://127.0.0.2:8000/v1", "http://127.0.0.2:8000/v1"),
        ("http://[::1]:11434/v1/", "http://[::1]:11434/v1"),
    ],
)
def test_normalize_model_url_keeps_existing_api_prefix(address, expected):
    assert normalize_base_url(address) == expected


@pytest.mark.parametrize(
    "address",
    [
        "example.test/v1",
        "ftp://example.test/v1",
        "http://example.test/v1",
        "http://localhost.example.test/v1",
        "http://192.168.1.10:8080/v1",
        "https://user:secret@example.test/v1",
        "https://@example.test/v1",
        "https://example.test/v1?key=secret",
        "https://example.test/v1?",
        "https://example.test/v1#secret",
        "https://example.test/v1#",
        "https://example.test:65536/v1",
        "https://example.test:bad/v1",
        "https://invalid^host.test/v1",
        "https://example.test/v1\n/other",
        r"https://example.test\@127.0.0.1/v1",
    ],
)
def test_normalize_model_url_rejects_invalid_addresses_without_echoing_credentials(address):
    with pytest.raises(ProviderConnectionError) as caught:
        normalize_base_url(address)

    assert caught.value.status_code == 422
    assert "secret" not in caught.value.detail


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        ("https://dashscope.aliyuncs.com/compatible-mode/v1", {"enable_thinking": False}),
        ("https://dashscope-intl.aliyuncs.com/compatible-mode/v1", {"enable_thinking": False}),
        ("https://dashscope-us.aliyuncs.com/compatible-mode/v1", {"enable_thinking": False}),
        ("https://cn-hongkong.dashscope.aliyuncs.com/compatible-mode/v1", {"enable_thinking": False}),
        ("https://llm-example.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1", {"enable_thinking": False}),
        ("https://dashscope.aliyuncs.com.example.test/v1", {}),
        ("https://example.test/v1", {}),
    ],
)
def test_nonstandard_provider_parameter_is_limited_to_official_dashscope(base_url, expected):
    assert chat_provider_extra_body(base_url) == expected


def test_model_discovery_reads_ids_from_the_exact_configured_endpoint(serve_provider):
    url, calls = serve_provider(
        lambda *_: provider_json({"object": "list", "data": [
            {"id": "z-model", "object": "model"},
            {"id": "namespace/a-model", "object": "model"},
            {"id": "z-model", "object": "model"},
        ]})
    )

    assert discover_models(f"{url}/", "test-key") == ["z-model", "namespace/a-model"]
    assert calls == [("GET", "/provider/v1/models", "Bearer test-key", None)]


def test_missing_discovery_endpoint_recommends_entering_the_model_manually(serve_provider):
    url, _ = serve_provider(lambda *_: provider_json({"error": {"message": "secret"}}, 404))

    with pytest.raises(ProviderConnectionError) as caught:
        discover_models(url, "test-key")

    assert caught.value.status_code == 422
    assert "手动" in caught.value.detail
    assert "secret" not in caught.value.detail


def test_model_discovery_rejects_a_successful_non_model_list(serve_provider):
    url, _ = serve_provider(lambda *_: provider_json({"data": [{"name": "wrong format"}]}))

    with pytest.raises(ProviderConnectionError) as caught:
        discover_models(url, "test-key")

    assert caught.value.status_code == 502


def test_model_verification_sends_bounded_json_and_sse_requests(serve_provider):
    def respond(method, path, body):
        if not body["stream"]:
            return provider_json(json_completion('{"ok":true}'))
        return 200, {"Content-Type": "text/event-stream; charset=utf-8"}, (
            b": heartbeat\r\n\r\n",
            b'data: {"object":"chat.completion.chunk","choices":[{"index":0,'
            b'"delta":{"role":"assistant","content":"OK"},"finish_reason":null}]}\r\n\r\n',
            b'data: {"object":"chat.completion.chunk","choices":[{"index":0,'
            b'"delta":{},"finish_reason":"stop"}]}\r\n\r\n',
            b"data: [DONE]\r\n\r\n",
        )

    url, calls = serve_provider(respond)

    assert verify_model(f"{url}/", "test-key", "namespace/test-model") is None
    assert len(calls) == 2
    for method, path, authorization, payload in calls:
        assert (method, path, authorization) == ("POST", "/provider/v1/chat/completions", "Bearer test-key")
        assert payload["model"] == "namespace/test-model"
        assert 0 < payload["max_tokens"] <= 512
        assert set(payload) <= {"model", "messages", "max_tokens", "stream", "response_format"}
    first_payload, second_payload = calls[0][3], calls[1][3]
    assert first_payload["stream"] is False
    assert first_payload["response_format"] == {"type": "json_object"}
    assert second_payload["stream"] is True
    assert "response_format" not in second_payload


@pytest.mark.parametrize("invalid_content", ["not json", '[{"ok":true}]', '{"ok":NaN}', None])
def test_successful_http_without_a_json_object_rejects_the_model(serve_provider, invalid_content):
    url, calls = serve_provider(lambda *_: provider_json(json_completion(invalid_content)))

    with pytest.raises(ProviderConnectionError) as caught:
        verify_model(url, "test-key", "model")

    assert caught.value.status_code == 422
    assert "JSON" in caught.value.detail
    assert len(calls) == 1


@pytest.mark.parametrize(
    "stream_body",
    [
        b"data: [DONE]\n\n",
        b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n',
        b'data: {"error":{"message":"provider secret"}}\n\n',
    ],
)
def test_stream_without_completed_text_rejects_the_model(serve_provider, stream_body):
    def respond(method, path, body):
        if body["stream"]:
            return 200, {"Content-Type": "text/event-stream"}, stream_body
        return provider_json(json_completion('{"ok":true}'))

    url, _ = serve_provider(respond)

    with pytest.raises(ProviderConnectionError) as caught:
        verify_model(url, "test-key", "model")

    assert caught.value.status_code == 422
    assert "流式" in caught.value.detail
    assert "provider secret" not in caught.value.detail


@pytest.mark.parametrize(("status", "message"), [(401, "API Key"), (403, "权限"), (429, "限流")])
def test_discovery_returns_actionable_errors_without_the_provider_body(serve_provider, status, message):
    url, _ = serve_provider(lambda *_: provider_json({"error": {"message": "provider secret"}}, status))
    with pytest.raises(ProviderConnectionError) as caught:
        discover_models(url, "another secret")
    assert caught.value.status_code == status
    assert message in caught.value.detail
    assert "secret" not in caught.value.detail


def test_provider_redirect_is_rejected_without_forwarding_the_key(serve_provider):
    target, redirected_calls = serve_provider(lambda *_: provider_json({"data": []}))
    source, _ = serve_provider(lambda *_: (302, {"Location": f"{target}/models"}, b""))

    with pytest.raises(ProviderConnectionError) as caught:
        discover_models(source, "test-key")

    assert caught.value.status_code == 502
    assert redirected_calls == []


def test_discovery_has_a_deadline_even_if_the_server_keeps_sending_data(serve_provider, monkeypatch):
    monkeypatch.setattr(provider_connection, "_DISCOVERY_TIMEOUT_SECONDS", 0.1)

    def slowly_send_data():
        for _ in range(100):
            yield b" "
            sleep(0.01)

    url, _ = serve_provider(lambda *_: (200, {"Content-Type": "application/json"}, slowly_send_data()))

    with pytest.raises(ProviderConnectionError) as caught:
        discover_models(url, "test-key")

    assert caught.value.status_code == 504
    assert "超时" in caught.value.detail


def test_discovery_has_a_response_size_limit(serve_provider):
    url, _ = serve_provider(lambda *_: provider_json({"data": [{"id": "x" * (2 * 1024 * 1024)}]}))

    with pytest.raises(ProviderConnectionError) as caught:
        discover_models(url, "test-key")

    assert caught.value.status_code == 502
    assert "过大" in caught.value.detail
