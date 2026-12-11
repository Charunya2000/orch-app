from types import SimpleNamespace
from unittest.mock import patch

import pytest
from azure.core.exceptions import ResourceNotFoundError
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.pts.pts_api import pts_router


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(pts_router, prefix="/api/pts")
    return TestClient(app)


@pytest.mark.parametrize("source", ["loadrunner", "dynatrace", "azure", "future_source"])
def test_delete_one_uploaded_file(client, source):
    with patch("app.pts.pts_api.BlobServiceClient") as service:
        blob = service.from_connection_string.return_value.get_container_client.return_value.get_blob_client.return_value
        response = client.delete(
            f"/api/pts/session/run-1/files/{source}",
            params={"filename": "test report & data.csv"},
        )

    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "session_id": "run-1",
        "source_type": source,
        "filename": "test report & data.csv",
    }
    container = service.from_connection_string.return_value.get_container_client
    container.assert_called_once_with("hptsapis")
    container.return_value.get_blob_client.assert_called_once_with(
        f"pts/run-1/{source}/test report & data.csv"
    )
    blob.delete_blob.assert_called_once_with()


@pytest.mark.parametrize(
    ("session_id", "source", "filename"),
    [
        ("bad.session", "azure", "file.csv"),
        ("run-1", "analysis", "report.pdf"),
        ("run-1", "sla", "file.xlsx"),
        ("run-1", "Azure", "file.csv"),
        ("run-1", "azure", "../other.csv"),
        ("run-1", "azure", "other\\file.csv"),
        ("run-1", "azure", "."),
        ("run-1", "azure", "bad\nfile.csv"),
    ],
)
def test_reject_invalid_file_identifiers(client, session_id, source, filename):
    with patch("app.pts.pts_api.BlobServiceClient") as service:
        response = client.delete(
            f"/api/pts/session/{session_id}/files/{source}",
            params={"filename": filename},
        )
    assert response.status_code == 400
    service.from_connection_string.assert_not_called()


@pytest.mark.parametrize(
    ("error", "status"),
    [(ResourceNotFoundError("missing"), 404), (RuntimeError("storage unavailable"), 500)],
)
def test_storage_errors_are_reported(client, error, status):
    with patch("app.pts.pts_api.BlobServiceClient") as service:
        blob = service.from_connection_string.return_value.get_container_client.return_value.get_blob_client.return_value
        blob.delete_blob.side_effect = error
        response = client.delete(
            "/api/pts/session/run-1/files/azure", params={"filename": "file.csv"}
        )
    assert response.status_code == status


def test_delete_updates_file_status_and_preserves_other_data(client):
    files = {
        "pts/run-1/azure/first.csv",
        "pts/run-1/azure/second.csv",
        "pts/run-1/sla/SLA_Limits.xlsx",
        "pts/run-1/analysis/report.pdf",
        "pts/run-2/azure/first.csv",
    }
    session = {"status": "completed", "analysis_result": {"azure": "previous result"}}

    with patch("app.pts.pts_api.BlobServiceClient") as service, \
         patch("app.pts.pts_data_manager.BlobServiceClient", service), \
         patch("app.pts.pts_api.get_session_state", return_value=session):
        container = service.from_connection_string.return_value.get_container_client.return_value
        container.list_blobs.side_effect = lambda name_starts_with: [
            SimpleNamespace(name=name) for name in sorted(files)
            if name.startswith(name_starts_with)
        ]
        container.get_blob_client.side_effect = lambda name: SimpleNamespace(
            delete_blob=lambda: files.remove(name)
        )

        response = client.delete(
            "/api/pts/session/run-1/files/azure", params={"filename": "first.csv"}
        )
        status = client.get(
            "/api/pts/check-session-files/run-1", params={"source_type": "azure"}
        )

    assert response.status_code == 200
    assert status.status_code == 200
    assert status.json()["data_files"]["found"] == ["second.csv"]
    assert status.json()["sla_file"]["exists"] is True
    assert files == {
        "pts/run-1/azure/second.csv",
        "pts/run-1/sla/SLA_Limits.xlsx",
        "pts/run-1/analysis/report.pdf",
        "pts/run-2/azure/first.csv",
    }
    assert session == {"status": "completed", "analysis_result": {"azure": "previous result"}}


@pytest.mark.parametrize("source", ["loadrunner", "dynatrace"])
def test_stored_files_are_separate_from_upload_slots(client, source):
    stored = f"pts/run-1/{source}/actual name.csv"
    files = [stored, f"pts/other/{source}/other.csv"]

    with patch("app.pts.pts_data_manager.BlobServiceClient") as service, \
         patch("app.pts.pts_api.get_session_state", return_value=None), \
         patch("app.pts.pts_api.generate_blob_sas", return_value="token"):
        container = service.from_connection_string.return_value.get_container_client.return_value
        container.list_blobs.side_effect = lambda name_starts_with: [
            SimpleNamespace(name=name) for name in files
            if name.startswith(name_starts_with)
        ]
        status = client.get(
            "/api/pts/check-session-files/run-1", params={"source_type": source}
        )
        urls = client.post(
            "/api/pts/get-upload-urls",
            json={"run_id": "run-1", "source_type": source},
        )

    assert status.status_code == urls.status_code == 200
    data_files = status.json()["data_files"]
    assert data_files["found"] == ["actual name.csv"]
    assert "actual name.csv" not in data_files["expected"]
    assert data_files["missing"] == data_files["expected"]
    assert data_files["expected"] == [item["filename"] for item in urls.json()["sas_urls"]]


def test_azure_stored_files_have_no_fixed_upload_slots(client):
    with patch("app.pts.pts_data_manager.BlobServiceClient") as service, \
         patch("app.pts.pts_api.get_session_state", return_value=None):
        container = service.from_connection_string.return_value.get_container_client.return_value
        container.list_blobs.side_effect = lambda name_starts_with: [
            SimpleNamespace(name="pts/run-1/azure/usage report.csv")
        ] if name_starts_with == "pts/run-1/azure/" else []
        response = client.get(
            "/api/pts/check-session-files/run-1", params={"source_type": "azure"}
        )

    assert response.status_code == 200
    assert response.json()["data_files"] == {
        "found": ["usage report.csv"],
        "missing": [],
        "expected": [],
    }
