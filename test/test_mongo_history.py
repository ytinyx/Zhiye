from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from pymongo.errors import OperationFailure


@pytest.fixture
def history_store():
    source = Path(__file__).resolve().parents[1] / "src/app/clients/mongo_history_utils.py"
    spec = spec_from_file_location("isolated_mongo_history_utils", source)
    history = module_from_spec(spec)
    client = MagicMock()
    with patch("dotenv.load_dotenv"), patch("pymongo.MongoClient", return_value=client):
        spec.loader.exec_module(history)
    collection = client.__getitem__.return_value.__getitem__.return_value
    return history, collection


class HistoryCursor:
    def __init__(self, messages):
        self.messages = messages

    def sort(self, fields, direction=None):
        order = [(fields, direction)] if isinstance(fields, str) else fields
        for field, direction in reversed(order):
            self.messages.sort(key=lambda message: message[field], reverse=direction == -1)
        return self

    def limit(self, count):
        self.messages = self.messages[:count]
        return self

    def __iter__(self):
        return iter(self.messages)


@pytest.mark.parametrize(("limit", "expected_ids"), [(2, [3, 4]), (3, [2, 3, 4])])
def test_recent_history_returns_newest_limit_in_chronological_order(history_store, limit, expected_ids):
    history, collection = history_store
    rows = [
        {"_id": 4, "session_id": "chat", "ts": 3},
        {"_id": 5, "session_id": "other", "ts": 9},
        {"_id": 2, "session_id": "chat", "ts": 2},
        {"_id": 1, "session_id": "chat", "ts": 1},
        {"_id": 3, "session_id": "chat", "ts": 2},
    ]

    def find(filter_by):
        return HistoryCursor([row for row in rows if row["session_id"] == filter_by["session_id"]])

    collection.find.side_effect = find
    messages = history.get_recent_messages("chat", limit=limit)

    assert [message["_id"] for message in messages] == expected_ids


def test_recent_history_raises_in_strict_mode_when_database_read_fails(history_store):
    history, collection = history_store
    cursor = collection.find.return_value.sort.return_value.limit.return_value
    cursor.__iter__.side_effect = OperationFailure("test database is unavailable")

    with pytest.raises(OperationFailure, match="test database is unavailable"):
        history.get_recent_messages("chat", raise_on_error=True)


def test_recent_history_preserves_empty_fallback_when_database_read_fails(history_store):
    history, collection = history_store
    cursor = collection.find.return_value.sort.return_value.limit.return_value
    cursor.__iter__.side_effect = OperationFailure("test database is unavailable")

    assert history.get_recent_messages("chat") == []
