from unittest.mock import Mock

from fastapi.testclient import TestClient
from pymilvus import MilvusClient
from pymilvus.client.types import LoadState
from pymilvus.exceptions import MilvusException

from app.clients import milvus_utils
from app.query_process.api import query_service


def configured_milvus(monkeypatch):
    client = Mock(spec=MilvusClient)
    config = milvus_utils.milvus_config
    monkeypatch.setattr(config, "milvus_url", "http://127.0.0.1:19530")
    monkeypatch.setattr(config, "chunks_collection", "chunks_fixture")
    monkeypatch.setattr(config, "item_name_collection", "items_fixture")
    monkeypatch.setattr(milvus_utils, "get_milvus_client", lambda **kwargs: client)
    return client


def test_item_and_chunk_collections_load_on_cold_start(monkeypatch):
    client = configured_milvus(monkeypatch)
    client.has_collection.return_value = True
    client.get_load_state.return_value = {"state": LoadState.NotLoad}

    milvus_utils.load_query_collections()

    assert [entry.args[0] for entry in client.load_collection.call_args_list] == ["chunks_fixture", "items_fixture"]


def test_missing_or_already_loaded_collection_needs_no_load(monkeypatch):
    client = configured_milvus(monkeypatch)
    client.has_collection.side_effect = [False, True]
    client.get_load_state.return_value = {"state": LoadState.Loaded}

    milvus_utils.load_query_collections()

    client.get_load_state.assert_called_once()
    assert client.get_load_state.call_args.args == ("items_fixture",)
    client.load_collection.assert_not_called()


def test_loading_failure_does_not_skip_the_other_configured_collection(monkeypatch):
    client = configured_milvus(monkeypatch)
    client.has_collection.return_value = True
    client.get_load_state.return_value = {"state": LoadState.NotLoad}
    client.load_collection.side_effect = [MilvusException(message="collection temporarily unavailable"), None]

    milvus_utils.load_query_collections()

    assert [entry.args[0] for entry in client.load_collection.call_args_list] == ["chunks_fixture", "items_fixture"]


def test_query_service_loads_collections_before_accepting_requests(monkeypatch):
    prepare = Mock()
    monkeypatch.setattr(query_service, "load_query_collections", prepare, raising=False)

    with TestClient(query_service.app) as client:
        prepare.assert_called_once_with()
        assert client.get("/health").status_code == 200
