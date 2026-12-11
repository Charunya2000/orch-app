import logging
import shutil
import subprocess
from io import BytesIO
from unittest.mock import patch

import cv2
import pytest
from docx import Document
from docx.shared import Inches
from PIL import Image, ImageDraw

from app.dmss.qr_detection import scan_docx_for_qr
from app.dmss.rag_workflow import extract_docx_metadata, validate_step_against_metadata

requires_libreoffice = pytest.mark.skipif(
    shutil.which("soffice") is None, reason="LibreOffice (soffice) is required to render DOCX pages"
)


def test_missing_renderer_logs_actionable_error(caplog):
    with patch("app.dmss.qr_detection.shutil.which", return_value=None):
        with caplog.at_level(logging.INFO, logger="dmss_rag_workflow.qr_detection"):
            result = scan_docx_for_qr(b"document")

    assert result["qr_code_status"] == "unknown"
    assert result["qr_code_scan_error"] == "renderer_unavailable"
    assert "install libreoffice-writer" in caplog.text
    assert "scan_id=" in caplog.text
    assert "error=renderer_unavailable" in caplog.text
    assert "opencv=" in caplog.text


@pytest.mark.parametrize("reason", ["render_failed", "render_timeout"])
def test_render_failure_logs_reason_without_document_output(reason, caplog):
    completed = subprocess.CompletedProcess([], 1, "private document output", "private document error")
    with patch("app.dmss.qr_detection.shutil.which", return_value="/usr/bin/soffice"):
        with patch("app.dmss.qr_detection.subprocess.run") as render:
            if reason == "render_timeout":
                render.side_effect = subprocess.TimeoutExpired("soffice", 90)
            else:
                render.return_value = completed
            with caplog.at_level(logging.INFO, logger="dmss_rag_workflow.qr_detection"):
                result = scan_docx_for_qr(b"document")

    assert result["qr_code_scan_error"] == reason
    assert f"error={reason}" in caplog.text
    assert "elapsed_seconds=" in caplog.text
    assert "private document" not in caplog.text


def _docx_with_image(image_bytes: bytes, width_inches: float = 0.35) -> tuple[bytes, Document]:
    document = Document()
    document.add_picture(BytesIO(image_bytes), width=Inches(width_inches))
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue(), document


def _qr_png() -> bytes:
    qr = cv2.QRCodeEncoder_create().encode("https://example.test/qr")
    qr = cv2.copyMakeBorder(qr, 8, 8, 8, 8, cv2.BORDER_CONSTANT, value=255)
    success, encoded = cv2.imencode(".png", qr)
    assert success
    return encoded.tobytes()


def _square_art_png() -> bytes:
    image = Image.new("RGB", (96, 96), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((12, 12, 84, 84), outline="black", width=8)
    draw.ellipse((34, 34, 62, 62), fill="black")
    stream = BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


@requires_libreoffice
def test_scan_docx_detects_decodable_qr():
    docx_bytes, _ = _docx_with_image(_qr_png(), width_inches=1.0)

    result = scan_docx_for_qr(docx_bytes)

    assert result["qr_code_status"] == "present"
    assert result["qr_code_scan_pages"] == 1


@requires_libreoffice
def test_small_square_art_is_not_a_qr_code():
    docx_bytes, document = _docx_with_image(_square_art_png())

    metadata = extract_docx_metadata(
        document,
        document_name="square-art.docx",
        smartnote_id="test",
        document_type="letter",
        docx_bytes=docx_bytes,
    )

    assert metadata["qr_code_status"] == "absent"
    assert metadata["has_qr_code"] is False
    assert metadata["image_count"] == 1


def test_unverified_qr_steps_are_not_confirmed_from_legacy_boolean():
    step = {
        "check_type": "image",
        "step_description": "Confirm the QR code is present and scannable.",
        "expected_result": "QR code is verified.",
    }

    status, _ = validate_step_against_metadata(step, {"has_qr_code": True})

    assert status == "UNVERIFIED"
    assert validate_step_against_metadata(step, {"qr_code_status": "absent"})[0] == "OVERRIDE"
    assert validate_step_against_metadata(step, {"qr_code_status": "present"})[0] == "CONFIRMED"