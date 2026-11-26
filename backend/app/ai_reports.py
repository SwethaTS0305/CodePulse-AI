
"""Generate a separate PDF containing source-based AI improvements."""

import io
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from threading import Lock
from xml.sax.saxutils import escape

from .saved_advice import fingerprint, validate_response
from .reports import ReportError, ReportUnavailable


_pdf_font_lock = Lock()


def render_ai_pdf(snapshot):
    """Create a PDF containing only verified-to-match saved AI advice.

    The proposed code itself is unverified. This function does not modify
    project source files.
    """
    try:
        import reportlab
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_LEFT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import (
            SimpleDocTemplate,
            Paragraph,
            Spacer,
            Preformatted,
        )
    except ImportError as exc:
        raise ReportUnavailable(
            "PDF export requires ReportLab. Install the project requirements."
        ) from exc

    try:
        findings = snapshot.get("findings") or []
        scan_id = snapshot.get("scan_id")

        if type(scan_id) is not int or scan_id < 1:
            raise ReportError("The saved scan identifier is invalid.")

        advice_by_position = {}

        for item in snapshot.get("ai_suggestions", []):
            if item.get("status") != "success":
                continue

            position = item.get("finding_position")

            if (
                type(position) is not int
                or not 0 <= position < len(findings)
                or item.get("scan_id") != scan_id
                or item.get("finding_fingerprint")
                != fingerprint(scan_id, position, findings[position])
            ):
                raise ReportError(
                    "Saved AI advice does not match the original finding."
                )

            response = item.get("response") or {}

            try:
                validate_response(response)
            except (ValueError, TypeError, KeyError) as exc:
                raise ReportError(
                    "A saved AI suggestion has an invalid format."
                ) from exc

            improved_code = response.get("improved_code", "").strip()
            change_summary = response.get("change_summary", "").strip()

            # Do not present old illustrative examples as actual improvements.
            if improved_code and change_summary:
                advice_by_position[position] = item

        if not advice_by_position:
            raise ReportError(
                "No source-based AI improvements are saved yet. "
                "Generate and save an AI suggestion with improved code first."
            )

        with _pdf_font_lock:
            if "CodePulseBody" not in pdfmetrics.getRegisteredFontNames():
                fonts = Path(reportlab.__file__).parent / "fonts"
                pdfmetrics.registerFont(
                    TTFont("CodePulseBody", str(fonts / "Vera.ttf"))
                )
                pdfmetrics.registerFont(
                    TTFont("CodePulseBold", str(fonts / "VeraBd.ttf"))
                )

        generated = datetime.now(timezone.utc).isoformat(timespec="seconds")
        glyphs = pdfmetrics.getFont("CodePulseBody").face.charToGlyph
        replaced = set()

        def safe_text(value):
            text = "Not recorded" if value is None else str(value)
            output = []

            for char in text.replace("\r\n", "\n").replace("\r", "\n"):
                code = ord(char)
                if char in "\n\t" or (code >= 32 and code in glyphs):
                    output.append(char)
                else:
                    replaced.add(code)
                    output.append(f"[U+{code:04X}]")

            return escape("".join(output)).replace("\t", "    ").replace(
                "\n", "<br/>"
            )

        body = ParagraphStyle(
            "AIReportBody",
            fontName="CodePulseBody",
            fontSize=9,
            leading=13,
            textColor=colors.HexColor("#334155"),
            alignment=TA_LEFT,
            spaceAfter=6,
            splitLongWords=1,
        )
        heading = ParagraphStyle(
            "AIReportHeading",
            parent=body,
            fontName="CodePulseBold",
            fontSize=13,
            leading=18,
            textColor=colors.HexColor("#2563eb"),
            spaceBefore=14,
            spaceAfter=8,
            keepWithNext=True,
        )
        title = ParagraphStyle(
            "AIReportTitle",
            parent=heading,
            fontSize=23,
            leading=29,
            spaceBefore=0,
        )
        small = ParagraphStyle(
            "AIReportSmall",
            parent=body,
            fontSize=8,
            leading=11,
        )
        code_style = ParagraphStyle(
            "AIReportCode",
            fontName="CodePulseBody",
            fontSize=7,
            leading=9,
            textColor=colors.HexColor("#172554"),
            backColor=colors.HexColor("#f1f5f9"),
            borderColor=colors.HexColor("#cbd5e1"),
            borderWidth=0.5,
            borderPadding=8,
            leftIndent=5,
            rightIndent=5,
            spaceBefore=4,
            spaceAfter=10,
            splitLongWords=1,
        )

        story = []

        def paragraph(value, style=body):
            text = "Not recorded" if value is None else str(value)
            for start in range(0, max(1, len(text)), 2000):
                story.append(
                    Paragraph(safe_text(text[start:start + 2000]), style)
                )

        def section(label, value):
            if value:
                paragraph(label, heading)
                paragraph(value)

        project_path = snapshot.get("project_path")
        project_name = snapshot.get("project_name") or (
            PureWindowsPath(project_path).name
            if project_path else "Not recorded"
        )

        paragraph("CodePulse AI - AI-Generated Improvement Report", title)
        paragraph("Project: " + str(project_name), heading)
        paragraph("Scan ID: " + str(scan_id))
        paragraph("Original scan completed (UTC): " +
                  str(snapshot.get("completed_at") or "Not recorded"))
        paragraph("Report generated (UTC): " + generated, small)

        paragraph(
            "IMPORTANT: These are AI-generated proposed improvements, "
            "not verified repairs. Review and test every change yourself. "
            "CodePulse AI has not modified your original source files.",
            body,
        )

        for position in sorted(advice_by_position):
            finding = findings[position]
            item = advice_by_position[position]
            response = item["response"]

            paragraph(
                f"Finding {position + 1}: "
                f"{finding.get('severity', 'Not recorded')} / "
                f"{finding.get('issue_type', 'Not recorded')}",
                heading,
            )
            paragraph("File: " + str(finding.get("file", "Not recorded")))
            paragraph(
                "Line: " + str(finding.get("line", "Not recorded")) +
                " / Certainty: " +
                str(finding.get("certainty", "Not recorded")),
                small,
            )

            section(
                "Original static-analysis finding",
                finding.get("explanation") or "No description recorded.",
            )
            section("AI explanation", response.get("explanation"))
            section("AI suggested fix", response.get("suggested_fix"))
            section("Explanation of proposed changes",
                    response.get("change_summary"))

            paragraph("Proposed improved Python code", heading)
            paragraph(
                "Review this proposed code against your complete source file "
                "before copying or applying it.",
                small,
            )

            code = response["improved_code"]
            for start in range(0, len(code), 2500):
                chunk = code[start:start + 2500]
                story.append(Preformatted(safe_text(chunk), code_style))

            section("Verification steps", response.get("verification"))
            paragraph(
                "AI model: " + str(response.get("model", "Not recorded")),
                small,
            )
            paragraph(
                "Suggestion generated (UTC): " +
                str(item.get("generated_at") or "Not recorded"),
                small,
            )
            paragraph(response.get("disclaimer") or
                      "AI-generated and unverified.", small)

        if replaced:
            paragraph("Font coverage", heading)
            paragraph(
                "Some unsupported characters are represented by Unicode "
                "code points: " +
                ", ".join(f"[U+{code:04X}]" for code in sorted(replaced)),
                small,
            )

        output = io.BytesIO()
        document = SimpleDocTemplate(
            output,
            pagesize=A4,
            rightMargin=48,
            leftMargin=48,
            topMargin=48,
            bottomMargin=54,
            title="CodePulse AI improvements",
            author="CodePulse AI",
        )

        def page_footer(canvas, doc):
            canvas.saveState()
            canvas.setStrokeColor(colors.HexColor("#dbe5f3"))
            canvas.line(
                doc.leftMargin, 40, A4[0] - doc.rightMargin, 40
            )
            canvas.setFont("CodePulseBody", 7)
            canvas.setFillColor(colors.HexColor("#64748b"))
            canvas.drawString(
                doc.leftMargin, 27, "Generated (UTC): " + generated
            )
            canvas.drawRightString(
                A4[0] - doc.rightMargin, 27, "Page " + str(doc.page)
            )
            canvas.restoreState()

        document.build(
            story,
            onFirstPage=page_footer,
            onLaterPages=page_footer,
        )
        return output.getvalue()

    except (ReportError, ReportUnavailable):
        raise
    except Exception as exc:
        raise ReportError(
            "AI improvement PDF generation failed. "
            "Your saved scan and source files were not changed."
        ) from exc
