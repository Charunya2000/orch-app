"""Render DOCX pages and detect QR codes from their visible pixels."""

import hashlib
import logging
import platform
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict

import cv2
import fitz
import numpy as np

logger = logging.getLogger("dmss_rag_workflow.qr_detection")

_RENDER_TIMEOUT_SECONDS = 90
_MAX_PAGES_TO_SCAN = 100
_RENDER_SCALE = 6

# PyMuPDF is not thread-safe and scans now run in worker threads.
_PYMUPDF_LOCK = threading.Lock()


def _unknown_result(reason: str) -> Dict[str, Any]:
    return {
        "qr_code_status": "unknown",
        "qr_code_scan_pages": 0,
        "qr_code_candidate_pages": [],
        "qr_code_scan_error": reason,
    }


def _scan_page(
    image: np.ndarray, detector: cv2.QRCodeDetector, scan_logger: logging.LoggerAdapter
) -> tuple[bool, bool]:
    """Return whether a QR decoded and whether the page had a QR candidate."""
    candidate_found = False

    try:
        decoded, points, _ = detector.detectAndDecode(image)
        candidate_found = points is not None
        if decoded and decoded.strip():
            return True, True
    except cv2.error as error:
        scan_logger.warning(
            "[QR_SCAN] single_decoder_failed scan_id=%s opencv_error_code=%s",
            scan_logger.extra["scan_id"], error.code,
        )

    try:
        found, decoded_values, points, _ = detector.detectAndDecodeMulti(image)
        candidate_found = candidate_found or points is not None
        if found and any(value and value.strip() for value in decoded_values):
            return True, True
    except cv2.error as error:
        scan_logger.warning(
            "[QR_SCAN] multi_decoder_failed scan_id=%s opencv_error_code=%s",
            scan_logger.extra["scan_id"], error.code,
        )

    return False, candidate_found


def scan_docx_for_qr(docx_bytes: bytes) -> Dict[str, Any]:
    """Detect QR codes in rendered DOCX pages without retaining decoded data."""
    scan_logger = logging.LoggerAdapter(logger, {"scan_id": uuid.uuid4().hex})
    started = time.monotonic()
    scan_logger.info(
        "[QR_SCAN] start scan_id=%s document_sha256=%s bytes=%d python=%s "
        "platform=%s opencv=%s pymupdf=%s render_scale=%s timeout_seconds=%s",
        scan_logger.extra["scan_id"], hashlib.sha256(docx_bytes).hexdigest(),
        len(docx_bytes), platform.python_version(), platform.system(),
        cv2.__version__, fitz.VersionBind, _RENDER_SCALE, _RENDER_TIMEOUT_SECONDS,
    )
    result = _scan_docx_for_qr(docx_bytes, scan_logger)
    log_result = scan_logger.warning if result["qr_code_status"] == "unknown" else scan_logger.info
    log_result(
        "[QR_SCAN] complete scan_id=%s status=%s error=%s scanned_pages=%s "
        "candidate_pages=%s elapsed_seconds=%.3f",
        scan_logger.extra["scan_id"], result["qr_code_status"],
        result["qr_code_scan_error"], result["qr_code_scan_pages"],
        result["qr_code_candidate_pages"], time.monotonic() - started,
    )
    return result


def _scan_docx_for_qr(docx_bytes: bytes, scan_logger: logging.LoggerAdapter) -> Dict[str, Any]:
    if not docx_bytes:
        return _unknown_result("missing_docx_bytes")

    soffice = shutil.which("soffice")
    if not soffice:
        scan_logger.error(
            "[QR_SCAN] scan_id=%s renderer_unavailable: soffice not found on PATH; "
            "install libreoffice-writer in the deployed container and rebuild the image",
            scan_logger.extra["scan_id"],
        )
        return _unknown_result("renderer_unavailable")

    try:
        with tempfile.TemporaryDirectory(prefix="dmss_qr_scan_") as temp_dir:
            root = Path(temp_dir)
            docx_path = root / "input.docx"
            output_dir = root / "rendered"
            profile_dir = root / "lo_profile"
            output_dir.mkdir()
            profile_dir.mkdir()
            docx_path.write_bytes(docx_bytes)

            command = [
                soffice,
                "--headless",
                f"-env:UserInstallation={profile_dir.as_uri()}",
                "--convert-to",
                "pdf",
                "--outdir",
                str(output_dir),
                str(docx_path),
            ]
            render_started = time.monotonic()
            scan_logger.info(
                "[QR_SCAN] rendering scan_id=%s renderer=%s",
                scan_logger.extra["scan_id"], soffice,
            )
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=_RENDER_TIMEOUT_SECONDS,
                check=False,
            )
            pdf_path = output_dir / "input.pdf"
            scan_logger.info(
                "[QR_SCAN] render_complete scan_id=%s exit=%s pdf_exists=%s "
                "stdout_chars=%d stderr_chars=%d elapsed_seconds=%.3f",
                scan_logger.extra["scan_id"], completed.returncode, pdf_path.is_file(),
                len(completed.stdout or ""), len(completed.stderr or ""),
                time.monotonic() - render_started,
            )
            if completed.returncode != 0 or not pdf_path.is_file():
                return _unknown_result("render_failed")

            with _PYMUPDF_LOCK, fitz.open(pdf_path) as pdf:
                page_count = len(pdf)
                scan_logger.info(
                    "[QR_SCAN] rendered_pdf scan_id=%s pages=%d page_limit=%d",
                    scan_logger.extra["scan_id"], page_count, _MAX_PAGES_TO_SCAN,
                )
                if page_count == 0:
                    return _unknown_result("empty_render")
                if page_count > _MAX_PAGES_TO_SCAN:
                    return _unknown_result("page_limit_exceeded")

                detector = cv2.QRCodeDetector()
                candidate_pages = []
                failed_pages = []

                for page_number, page in enumerate(pdf, start=1):
                    page_started = time.monotonic()
                    try:
                        pixmap = page.get_pixmap(
                            matrix=fitz.Matrix(_RENDER_SCALE, _RENDER_SCALE),
                            colorspace=fitz.csRGB,
                            alpha=False,
                        )
                        rgb = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(
                            pixmap.height, pixmap.width, 3
                        )
                        image = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
                        decoded, candidate = _scan_page(image, detector, scan_logger)
                        scan_logger.info(
                            "[QR_SCAN] page scan_id=%s page=%d width_px=%d height_px=%d "
                            "decoded=%s candidate=%s elapsed_seconds=%.3f",
                            scan_logger.extra["scan_id"], page_number, pixmap.width,
                            pixmap.height, decoded, candidate, time.monotonic() - page_started,
                        )
                    except Exception:
                        scan_logger.warning(
                            "[QR_SCAN] page_scan_failed scan_id=%s page=%d",
                            scan_logger.extra["scan_id"], page_number, exc_info=True,
                        )
                        failed_pages.append(page_number)
                        continue

                    if candidate:
                        candidate_pages.append(page_number)
                    if decoded:
                        return {
                            "qr_code_status": "present",
                            "qr_code_scan_pages": page_number,
                            "qr_code_candidate_pages": candidate_pages,
                            "qr_code_scan_error": None,
                        }

                status = "unknown" if candidate_pages or failed_pages else "absent"
                error = "undecodable_candidate" if candidate_pages else None
                if failed_pages:
                    error = "page_scan_failed"
                return {
                    "qr_code_status": status,
                    "qr_code_scan_pages": page_count - len(failed_pages),
                    "qr_code_candidate_pages": candidate_pages,
                    "qr_code_scan_error": error,
                }
    except subprocess.TimeoutExpired:
        scan_logger.warning(
            "[QR_SCAN] render_timeout scan_id=%s timeout_seconds=%s",
            scan_logger.extra["scan_id"], _RENDER_TIMEOUT_SECONDS,
        )
        return _unknown_result("render_timeout")
    except Exception:
        scan_logger.warning(
            "[QR_SCAN] scan_failed scan_id=%s", scan_logger.extra["scan_id"], exc_info=True,
        )
        return _unknown_result("scan_failed")