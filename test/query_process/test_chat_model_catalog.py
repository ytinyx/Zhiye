import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from app.conf.chat_model_catalog import CatalogError, ChatModelCatalog
from app.conf.lm_config import lm_config


@pytest.fixture
def open_catalog(tmp_path, monkeypatch):
    monkeypatch.setattr(lm_config, "base_url", "https://env.test/v1")
    monkeypatch.setattr(lm_config, "api_key", "env-secret")
    monkeypatch.setattr(lm_config, "llm_model", "env-default")
    monkeypatch.setattr(lm_config, "chat_models", " shared, , shared ")

    def factory():
        return ChatModelCatalog(
            tmp_path / "catalog.sqlite3",
            protect=lambda value: value[::-1],
            unprotect=lambda value: value[::-1],
        )

    return factory


def test_legacy_model_response_and_resolution_are_preserved(open_catalog):
    catalog = open_catalog()

    assert catalog.models_response() == {
        "models": ["shared", "env-default"],
        "default_model": "env-default",
    }
    assert catalog.resolve(None).model == "env-default"
    assert catalog.resolve("shared").provider is None
    assert catalog.resolve("unknown") is None
    assert catalog.settings() == {
        "providers": [{
            "id": "local-env",
            "name": "环境配置",
            "base_url": "https://env.test/v1",
            "has_api_key": True,
            "editable": False,
            "models": [{"id": "shared", "model": "shared"}, {"id": "env-default", "model": "env-default"}],
        }],
        "default_model": "env-default",
    }


def test_shared_model_names_resolve_to_the_saved_provider_after_reopening(open_catalog):
    catalog = open_catalog()
    catalog.save_provider("First", "https://first.test/v1", "first-secret", ["shared"])
    saved = catalog.save_provider("Second", "https://second.test/v1", "second-secret", ["shared"])
    first, second = saved["providers"][1:]
    first_id = first["models"][0]["id"]
    second_id = second["models"][0]["id"]

    assert len({"shared", first_id, second_id}) == 3
    assert "first-secret" not in repr(saved)
    assert "second-secret" not in repr(saved)

    catalog.set_default(second_id)
    reopened = open_catalog()
    default = reopened.resolve(None)
    first_selection = reopened.resolve(first_id)

    assert default.id == second_id
    assert default.model == first_selection.model == "shared"
    assert default.provider.base_url == "https://second.test/v1"
    assert default.provider.api_key == "second-secret"
    assert first_selection.provider.base_url == "https://first.test/v1"
    assert first_selection.provider.api_key == "first-secret"
    assert "first-secret" not in repr(first_selection)
    assert reopened.models_response() == {
        "models": ["shared", "env-default", first_id, second_id],
        "default_model": second_id,
        "choices": [
            {"id": "shared", "model": "shared", "label": "shared · 环境配置"},
            {"id": "env-default", "model": "env-default", "label": "env-default · 环境配置"},
            {"id": first_id, "model": "shared", "label": "shared · First"},
            {"id": second_id, "model": "shared", "label": "shared · Second"},
        ],
    }


def test_edit_preserves_selection_id_and_rejects_stale_validated_snapshot(open_catalog):
    catalog = open_catalog()
    saved = catalog.save_provider("First", "https://first.test/v1", "old-secret", ["shared", "retired"])
    provider = saved["providers"][1]
    saved_id, removed_id = (item["id"] for item in provider["models"])
    expected = catalog.get_provider(provider["id"])
    catalog.set_default(removed_id)

    updated = open_catalog().save_provider(
        "Renamed", "https://edited.test/v1", "new-secret", ["new", "shared", "shared"],
        provider_id=provider["id"], expected=expected,
    )

    with pytest.raises(CatalogError):
        catalog.save_provider(
            "First", "https://first.test/v1", "old-secret", ["other"],
            provider_id=provider["id"], expected=expected,
        )

    assert updated["providers"][1]["models"][1] == {"id": saved_id, "model": "shared"}
    assert len(updated["providers"][1]["models"]) == 2
    assert catalog.resolve(saved_id).provider.base_url == "https://edited.test/v1"
    assert catalog.resolve(saved_id).provider.api_key == "new-secret"
    assert catalog.resolve(removed_id) is None
    assert catalog.resolve(None).model == "env-default"
    assert open_catalog().settings() == updated


def test_delete_default_provider_falls_back_to_environment_and_rejects_unknown_default(open_catalog):
    catalog = open_catalog()
    saved = catalog.save_provider("First", "https://first.test/v1", "first-secret", ["shared"])
    provider = saved["providers"][1]
    provider_model = provider["models"][0]["id"]
    catalog.set_default(provider_model)
    catalog.delete_provider(provider["id"])

    with pytest.raises(CatalogError):
        catalog.set_default(provider_model)
    with pytest.raises(CatalogError):
        catalog.delete_provider("local-env")
    assert catalog.models_response() == {
        "models": ["shared", "env-default"],
        "default_model": "env-default",
    }
    assert catalog.get_provider(provider["id"]) is None


def test_concurrent_provider_writes_use_the_latest_catalog(open_catalog):
    both_ready = Barrier(2)

    def add(name):
        catalog = open_catalog()
        both_ready.wait(timeout=5)
        return catalog.save_provider(name, f"https://{name}.test/v1", f"{name}-secret", ["shared"])

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(add, ("first", "second")))

    assert {provider["name"] for provider in open_catalog().settings()["providers"][1:]} == {"first", "second"}


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI is unavailable")
def test_windows_store_persists_only_protected_credentials(tmp_path):
    path = tmp_path / "catalog.sqlite3"
    api_key = "sensitive-key-never-written-in-cleartext"
    saved = ChatModelCatalog(path).save_provider("Remote", "https://provider.test/v1", api_key, ["model"])
    provider_id = saved["providers"][1]["id"]

    assert api_key.encode() not in path.read_bytes()
    assert ChatModelCatalog(path).get_provider(provider_id).api_key == api_key


def test_failed_credential_protection_never_changes_the_catalog(open_catalog, tmp_path):
    original = open_catalog().save_provider("First", "https://first.test/v1", "first-secret", ["shared"])

    def failed_protection(secret):
        raise OSError(f"cannot store {secret}")

    catalog = ChatModelCatalog(tmp_path / "catalog.sqlite3", protect=failed_protection)
    with pytest.raises(CatalogError) as exc:
        catalog.save_provider("Second", "https://second.test/v1", "second-secret", ["shared"])

    assert "second-secret" not in str(exc.value)
    assert open_catalog().settings() == original
