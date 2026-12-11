import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from app.pts.pts_analysis.analyzers.degradation_analyzer import find_degradation_windows
from app.pts.pts_analysis.output.report_generator import _breach_windows_html
from app.pts.pts_analysis.parsers.parse_avg_response_time import parse_avg_response_time
from app.pts.pts_analyze_lr import (
    analyze_loadrunner_csv,
    analyze_loadrunner_csv_summary_session,
    summarize_blob_csv,
)
from app.pts.pts_workflow import node_validate_files


OPTIONAL_COLUMNS = [
    "Aggregated Maximum", "Aggregated Minimum", "Aggregated Sum of Squares", "Count"
]
FILENAME = "AverageTransactionResponseTime.csv"


@pytest.fixture
def blob_service():
    with patch("app.pts.pts_analyze_lr.BlobServiceClient") as factory:
        service = factory.from_connection_string.return_value
        blob = service.get_blob_client.return_value
        blob.exists = AsyncMock(return_value=False)
        downloader = MagicMock()
        downloader.readall = AsyncMock()
        blob.download_blob = AsyncMock(return_value=downloader)
        service.close = AsyncMock()
        yield downloader


def csv_data(missing=()):
    rows = [
        {"Transaction Name": "A", "Transaction Response Time": 1, "Transaction End Status": "Pass"},
        {"Transaction Name": "B", "Transaction Response Time": 2, "Transaction End Status": "Pass"},
        {"Transaction Name": "A", "Transaction Response Time": 3, "Transaction End Status": "Fail"},
        {"Transaction Name": "B", "Transaction Response Time": 4, "Transaction End Status": "Fail"},
    ]
    for row in rows:
        row.update({
            "Aggregated Maximum": 4,
            "Aggregated Minimum": 1,
            "Aggregated Sum of Squares": 10,
            "Count": 2,
        })
    return pd.DataFrame(rows).drop(columns=list(missing)).to_csv(index=False).encode()


@pytest.mark.parametrize("missing", [[column] for column in OPTIONAL_COLUMNS] + [OPTIONAL_COLUMNS, []])
def test_optional_columns_validate_and_analyze(blob_service, missing):
    blob_service.readall.return_value = csv_data(missing)
    state = {"session_id": "run-1", "lr_blobs": {"found": [FILENAME]}}
    with patch("app.pts.pts_workflow.update_progress"), patch("app.pts.pts_workflow.fail_progress"):
        result = asyncio.run(node_validate_files(state))

    assert result["status"] == "validated"
    analysis = asyncio.run(analyze_loadrunner_csv_summary_session(
        "run-1", [FILENAME], "connection", "container"
    ))
    summaries = {row["Transaction"]: row for row in analysis["summary_table"]}
    weight = 1 if "Count" in missing else 2
    for summary in summaries.values():
        assert summary["Total"] == 2 * weight
        assert summary["Pass"] == weight
        assert summary["Fail"] == weight
        assert summary["Transaction Success Rate"] == 50
        assert summary["Achieved Throughput in API(TPS)"] == weight / 3600


@pytest.mark.parametrize(
    "missing", ["Transaction Name", "Transaction Response Time", "Transaction End Status"]
)
def test_required_columns_still_fail_validation_and_analysis(blob_service, missing):
    blob_service.readall.return_value = csv_data([missing, *OPTIONAL_COLUMNS])
    state = {"session_id": "run-1", "lr_blobs": {"found": [FILENAME]}}
    with patch("app.pts.pts_workflow.update_progress"), patch("app.pts.pts_workflow.fail_progress"):
        result = asyncio.run(node_validate_files(state))
    assert result["status"] == "failed"
    assert result["analysis_result"]["file"] == FILENAME
    with pytest.raises(ValueError, match=missing):
        asyncio.run(analyze_loadrunner_csv_summary_session(
            "run-1", [FILENAME], "connection", "container"
        ))


def test_summary_helper_accepts_missing_count(blob_service):
    blob_service.readall.return_value = csv_data(["Count"])
    result = asyncio.run(summarize_blob_csv("connection", "container", FILENAME, 1))
    assert '"Fail": 1' in result


def test_missing_count_tracks_stopped_rows_in_interleaved_groups():
    df = pd.DataFrame([
        {"Transaction Name": "A", "Transaction Response Time": 1, "Transaction End Status": "Pass"},
        {"Transaction Name": "B", "Transaction Response Time": 1, "Transaction End Status": "Pass"},
        {"Transaction Name": "A", "Transaction Response Time": 2, "Transaction End Status": "Pass"},
        {"Transaction Name": "B", "Transaction Response Time": 2, "Transaction End Status": "Stop"},
    ])
    assert analyze_loadrunner_csv(df, 1)["B"]["Stop"] == 1


@pytest.mark.parametrize(("maximum", "expected"), [(None, "N/A"), (3.4, "3.400s")])
def test_missing_aggregate_maximum_renders_in_breach_report(tmp_path, maximum, expected):
    timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
    row = {
        "Vuser ID": "Aggregated Data",
        "Transaction End Status": "Pass",
        "Transaction Name": "A",
        "Scenario Elapsed Time": 0,
        "Transaction Response Time": 2,
    }
    if maximum is not None:
        row["Aggregated Maximum"] = maximum
    path = tmp_path / FILENAME
    pd.DataFrame([row]).to_csv(path, index=False)
    parsed = parse_avg_response_time(str(path), timestamp, timestamp, timestamp + timedelta(minutes=1))
    degradation = find_degradation_windows(
        parsed, {"transactions": {"A": {"response_time_sla_sec": 1}}}, {"A": "A"}
    )
    assert f"<td>{expected}</td>" in _breach_windows_html("A", degradation)
