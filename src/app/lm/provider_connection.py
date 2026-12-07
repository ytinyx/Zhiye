"""Model discovery and compatibility checks for OpenAI-style providers."""

import asyncio
import ipaddress
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import urlsplit, urlunsplit

import httpx


_DISCOVERY_TIMEOUT_SECONDS = 10
_VERIFICATION_TIMEOUT_SECONDS = 30
_MAX_MODEL_LIST_BYTES = 1024 * 1024
_MAX_CHAT_RESPONSE_BYTES = 128 * 1024
_SSE_EVENT_END = re.compile(rb"(?:\r\n|\r(?!\n)|\n){2}")
_DASHSCOPE_HOSTS = {
    "dashscope.aliyuncs.com",
    "dashscope-intl.aliyuncs.com",
    "dashscope-us.aliyuncs.com",
    "cn-hongkong.dashscope.aliyuncs.com",
}
_STATUS_ERRORS = {
    401: "供应商未接受此 API Key，请检查密钥是否正确或已过期。",
    403: "此 API Key 没有访问该接口或模型的权限。",
    429: "供应商当前限流或额度不足，请检查额度后重试。",
}
_DISCOVERY_FORMAT_ERROR = "供应商返回的模型列表格式无效，可手动填写模型 ID。"
_JSON_MODE_ERROR = "模型未通过 JSON 输出验证，请选择支持 JSON 模式的聊天模型。"
_STREAM_MODE_ERROR = "模型未通过流式输出验证，请选择支持流式回答的聊天模型。"


class ProviderConnectionError(ValueError):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def normalize_base_url(base_url: str) -> str:
    candidate = base_url.strip()
    invalid_url = "请输入完整的 API 地址，地址中不能包含账号、密码、查询参数或片段。"
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in candidate):
        raise ProviderConnectionError(422, invalid_url)
    if any(char in candidate for char in "\\?#"):
        raise ProviderConnectionError(422, invalid_url)

    try:
        address = urlsplit(candidate)
        encoded_host = httpx.URL(candidate).host
        if (
            address.scheme not in {"http", "https"}
            or not address.hostname
            or "@" in address.netloc
            or "%" in encoded_host
            or address.netloc.endswith(":")
            or address.port == 0
        ):
            raise ValueError
    except (ValueError, httpx.InvalidURL):
        raise ProviderConnectionError(422, invalid_url) from None

    if address.scheme == "http" and not _is_loopback(encoded_host):
        raise ProviderConnectionError(422, "远程供应商的 API 地址必须使用 HTTPS。")
    return urlunsplit(address._replace(path=address.path.rstrip("/")))


def _is_loopback(hostname: str) -> bool:
    if hostname in {"localhost", "localhost."}:
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def chat_provider_extra_body(base_url: str) -> dict[str, bool]:
    hostname = (urlsplit(base_url).hostname or "").removesuffix(".")
    if hostname in _DASHSCOPE_HOSTS or hostname.endswith(".maas.aliyuncs.com"):
        return {"enable_thinking": False}
    return {}


def discover_models(base_url: str, api_key: str) -> list[str]:
    """Return model IDs in the order returned by the configured endpoint."""
    return asyncio.run(_discover_models(normalize_base_url(base_url), api_key))


def verify_model(base_url: str, api_key: str, model: str) -> None:
    """Check JSON-mode and streaming responses using two short synthetic prompts."""
    asyncio.run(_verify_model(normalize_base_url(base_url), api_key, model))


@asynccontextmanager
async def _provider_client(api_key: str, deadline: float) -> AsyncIterator[httpx.AsyncClient]:
    api_key = api_key.strip()
    headers = {"Accept-Encoding": "identity"}
    if api_key:
        if any(not 32 <= ord(char) <= 126 for char in api_key):
            raise ProviderConnectionError(422, "API Key 包含无效字符，请重新输入。")
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        async with asyncio.timeout(deadline), httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(deadline, connect=min(deadline, 5)),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            yield client
    except (TimeoutError, httpx.TimeoutException):
        raise ProviderConnectionError(504, "连接供应商超时，请检查网络后重试。") from None
    except httpx.HTTPError:
        raise ProviderConnectionError(502, "无法连接到供应商，请检查网络或 API 地址。") from None


async def _discover_models(base_url: str, api_key: str) -> list[str]:
    async with _provider_client(api_key, _DISCOVERY_TIMEOUT_SECONDS) as client:
        async with client.stream("GET", f"{base_url}/models") as response:
            _check_status(response, "供应商未开放模型列表接口，可手动填写模型 ID。")
            result = await _read_json(response, _MAX_MODEL_LIST_BYTES, _DISCOVERY_FORMAT_ERROR, 502)

    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, list):
        raise ProviderConnectionError(502, _DISCOVERY_FORMAT_ERROR)
    models = {
        model["id"]: None
        for model in data
        if isinstance(model, dict) and isinstance(model.get("id"), str) and model["id"].strip()
    }
    if data and not models:
        raise ProviderConnectionError(502, _DISCOVERY_FORMAT_ERROR)
    return list(models)


async def _verify_model(base_url: str, api_key: str, model: str) -> None:
    endpoint = f"{base_url}/chat/completions"
    payload = {"model": model, **chat_provider_extra_body(base_url)}
    if (urlsplit(base_url).hostname or "").removesuffix(".") == "api.openai.com":
        payload["max_completion_tokens"] = 512
    else:
        payload["max_tokens"] = 128

    async with _provider_client(api_key, _VERIFICATION_TIMEOUT_SECONDS) as client:
        json_payload = {
            **payload,
            "messages": [{"role": "user", "content": 'Return only the JSON object {"ok":true}.'}],
            "response_format": {"type": "json_object"},
            "stream": False,
        }
        async with client.stream("POST", endpoint, json=json_payload) as response:
            _check_status(response, _JSON_MODE_ERROR, checking_model=True)
            result = await _read_json(response, _MAX_CHAT_RESPONSE_BYTES, _JSON_MODE_ERROR, 422)
            _verify_json_content(result)

        stream_payload = {
            **payload,
            "messages": [{"role": "user", "content": "Reply with the single word OK."}],
            "stream": True,
        }
        async with client.stream("POST", endpoint, json=stream_payload) as response:
            _check_status(response, _STREAM_MODE_ERROR, checking_model=True)
            await _verify_stream_content(response)


def _check_status(response: httpx.Response, unsupported: str, *, checking_model: bool = False) -> None:
    status = response.status_code
    if response.is_success:
        return
    if status in _STATUS_ERRORS:
        raise ProviderConnectionError(status, _STATUS_ERRORS[status])
    if response.is_redirect:
        raise ProviderConnectionError(502, "供应商要求跳转，请填写可直接访问的 API 地址。")
    if status == 404 and checking_model:
        raise ProviderConnectionError(422, "供应商找不到模型或聊天接口，请检查模型 ID 和 API 地址。")
    if status in {400, 404, 405, 415, 422, 501}:
        raise ProviderConnectionError(422, unsupported)
    raise ProviderConnectionError(502, "供应商暂时无法处理请求，请检查 API 地址和账户状态。")


async def _bounded_body(response: httpx.Response, max_bytes: int) -> AsyncIterator[bytes]:
    size = 0
    async for chunk in response.aiter_raw():
        size += len(chunk)
        if size > max_bytes:
            raise ProviderConnectionError(502, "供应商的测试响应过大。")
        yield chunk


async def _read_json(response: httpx.Response, limit: int, detail: str, status_code: int):
    body = bytearray()
    async for chunk in _bounded_body(response, limit):
        body.extend(chunk)
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise ProviderConnectionError(status_code, detail) from None


def _first_choice(result: object) -> dict:
    if not isinstance(result, dict) or result.get("error"):
        return {}
    choices = result.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return {}
    return choices[0]


def _reject_non_json_constant(_value: str) -> None:
    raise ValueError


def _verify_json_content(result: object) -> None:
    message = _first_choice(result).get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        try:
            if isinstance(json.loads(content, parse_constant=_reject_non_json_constant), dict):
                return
        except (ValueError, RecursionError):
            pass
    raise ProviderConnectionError(422, _JSON_MODE_ERROR)


async def _sse_payloads(response: httpx.Response) -> AsyncIterator[bytes]:
    pending = b""
    async for chunk in _bounded_body(response, _MAX_CHAT_RESPONSE_BYTES):
        pending += chunk
        while match := _SSE_EVENT_END.search(pending):
            event = pending[:match.start()].removeprefix(b"\xef\xbb\xbf")
            pending = pending[match.end():]
            data = b"\n".join(
                line[5:].removeprefix(b" ") for line in event.splitlines() if line.startswith(b"data:")
            )
            if data:
                yield data


async def _verify_stream_content(response: httpx.Response) -> None:
    content_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
    if content_type != "text/event-stream":
        raise ProviderConnectionError(422, _STREAM_MODE_ERROR)
    has_text = False
    finished = False
    async for data in _sse_payloads(response):
        if data.strip() == b"[DONE]":
            finished = True
            break
        try:
            result = json.loads(data)
        except (ValueError, RecursionError):
            raise ProviderConnectionError(422, _STREAM_MODE_ERROR) from None
        if not isinstance(result, dict) or result.get("error"):
            raise ProviderConnectionError(422, _STREAM_MODE_ERROR)
        choice = _first_choice(result)
        delta = choice.get("delta")
        text = delta.get("content") if isinstance(delta, dict) else None
        has_text = has_text or (isinstance(text, str) and bool(text.strip()))
        finished = finished or choice.get("finish_reason") == "stop"
    if not (has_text and finished):
        raise ProviderConnectionError(422, _STREAM_MODE_ERROR)
