"""Local catalog of chat model providers and the selected default."""

from collections.abc import Callable, Iterable
from contextlib import closing
from dataclasses import asdict, dataclass, field, replace
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit
from uuid import UUID, uuid4, uuid5

from app.conf.lm_config import lm_config
from app.conf.provider_credentials import protect_api_key, unprotect_api_key


LEGACY_PROVIDER_ID = "local-env"
LEGACY_PROVIDER_NAME = "环境配置"


class CatalogError(ValueError):
    """The catalog could not apply the requested operation."""


@dataclass(frozen=True, slots=True)
class ChatProvider:
    id: str
    name: str
    base_url: str
    api_key: str = field(repr=False)
    models: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ChatModelSelection:
    id: str
    model: str
    label: str
    provider: ChatProvider | None


@dataclass(frozen=True, slots=True)
class _StoredProvider:
    id: str
    name: str
    base_url: str
    protected_api_key: str
    models: tuple[str, ...]

    def model_choices(self) -> Iterable[tuple[str, str]]:
        namespace = UUID(hex=self.id)
        for model in self.models:
            yield f"custom-{uuid5(namespace, model).hex}", model


@dataclass(frozen=True, slots=True)
class _CatalogState:
    providers: tuple[_StoredProvider, ...] = ()
    default_model: str | None = None


def _choices(state: _CatalogState) -> Iterable[tuple[str, str, str, _StoredProvider | None]]:
    for model in lm_config.available_chat_models:
        yield model, model, f"{model} · {LEGACY_PROVIDER_NAME}", None
    for provider in state.providers:
        for selection_id, model in provider.model_choices():
            yield selection_id, model, f"{model} · {provider.name}", provider


def _default_model(state: _CatalogState) -> str:
    if state.default_model is not None and any(choice[0] == state.default_model for choice in _choices(state)):
        return state.default_model
    return lm_config.default_chat_model


def _settings(state: _CatalogState) -> dict:
    legacy_url = lm_config.base_url or ""
    try:
        parts = urlsplit(legacy_url)
        # The display address can omit URL-embedded credentials and parameters.
        legacy_url = parts._replace(netloc=parts.netloc.rsplit("@", 1)[-1], query="", fragment="").geturl()
    except ValueError:
        legacy_url = ""
    providers = [{
        "id": LEGACY_PROVIDER_ID,
        "name": LEGACY_PROVIDER_NAME,
        "base_url": legacy_url,
        "has_api_key": bool(lm_config.api_key),
        "editable": False,
        "models": [{"id": model, "model": model} for model in lm_config.available_chat_models],
    }]
    providers.extend({
        "id": provider.id,
        "name": provider.name,
        "base_url": provider.base_url,
        "has_api_key": bool(provider.protected_api_key),
        "editable": True,
        "models": [{"id": selection_id, "model": model} for selection_id, model in provider.model_choices()],
    } for provider in state.providers)
    return {"providers": providers, "default_model": _default_model(state)}


class ChatModelCatalog:
    def __init__(
        self,
        path: Path,
        *,
        protect: Callable[[str], str] = protect_api_key,
        unprotect: Callable[[str], str] = unprotect_api_key,
    ):
        self._path = path
        self._protect = protect
        self._unprotect = unprotect

    @staticmethod
    def _load(connection: sqlite3.Connection) -> _CatalogState:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'chat_catalog'"
        ).fetchone()
        if not table:
            return _CatalogState()
        row = connection.execute("SELECT payload FROM chat_catalog WHERE id = 1").fetchone()
        if not row:
            return _CatalogState()
        try:
            data = json.loads(row[0])
            providers = tuple(
                _StoredProvider(
                    id=provider["id"],
                    name=provider["name"],
                    base_url=provider["base_url"],
                    protected_api_key=provider["protected_api_key"],
                    models=tuple(provider["models"]),
                )
                for provider in data["providers"]
            )
            return _CatalogState(providers, data["default_model"])
        except (KeyError, TypeError, ValueError):
            raise CatalogError("无法读取聊天模型设置。") from None

    def _read(self) -> _CatalogState:
        try:
            if not self._path.exists():
                return _CatalogState()
            with closing(sqlite3.connect(self._path)) as connection:
                return self._load(connection)
        except (OSError, sqlite3.Error):
            raise CatalogError("无法读取聊天模型设置。") from None

    def _update(self, change: Callable[[_CatalogState], _CatalogState]) -> dict:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self._path)) as connection, connection:
                # Reserve the write transaction before reading to avoid overwriting concurrent changes.
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    "CREATE TABLE IF NOT EXISTS chat_catalog "
                    "(id INTEGER PRIMARY KEY CHECK (id = 1), payload TEXT NOT NULL)"
                )
                state = change(self._load(connection))
                connection.execute(
                    "INSERT INTO chat_catalog (id, payload) VALUES (1, ?) "
                    "ON CONFLICT (id) DO UPDATE SET payload = excluded.payload",
                    (json.dumps(asdict(state), ensure_ascii=False),),
                )
        except (OSError, sqlite3.Error):
            raise CatalogError("无法保存聊天模型设置。") from None
        return _settings(state)

    def unlock_provider(self, record: _StoredProvider) -> ChatProvider:
        try:
            api_key = self._unprotect(record.protected_api_key)
        except (OSError, ValueError):
            raise CatalogError("无法读取供应商的 API Key，请重新填写。") from None
        return ChatProvider(record.id, record.name, record.base_url, api_key, record.models)

    def settings(self) -> dict:
        return _settings(self._read())

    def models_response(self) -> dict:
        state = self._read()
        choices = [
            {"id": selection_id, "model": model, "label": label}
            for selection_id, model, label, _ in _choices(state)
        ]
        response = {"models": [choice["id"] for choice in choices], "default_model": _default_model(state)}
        if state.providers:
            response["choices"] = choices
        return response

    def resolve(self, selection_id: str | None) -> ChatModelSelection | None:
        state = self._read()
        selected = _default_model(state) if selection_id is None else selection_id
        for choice_id, model, label, record in _choices(state):
            if choice_id == selected:
                provider = self.unlock_provider(record) if record is not None else None
                return ChatModelSelection(choice_id, model, label, provider)
        return None

    def get_provider_record(self, provider_id: str) -> _StoredProvider | None:
        return next((record for record in self._read().providers if record.id == provider_id), None)

    def get_provider(self, provider_id: str) -> ChatProvider | None:
        record = self.get_provider_record(provider_id)
        return self.unlock_provider(record) if record else None

    def save_provider(
        self,
        name: str,
        base_url: str,
        api_key: str,
        models: Iterable[str],
        *,
        provider_id: str | None = None,
        expected: ChatProvider | _StoredProvider | None = None,
    ) -> dict:
        name, base_url, api_key = name.strip(), base_url.strip(), api_key.strip()
        model_ids = tuple(dict.fromkeys(model for value in models if (model := value.strip())))
        if not (name and base_url and api_key and model_ids):
            raise CatalogError("请填写供应商名称、接口地址、API Key 和至少一个模型 ID。")

        try:
            protected_api_key = self._protect(api_key)
        except (OSError, ValueError):
            raise CatalogError("无法通过当前系统安全保存 API Key。") from None
        provider = _StoredProvider(provider_id or uuid4().hex, name, base_url, protected_api_key, model_ids)

        def apply_save(state: _CatalogState) -> _CatalogState:
            if provider_id is None:
                return replace(state, providers=(*state.providers, provider))

            for index, current in enumerate(state.providers):
                if current.id == provider_id:
                    snapshot = self.unlock_provider(current) if isinstance(expected, ChatProvider) else current
                    if expected is not None and snapshot != expected:
                        raise CatalogError("供应商配置已变化，请重新测试后保存。")
                    providers = list(state.providers)
                    providers[index] = provider
                    updated = replace(state, providers=tuple(providers))
                    if state.default_model is not None and _default_model(updated) != state.default_model:
                        updated = replace(updated, default_model=None)
                    return updated
            raise CatalogError("供应商已不存在，请刷新模型设置。")

        return self._update(apply_save)

    def set_default(self, selection_id: str) -> dict:
        def apply_default(state: _CatalogState) -> _CatalogState:
            if not any(choice[0] == selection_id for choice in _choices(state)):
                raise CatalogError("所选模型已不存在，请刷新模型设置。")
            return replace(state, default_model=selection_id)

        return self._update(apply_default)

    def delete_provider(self, provider_id: str) -> dict:
        def apply_delete(state: _CatalogState) -> _CatalogState:
            providers = tuple(provider for provider in state.providers if provider.id != provider_id)
            if len(providers) == len(state.providers):
                raise CatalogError("供应商不存在或无法删除，请刷新模型设置。")
            updated = replace(state, providers=providers)
            if state.default_model is not None and _default_model(updated) != state.default_model:
                return replace(updated, default_model=None)
            return updated

        return self._update(apply_delete)


chat_model_catalog = ChatModelCatalog(Path(__file__).resolve().parents[3] / ".data" / "chat-models.sqlite3")
