import logging
from typing import Dict, Optional

from docx import Document as DocxDocument
from app.dmss.qr_detection import scan_docx_for_qr


logger = logging.getLogger(__name__)


def extract_docx_metadata(
    docx_file: DocxDocument,
    document_name: str,
    smartnote_id: str,
    document_type: str,
    docx_bytes: Optional[bytes] = None,
) -> Dict:
    """
    Pure extraction of formatting metadata from a parsed DocxDocument.
    Called from process_documents.py at upload time.
    No Azure calls - fully synchronous.
    """
    from lxml import etree
    from docx.shared import Emu

    metadata = {
        "document_name": document_name,
        "smartnote_id": smartnote_id,
        "document_type": document_type,
        "has_logo": False,
        "has_qr_code": False,
        "qr_code_status": "unknown",
        "image_count": 0,
        "margins": {},
        "page_size": {},
        "header": {"text": "", "has_image": False},
        "footer": {"text": "", "has_image": False, "has_page_number": False},
        "headings": [],
        "paragraphs": [],
        "tables": [],
        "images": []
    }

    nsmap = {
        "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
        "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
        "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
    }

    def _extract_image_info(element, location: str, part) -> list:
        images = []

        for drawing in element.findall(".//w:drawing", nsmap):
            blip = drawing.find(".//a:blip", nsmap)
            if blip is None:
                continue

            img_info = {
                "location": location,
                "alt_text": "",
                "description": "",
                "width_inches": None,
                "height_inches": None,
                "is_inline": False,
                "is_anchor": False,
                "classification": "unknown",
                "image_filename": ""
            }

            inline = drawing.find(".//wp:inline", nsmap)
            anchor = drawing.find(".//wp:anchor", nsmap)
            container = inline if inline is not None else anchor
            img_info["is_inline"] = inline is not None
            img_info["is_anchor"] = anchor is not None

            if container is not None:
                extent = container.find(".//wp:extent", nsmap)
                if extent is None:
                    extent = container.find("wp:extent", nsmap)
                if extent is not None:
                    cx = int(extent.get("cx", 0))
                    cy = int(extent.get("cy", 0))
                    if cx > 0:
                        img_info["width_inches"] = round(Emu(cx).inches, 2)
                    if cy > 0:
                        img_info["height_inches"] = round(Emu(cy).inches, 2)

                doc_pr = container.find(".//wp:docPr", nsmap)
                if doc_pr is not None:
                    img_info["alt_text"] = doc_pr.get("title", "") or ""
                    img_info["description"] = doc_pr.get("descr", "") or ""

            embed_id = blip.get(f"{{{nsmap['r']}}}embed", "")
            if embed_id and part is not None:
                try:
                    rel = part.rels.get(embed_id)
                    if rel:
                        img_info["image_filename"] = rel.target_ref or ""
                except Exception:
                    pass

            img_info["classification"] = _classify_image(img_info)
            images.append(img_info)

        return images

    def _classify_image(img_info: dict) -> str:
        alt_text = (img_info.get("alt_text", "") + " " + img_info.get("description", "")).lower()
        filename = img_info.get("image_filename", "").lower()
        location = img_info.get("location", "").lower()
        w = img_info.get("width_inches") or 0
        h = img_info.get("height_inches") or 0

        logo_keywords = ["logo", "brand", "kp logo", "kaiser", "company logo", "letterhead"]
        if any(kw in alt_text for kw in logo_keywords):
            return "logo"
        if any(kw in filename for kw in logo_keywords):
            return "logo"

        if location == "header":
            return "logo"

        if w > 0 and h > 0:
            aspect_ratio = w / h if h > 0 else 0
            if aspect_ratio > 2.0 and h < 1.5:
                return "logo"

        return "other"

    section = docx_file.sections[0]
    metadata["margins"] = {
        "top": f"{section.top_margin.inches:.2f}in" if section.top_margin else "unknown",
        "bottom": f"{section.bottom_margin.inches:.2f}in" if section.bottom_margin else "unknown",
        "left": f"{section.left_margin.inches:.2f}in" if section.left_margin else "unknown",
        "right": f"{section.right_margin.inches:.2f}in" if section.right_margin else "unknown"
    }
    metadata["page_size"] = {
        "width": f"{section.page_width.inches:.2f}in" if section.page_width else "unknown",
        "height": f"{section.page_height.inches:.2f}in" if section.page_height else "unknown"
    }

    all_images = []

    for sec in docx_file.sections:
        header = sec.header
        if header:
            header_texts = [p.text for p in header.paragraphs if p.text.strip()]
            if header_texts:
                metadata["header"]["text"] = " | ".join(header_texts)

            header_images = _extract_image_info(header._element, "header", header.part)
            all_images.extend(header_images)
            if header_images:
                metadata["header"]["has_image"] = True

    for sec in docx_file.sections:
        footer = sec.footer
        if footer:
            footer_texts = [p.text for p in footer.paragraphs if p.text.strip()]
            if footer_texts:
                metadata["footer"]["text"] = " | ".join(footer_texts)

            if "PAGE" in footer._element.xml or "fldChar" in footer._element.xml:
                metadata["footer"]["has_page_number"] = True

            footer_images = _extract_image_info(footer._element, "footer", footer.part)
            all_images.extend(footer_images)
            if footer_images:
                metadata["footer"]["has_image"] = True

    body_images = _extract_image_info(docx_file.element, "body", docx_file.part)
    all_images.extend(body_images)

    metadata["image_count"] = len(all_images)
    metadata["images"] = [
        {
            "location": img["location"],
            "classification": img["classification"],
            "alt_text": img["alt_text"],
            "description": img["description"],
            "width_inches": img["width_inches"],
            "height_inches": img["height_inches"],
            "image_filename": img["image_filename"]
        }
        for img in all_images
    ]

    for img in all_images:
        if img["classification"] == "logo":
            metadata["has_logo"] = True

    qr_scan = scan_docx_for_qr(docx_bytes or b"")
    metadata.update(qr_scan)
    metadata["has_qr_code"] = qr_scan["qr_code_status"] == "present"

    logger.info("[METADATA] Image classification results:")
    for img in all_images:
        logger.info(
            "  - %s: location=%s, size=%sx%sin, alt='%s', file='%s'",
            img["classification"],
            img["location"],
            img["width_inches"],
            img["height_inches"],
            img["alt_text"],
            img["image_filename"],
        )

    for para in docx_file.paragraphs:
        if not para.text.strip():
            continue
        is_heading = para.style.name.startswith("Heading")
        para_info = {
            "text": para.text.strip(),
            "style": para.style.name,
            "is_heading": is_heading,
            "alignment": str(para.alignment) if para.alignment else "left",
            "runs": [
                {
                    "text": run.text,
                    "bold": run.bold or False,
                    "italic": run.italic or False,
                    "underline": run.underline or False,
                    "font_name": run.font.name or "unknown",
                    "font_size": run.font.size.pt if run.font.size else None
                }
                for run in para.runs if run.text.strip()
            ]
        }
        if is_heading:
            metadata["headings"].append(para_info)
        else:
            metadata["paragraphs"].append(para_info)

    for idx, table in enumerate(docx_file.tables):
        metadata["tables"].append({
            "table_index": idx,
            "rows": [[cell.text.strip() for cell in row.cells] for row in table.rows]
        })

    logger.info(
        "[METADATA] Extracted: logo=%s, qr_code=%s, images=%s, paragraphs=%s, headings=%s, tables=%s, margins=%s",
        metadata["has_logo"],
        metadata["has_qr_code"],
        metadata["image_count"],
        len(metadata["paragraphs"]),
        len(metadata["headings"]),
        len(metadata["tables"]),
        metadata["margins"],
    )

    return metadata


def _extract_specific_content_keywords(step_desc: str, step_target: str) -> list[str]:
    """
    Extract specific content references from step description and target
    that should be verifiable against actual letter text.
    """
    import re

    specific_patterns = [
        r"\b(catlar)\b",
        r"\b(eob)\b",
        r"\b(cob)\b",
        r"\b(hipaa)\b",
        r"\b(noa)\b",
        r"\b(cobra)\b",
        r"\b(appeal)\b",
        r"\b(grievance)\b",
        r"\b(denial)\b",
        r"\b(authorization)\b",
    ]

    keywords = set()
    combined = f"{step_desc} {step_target}".lower()

    for pattern in specific_patterns:
        matches = re.findall(pattern, combined, re.IGNORECASE)
        keywords.update(m.lower() for m in matches)

    original_combined = f"{step_desc} {step_target}"
    caps_words = re.findall(r"\b([A-Z]{3,})\b", original_combined)

    generic_caps = {
        "PDF", "HTML", "URL", "XML", "JSON", "API", "CSS",
        "QR", "KP",
        "AND", "THE", "FOR", "NOT", "ALL",
        "EOB", "COB",
    }
    for word in caps_words:
        if word not in generic_caps:
            keywords.add(word.lower())

    return list(keywords)


def validate_step_against_metadata(step: Dict, letter_metadata: Dict) -> tuple[str, str]:
    """
    Sync pre-filter only; handles clear-cut cases.
    Inconclusive cases return INCONCLUSIVE to trigger LLM agent call.
    """

    check_type = step.get("check_type", "")
    template_expected = step.get("expected_result", "")
    step_desc = step.get("step_description", "").lower()

    if "qr" in step_desc or "barcode" in step_desc:
        qr_status = letter_metadata.get("qr_code_status", "unknown") if letter_metadata else "unknown"
        if qr_status == "present":
            return "CONFIRMED", template_expected
        if qr_status == "absent":
            return "OVERRIDE", "QR code not detected in rendered pages. Step not applicable."
        return "UNVERIFIED", "QR code presence could not be verified; omit automated QR-specific checks."

    if not letter_metadata:
        return "INCONCLUSIVE", template_expected

    if check_type == "image":
        has_logo = letter_metadata.get("has_logo", False)
        image_count = letter_metadata.get("image_count", 0)
        if "logo" in step_desc or "kp logo" in step_desc:
            if not has_logo:
                return "OVERRIDE", "KP logo NOT present (has_logo=False). Step not applicable."
            return "CONFIRMED", template_expected

        if image_count == 0:
            return "OVERRIDE", "No images found (image_count=0). Step not applicable."
        return "CONFIRMED", template_expected

    if check_type == "margin":
        if letter_metadata.get("margins"):
            return "CONFIRMED", template_expected
        return "INCONCLUSIVE", template_expected

    if check_type == "header":
        header = letter_metadata.get("header", {})
        if header.get("text") or header.get("has_image"):
            return "CONFIRMED", template_expected
        return "OVERRIDE", "Header empty or not detectable."

    if check_type == "footer":
        footer = letter_metadata.get("footer", {})
        if footer.get("text") or footer.get("has_page_number"):
            return "CONFIRMED", template_expected
        return "OVERRIDE", "Footer empty or not detectable."

    if check_type == "format":
        if letter_metadata.get("paragraphs"):
            return "CONFIRMED", template_expected
        return "INCONCLUSIVE", template_expected

    if check_type == "content":
        paragraphs = letter_metadata.get("paragraphs", [])
        if not paragraphs:
            return "OVERRIDE", "No content/paragraphs found in document."

        step_desc = step.get("step_description", "").lower()
        step_target = step.get("target", "").lower()

        conditional_keywords = [
            "conditional text", "conditional content", "conditional section",
            "conditional rendering", "conditional display",
            "conditionally", "condition is met", "condition is not met",
            "displayed when condition", "visible only when condition",
            "not displayed when condition", "if/else", "if else",
            "conditional logic", "conditional statement"
        ]

        is_conditional_step = any(kw in step_desc or kw in step_target for kw in conditional_keywords)

        if is_conditional_step:
            all_letter_text = " ".join(p.get("text", "").lower() for p in paragraphs)
            for heading in letter_metadata.get("headings", []):
                all_letter_text += " " + heading.get("text", "").lower()
            for table in letter_metadata.get("tables", []):
                for row in table.get("rows", []):
                    all_letter_text += " " + " ".join(cell.lower() for cell in row if cell)

            conditional_markers = [
                "{{#if", "{{#unless", "{{#each", "{{else}}",
                "<<if", "<<else",
                "{%", "{% if", "{% else",
                "#if(", "#else",
                "[if ", "[else]",
                "if applicable", "if yes", "if no",
                "if the member", "if the patient",
                "if enrolled", "if not enrolled",
                "when applicable", "where applicable",
            ]

            has_conditions = any(marker in all_letter_text for marker in conditional_markers)

            if not has_conditions:
                logger.info("[CONTENT-CHECK] Conditional step but no conditional logic found in letter")
                return "OVERRIDE", "No conditional logic (if/else) found in letter content. Step not applicable."
            return "CONFIRMED", template_expected

        step_desc = step.get("step_description", "")
        step_target = step.get("target", "")

        all_letter_text = " ".join(p.get("text", "").lower() for p in paragraphs)
        for heading in letter_metadata.get("headings", []):
            all_letter_text += " " + heading.get("text", "").lower()
        for table in letter_metadata.get("tables", []):
            for row in table.get("rows", []):
                all_letter_text += " " + " ".join(cell.lower() for cell in row if cell)

        specific_content_keywords = _extract_specific_content_keywords(step_desc, step_target)

        if specific_content_keywords:
            found = any(kw in all_letter_text for kw in specific_content_keywords)
            if not found:
                missing = ", ".join(specific_content_keywords)
                logger.info("[CONTENT-CHECK] Specific content '%s' not found in letter text", missing)
                return "OVERRIDE", f"Specific content '{missing}' not found in letter text. Step not applicable."
            return "CONFIRMED", template_expected

        return "CONFIRMED", template_expected

    if check_type == "structure":
        has_headings = len(letter_metadata.get("headings", [])) > 0
        has_tables = len(letter_metadata.get("tables", [])) > 0
        step_desc = step.get("step_description", "").lower()

        if "table" in step_desc:
            if not has_tables:
                return "OVERRIDE", "No tables found in document. Step not applicable."
            return "CONFIRMED", template_expected

        if "heading" in step_desc:
            if not has_headings:
                return "OVERRIDE", "No headings found in document. Step not applicable."
            return "CONFIRMED", template_expected

        if has_headings or has_tables:
            return "CONFIRMED", template_expected
        return "INCONCLUSIVE", template_expected

    return "INCONCLUSIVE", template_expected
