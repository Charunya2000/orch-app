import asyncio
import importlib
import io
import json
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pytz import utc

from app.case360_ import chatlogger


@pytest.fixture(autouse=True)
def reset_singletons():
    yield


@pytest.fixture
def collection(monkeypatch):
    collection = MagicMock()
    monkeypatch.setattr(chatlogger, "_get_epds_collection", lambda: collection)
    return collection


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(chatlogger.chat_logger_router, prefix="/api/case360")
    with TestClient(app) as client:
        yield client


@pytest.fixture
def documents():
    return [{
        "user_id": "TEST01", "user_name": "Test User", "smart_note_id": "note-1",
        "exchange_subscriber_id": "00123", "policy_id": "00456", "exchange": "CA",
        "last_activity_date": "2026-10-22",
        "interactions": [
            {"date": "2026-10-19", "intent": "finance", "coverage_year": [2025], "status": "COMPLETE"},
            {"date": "2026-10-20", "intent": "finance", "coverage_year": [2026], "status": "COMPLETE"},
            {"date": "2026-10-20", "intent": "finance", "coverage_year": [2026], "status": "COMPLETE"},
            {"date": "2026-10-20", "intent": "compare", "coverage_year": [2026], "status": "ERROR"},
            {"date": "2026-10-21", "intent": "demographics", "coverage_year": [2026], "status": "COMPLETE"},
        ],
    }]


def test_logger_uses_separate_collection_and_indexes(monkeypatch):
    mongo_client = MagicMock()
    monkeypatch.setattr(chatlogger, "_epds_collection", None)
    monkeypatch.setattr(chatlogger, "_client", mongo_client)
    bootstrap = Mock()
    monkeypatch.setattr(chatlogger, "_get_collection", bootstrap)
    collection = chatlogger._get_epds_collection()
    assert collection is mongo_client["case360_chat_logs"]["epds_chat_history"]
    assert chatlogger._get_epds_collection() is collection
    bootstrap.assert_called_once()
    assert collection.create_index.call_args_list[0].kwargs == {"unique": True}


@pytest.mark.parametrize("status", ["COMPLETE", "ERROR"])
def test_logger_appends_atomically_in_pacific_time(collection, monkeypatch, status):
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2026, 10, 21, 1, 0, tzinfo=utc).astimezone(tz)

    monkeypatch.setattr(chatlogger, "datetime", FrozenDatetime)
    assert chatlogger.log_epds_chat_entry(
        user_id="TEST01", user_name=" Test User ", smart_note_id="note-1", session_id="session-1",
        smart_note_create_dt="2026-10-19", exchange_subscriber_id="00123", policy_id="00456",
        exchange="CA", coverage_year=[2026], intent="finance", query_text="Financial details",
        background_id="job-1", status=status,
    )
    identity, update = collection.update_one.call_args.args
    assert identity == {"user_id": "TEST01", "smart_note_id": "note-1",
                        "exchange_subscriber_id": "00123", "policy_id": "00456", "exchange": "CA"}
    assert collection.update_one.call_args.kwargs == {"upsert": True}
    assert update["$set"]["user_name"] == "Test User"
    interaction = update["$push"]["interactions"]
    assert interaction["date"] == "2026-10-20"
    assert interaction["timestamp"].endswith("-07:00")
    assert interaction["status"] == status
    assert "response" not in interaction


def test_logger_contains_database_failure(collection):
    collection.update_one.side_effect = RuntimeError("Database unavailable")
    assert not chatlogger.log_epds_chat_entry(
        user_id="TEST01", user_name="", smart_note_id="note-1", session_id="session-1",
        smart_note_create_dt="2026-10-20", exchange_subscriber_id="00123", policy_id="00456",
        exchange="CA", coverage_year=[], intent="finance", query_text="Details", background_id="job-1",
    )


def test_json_report_filters_interaction_dates_and_counts(client, collection, documents):
    collection.find.return_value = documents
    response = client.get("/api/case360/epds/chat/daily-report/no-export?date=2026-10-20")
    assert response.status_code == 200
    report = response.json()
    assert report["status"] == "success"
    assert report["total_records"] == 2
    assert {row["category"]: row["query_count"] for row in report["data"]} == {"error": 1, "finance": 2}
    assert all(row["activity_date"] == "2026-10-20" for row in report["data"])
    assert all(row["coverage_year"] == "2026" for row in report["data"])
    query = collection.find.call_args.args[0]
    assert query == {"interactions": {"$elemMatch": {"date": {"$gte": "2026-10-20", "$lte": "2026-10-20"}}}}


@pytest.mark.parametrize("params,expected_dates", [
    ("from_date=2026-10-20&to_date=2026-10-21", {"2026-10-20", "2026-10-21"}),
    ("from_date=2026-10-21", {"2026-10-21"}),
    ("to_date=2026-10-19", {"2026-10-19"}),
])
def test_report_supports_inclusive_and_open_ranges(client, collection, documents, params, expected_dates):
    collection.find.return_value = documents
    data = client.get(f"/api/case360/epds/chat/daily-report/no-export?{params}").json()["data"]
    assert {row["activity_date"] for row in data} == expected_dates


@pytest.mark.parametrize("endpoint", ["daily-report", "daily-report/no-export"])
@pytest.mark.parametrize("params", [
    "", "date=2026-10-20&from_date=2026-10-19", "date=2026-02-30",
    "from_date=2026-10-21&to_date=2026-10-20",
])
def test_invalid_dates_do_not_query_mongo(client, collection, endpoint, params):
    response = client.get(f"/api/case360/epds/chat/{endpoint}?{params}")
    assert response.json()["status"] == "error"
    collection.find.assert_not_called()


def test_empty_reports_and_database_errors(client, collection):
    collection.find.return_value = []
    assert client.get("/api/case360/epds/chat/daily-report/no-export?date=2026-10-20").json()["data"] == []
    assert client.get("/api/case360/epds/chat/daily-report?date=2026-10-20").json()["status"] == "error"
    collection.find.side_effect = RuntimeError("Database unavailable")
    assert client.get("/api/case360/epds/chat/daily-report/no-export?date=2026-10-20").json()["status"] == "error"
    assert client.get("/api/case360/epds/chat/daily-report?date=2026-10-20").json()["status"] == "error"


def test_excel_report_preserves_identifiers_and_disables_formulas(client, collection, documents):
    documents[0]["user_name"] = "=1+1"
    collection.find.return_value = documents
    response = client.get("/api/case360/epds/chat/daily-report?date=2026-10-20")
    assert response.status_code == 200
    assert "epds_daily_report_2026-10-20.xlsx" in response.headers["content-disposition"]
    sheet = load_workbook(io.BytesIO(response.content)).active
    assert [cell.value for cell in sheet[1]] == [
        "NUID", "User Name", "Exchange Subscriber ID", "Policy ID", "Exchange",
        "Coverage Year", "Category", "Query Count", "Activity Date",
    ]
    assert sheet["B2"].value == "=1+1"
    assert sheet["B2"].data_type == "s"
    assert sheet["C2"].value == "00123"
    assert sheet["D2"].value == "00456"
    assert sheet.max_row == 3


@pytest.mark.parametrize("identifiers,expected", [
    ("exchange_subscriber_id=00123", {"exchange_subscriber_id": "00123"}),
    ("policy_id=00456", {"policy_id": "00456"}),
    ("exchange_subscriber_id=00123&policy_id=00456&exchange=CA",
     {"exchange_subscriber_id": "00123", "policy_id": "00456", "exchange": "CA"}),
])
def test_activity_search_uses_all_identifiers_and_filters_interactions(client, collection, documents, identifiers, expected):
    collection.find.return_value = documents
    response = client.get(
        f"/api/case360/epds/chat/activity?user_id=test01&{identifiers}&from_date=2026-10-20&to_date=2026-10-20"
    )
    assert response.status_code == 200
    assert response.json()["total_records"] == 3
    assert all(row["status"] in ("COMPLETE", "ERROR") for row in response.json()["data"])
    query = collection.find.call_args.args[0]
    assert query["user_id"].fullmatch("test01")
    assert not query["user_id"].fullmatch("test010")
    assert {key: value for key, value in query.items() if key != "user_id"} == {
        **expected,
        "interactions": {"$elemMatch": {"date": {"$gte": "2026-10-20", "$lte": "2026-10-20"}}},
    }


@pytest.mark.parametrize("params", [
    "user_id=TEST01", "exchange_subscriber_id=00123",
    "user_id=TEST01&policy_id=00456&from_date=2026-02-30",
    "user_id=TEST01&policy_id=00456&from_date=2026-10-21&to_date=2026-10-20",
])
def test_activity_rejects_invalid_filters(client, collection, params):
    assert client.get(f"/api/case360/epds/chat/activity?{params}").status_code in (400, 422)
    collection.find.assert_not_called()


def test_activity_export_preserves_text_and_supports_optional_dates(client, collection, documents):
    documents[0]["interactions"][0]["query_text"] = "=1+1"
    collection.find.return_value = documents
    response = client.get("/api/case360/epds/chat/activity?user_id=TEST01&policy_id=00456&export=true")
    assert response.status_code == 200
    query = collection.find.call_args.args[0]
    assert query["user_id"].fullmatch("TEST01")
    assert {key: value for key, value in query.items() if key != "user_id"} == {"policy_id": "00456"}
    sheet = load_workbook(io.BytesIO(response.content)).active
    assert sheet.max_row == 6
    assert sheet["I2"].value == "=1+1"
    assert sheet["I2"].data_type == "s"
    assert sheet["D2"].value == "00123"


def test_activity_database_failure_is_not_a_success(client, collection):
    collection.find.side_effect = RuntimeError("Database unavailable")
    assert client.get("/api/case360/epds/chat/activity?user_id=TEST01&policy_id=00456").status_code == 500


def test_activity_open_range_excludes_undated_interactions(client, collection, documents):
    documents[0]["interactions"].append({"query_text": "Undated"})
    collection.find.return_value = documents
    response = client.get("/api/case360/epds/chat/activity?user_id=TEST01&policy_id=00456&to_date=2026-10-19")
    assert response.json()["total_records"] == 1
@pytest.fixture
def epds(monkeypatch):
    with monkeypatch.context() as context:
        context.setattr("sys.stdout", MagicMock())
        context.setattr("sys.stderr", MagicMock())
        module = importlib.import_module("app.case360_.epds_router")
    monkeypatch.setattr(module, "determine_intent_llm", AsyncMock(return_value="epds_file"))
    monkeypatch.setattr(module, "post_app_event", AsyncMock())
    monkeypatch.setattr(module, "_emit_background_status", Mock())
    monkeypatch.setattr(module, "_invoke_mcp_tool", AsyncMock(return_value="[]"))
    monkeypatch.setattr(module, "load_from_blob", Mock(return_value=None))
    monkeypatch.setattr(module, "save_to_blob", Mock())
    monkeypatch.setattr(module, "log_epds_chat_entry", Mock(return_value=True))
    return module


def invoke_epds(epds, query=None):
    return asyncio.run(epds.epds_route_post(
        query=query if query is not None else json.dumps({
            "nuid": "TEST01", "queryText": "Details",
            "criteria": {"exchangeSubscriberId": "00123", "policyId": "00456", "coverageYear": [2026]},
        }),
        authorization=None, smart_note_id="note-1", teamName="test", sessionId="session-1",
        assistantName="EPDS", smart_note_create_dt="2026-10-20", background_id="job-1", user_name="Test User",
    ))


@pytest.mark.parametrize("intent", ["epds_file", "demographics", "finance", "compare", "unknown"])
def test_epds_logs_each_success_once(epds, intent):
    epds.determine_intent_llm.return_value = intent
    result = invoke_epds(epds)
    assert json.loads(result.response)["status"] == "ok"
    epds.log_epds_chat_entry.assert_called_once()
    entry = epds.log_epds_chat_entry.call_args.kwargs
    assert entry["status"] == "COMPLETE"
    assert entry["intent"] == ("epds_file" if intent == "unknown" else intent)
    assert entry["exchange_subscriber_id"] == "00123"


@pytest.mark.parametrize("intent", ["epds_file", "demographics", "finance", "compare"])
def test_epds_logs_tool_errors_once(epds, intent):
    epds.determine_intent_llm.return_value = intent
    epds._invoke_mcp_tool.side_effect = RuntimeError("Tool failed")
    result = invoke_epds(epds)
    assert json.loads(result.response)["status"] == "error"
    epds.log_epds_chat_entry.assert_called_once()
    assert epds.log_epds_chat_entry.call_args.kwargs["status"] == "ERROR"


def test_epds_logging_failure_does_not_change_response(epds):
    epds.log_epds_chat_entry.side_effect = RuntimeError("Database unavailable")
    assert json.loads(invoke_epds(epds).response)["status"] == "ok"


def test_epds_does_not_log_invalid_json(epds):
    assert json.loads(invoke_epds(epds, query="not json").response)["status"] == "error"
    epds.log_epds_chat_entry.assert_not_called()


@pytest.mark.parametrize("cache_hit", [True, False])
def test_epds_compare_logs_cached_and_fresh_premium_once(epds, monkeypatch, cache_hit):
    epds.determine_intent_llm.return_value = "compare"
    mrn_row = {"GROUP_SUBSCRIBER_ID": "resolved-id", "REGION_CODE": "NCR", "MRN": "111234", "RMRN": "NCR111234"}

    async def invoke_tool(params, tool_name, payload):
        return json.dumps([mrn_row]) if tool_name == "epds_find_mrn_sql_tool" else "[]"

    def load_blob(*args, **kwargs):
        prefix = kwargs.get("blob_prefix", args[2] if len(args) > 2 else "")
        if prefix.endswith("member_mrn_region"):
            return {"member_mrn": "111234", "region_code": "NCR"} if cache_hit else None
        if prefix.endswith("premium_cache"):
            return "Cached premium"
        return None

    epds._invoke_mcp_tool.side_effect = invoke_tool
    epds.load_from_blob.side_effect = load_blob
    premium = AsyncMock(return_value="Fresh premium")
    monkeypatch.setattr(epds, "epds_find_premium_for_mrn", premium)
    payload = json.loads(invoke_epds(epds).response)
    assert payload["status"] == "ok"
    assert ("Cached premium" if cache_hit else "Fresh premium") in payload["financial_result"]
    epds.log_epds_chat_entry.assert_called_once()
    entry = epds.log_epds_chat_entry.call_args.kwargs
    assert entry["intent"] == "compare"
    assert entry["status"] == "COMPLETE"
    assert entry["exchange_subscriber_id"] == "00123"
    assert premium.await_count == (0 if cache_hit else 1)


def test_epds_records_unhandled_failure_without_changing_exception(epds):
    epds.determine_intent_llm.return_value = "finance"
    epds.save_to_blob.side_effect = RuntimeError("Blob unavailable")
    with pytest.raises(RuntimeError, match="Blob unavailable"):
        invoke_epds(epds)
    epds.log_epds_chat_entry.assert_called_once()
    assert epds.log_epds_chat_entry.call_args.kwargs["status"] == "ERROR"


def test_epds_http_request_contract_is_unchanged(epds):
    app = FastAPI()
    app.include_router(epds.epds_router, prefix="/api/case360")
    with TestClient(app) as client:
        response = client.post("/api/case360/epds/route", data={
            "query": json.dumps({"nuid": "TEST01", "queryText": "Details", "criteria": {}}),
            "smart_note_id": "note-1", "teamName": "test", "sessionId": "session-1",
            "assistantName": "EPDS", "smart_note_create_dt": "2026-10-20",
        })
    assert response.status_code == 200
    assert json.loads(response.json()["response"])["status"] == "ok"
    epds.log_epds_chat_entry.assert_called_once()
    assert epds.log_epds_chat_entry.call_args.kwargs["background_id"].startswith("note-1-")