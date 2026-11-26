"""Saved-snapshot serializers. PDF reads bundled fonts only; no source/database/AI calls."""
import csv
import io
import json
from threading import Lock
from .saved_advice import fingerprint, validate_response

_pdf_font_lock = Lock()


class ReportError(Exception):
    """A PDF could not be generated; existing exports remain usable."""


class ReportUnavailable(ReportError):
    """The optional PDF dependency is unavailable."""

CSV_FIELDS = ("file", "line", "severity", "issue_type", "certainty", "explanation")


def safe_csv_cell(value):
    if value is None:
        return ""
    text = str(value)
    # Quoting alone does not prevent spreadsheet formula execution.
    if text.startswith(("\t", "\r", "\n")) or text.lstrip(" \t\r\n\ufeff").startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def render_report(snapshot, report_format, *, include_ai=False):
    if include_ai and report_format != "pdf":
        raise ValueError("Combined reports require PDF format.")
    if report_format == "json":
        return json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"), "application/json"
    if report_format == "csv":
        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\r\n")
        writer.writerow(CSV_FIELDS)
        for finding in snapshot["findings"]:
            writer.writerow([safe_csv_cell(finding[field]) for field in CSV_FIELDS])
        # UTF-8 BOM helps spreadsheet applications recognize non-ASCII text.
        return output.getvalue().encode("utf-8-sig"), "text/csv"
    if report_format == "pdf":
        return render_pdf(snapshot, include_ai=include_ai), "application/pdf"
    raise ValueError("Unsupported report format.")


def render_pdf(snapshot, *, include_ai=False):
    """Create a paginated, embedded-font report solely from a saved snapshot."""
    try:
        import reportlab
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_LEFT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
    except ImportError as exc:
        raise ReportUnavailable("PDF export requires ReportLab. Install the project requirements.") from exc
    try:
        from datetime import datetime, timezone
        from pathlib import Path, PureWindowsPath
        from xml.sax.saxutils import escape

        with _pdf_font_lock:
            if "CodePulseBody" not in pdfmetrics.getRegisteredFontNames():
                fonts = Path(reportlab.__file__).parent / "fonts"
                pdfmetrics.registerFont(TTFont("CodePulseBody", str(fonts / "Vera.ttf")))
                pdfmetrics.registerFont(TTFont("CodePulseBold", str(fonts / "VeraBd.ttf")))
        glyphs = pdfmetrics.getFont("CodePulseBody").face.charToGlyph
        generated = datetime.now(timezone.utc).isoformat(timespec="seconds")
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
            return escape("".join(output)).replace("\t", "    ").replace("\n", "<br/>")

        body = ParagraphStyle("CPBody", fontName="CodePulseBody", fontSize=9,
                              leading=13, textColor=colors.HexColor("#334155"),
                              alignment=TA_LEFT, spaceAfter=6, splitLongWords=1)
        heading = ParagraphStyle("CPHeading", parent=body, fontName="CodePulseBold",
                                 fontSize=13, leading=18, textColor=colors.HexColor("#2563eb"),
                                 spaceBefore=14, spaceAfter=8, keepWithNext=True)
        title = ParagraphStyle("CPTitle", parent=heading, fontSize=24, leading=30, spaceBefore=0)
        small = ParagraphStyle("CPSmall", parent=body, fontSize=8, leading=11)
        table_header = ParagraphStyle("CPTableHeader", parent=small, textColor=colors.white)
        story = []

        def paragraph(text, style=body, preserve_spaces=False):
            # Small splittable paragraphs avoid oversized table rows/KeepTogether blocks.
            text = "Not recorded" if text is None else str(text)
            for start in range(0, max(1, len(text)), 2000):
                rendered = safe_text(text[start:start+2000])
                if preserve_spaces:
                    rendered = rendered.replace(" ", "&#160;")
                story.append(Paragraph(rendered, style))

        def section(name, entries):
            if not entries:
                return
            paragraph(name, heading)
            if isinstance(entries, str):
                entries = [entries]
            for entry in entries:
                paragraph(entry)

        paragraph("CodePulse AI combined report" if include_ai else "CodePulse AI report", title)
        project_path = snapshot.get("project_path")
        project_name = snapshot.get("project_name") or (PureWindowsPath(project_path).name if project_path else "Not recorded")
        paragraph("Project: " + project_name, heading)
        paragraph("Scan ID: " + str(snapshot.get("scan_id", "Not recorded")))
        if project_path:
            paragraph("Project path: " + str(project_path), small)
        paragraph("Original scan completed (UTC): " + str(snapshot.get("completed_at") or "Not recorded"))
        if snapshot.get("started_at"):
            paragraph("Original scan started (UTC): " + str(snapshot["started_at"]), small)
        duration = snapshot.get("duration_seconds")
        paragraph("Analysis duration: " + (f"{duration:.3f} seconds" if isinstance(duration, (float, int)) else "Not recorded"))
        paragraph("Report generated (UTC): " + generated, small)

        summary = snapshot.get("summary") or {}
        partial = summary.get("partial")
        coverage = "Partial coverage" if partial else ("Complete within configured scan limits" if partial is False else "Coverage not recorded")
        paragraph("Scan status: Completed / " + coverage)
        paragraph("Coverage refers to scanned Python files, not a guarantee of software correctness.", small)
        paragraph("Summary", heading)
        findings = snapshot.get("findings") or []
        skipped = snapshot.get("skipped_files") or []
        labels = ["Python files", "Lines scanned", "Findings", "Skipped files"]
        counts = [summary.get("python_files_scanned", "Not recorded"), summary.get("total_lines_scanned", "Not recorded"),
                  summary.get("issues_detected", len(findings)), summary.get("skipped_files", len(skipped))]
        output = io.BytesIO()
        document = SimpleDocTemplate(output, pagesize=A4, rightMargin=48, leftMargin=48,
                                     topMargin=48, bottomMargin=54, title="CodePulse AI scan report", author="CodePulse AI")
        table = Table([[Paragraph(safe_text(label), table_header) for label in labels],
                       [Paragraph(safe_text(count), body) for count in counts]],
                      colWidths=[document.width/4]*4, repeatRows=1, hAlign="LEFT")
        table.setStyle(TableStyle([("BACKGROUND", (0,0), (-1,0), colors.HexColor("#2563eb")),
                                   ("BACKGROUND", (0,1), (-1,-1), colors.HexColor("#eff6ff")),
                                   ("VALIGN", (0,0), (-1,-1), "TOP"),
                                   ("LEFTPADDING", (0,0), (-1,-1), 9),
                                   ("TOPPADDING", (0,0), (-1,-1), 8),
                                   ("BOTTOMPADDING", (0,0), (-1,-1), 8)]))
        story.extend([table, Spacer(1,10)])
        severity = summary.get("severity") or {}
        if severity:
            paragraph("Finding counts: " + " / ".join(f"{key}: {severity.get(key, 0)}" for key in ["error", "warning", "info"]))
        risk = snapshot.get("risk")
        if risk:
            paragraph("Heuristic defect risk", heading)
            risk_summary = risk["summary"]
            if risk_summary["score"] is None:
                paragraph("Project score: Unavailable (insufficient data)")
            else:
                paragraph("Project score: " + str(risk_summary["score"]) + " / 100; level: " + str(risk_summary["level"]))
            paragraph(risk["disclaimer"], small)
            paragraph("Scoring version: " + risk["version"], small)
            paragraph(risk_summary["explanation"])
            paragraph(" / ".join(f"{key}: {value}" for key, value in risk_summary["counts_by_level"].items()))
        paragraph("Findings", heading)
        if not findings:
            paragraph("No findings recorded in this saved scan.")
        for index, finding in enumerate(findings, 1):
            paragraph(f"Finding {index}: {finding.get('severity', 'Not recorded')} / {finding.get('issue_type', 'Not recorded')}", heading)
            if risk:
                finding_risk = risk["findings"][index-1]
                paragraph(f"Heuristic risk: {finding_risk['score']} / 100 ({finding_risk['level']})")
                paragraph(finding_risk["explanation"], small)
            paragraph("File: " + str(finding.get("file", "Not recorded")))
            paragraph("Line: " + str(finding.get("line") if finding.get("line") is not None else "Not recorded") +
                      " / Certainty: " + str(finding.get("certainty", "Not recorded")), small)
            paragraph(finding.get("explanation") or "No description recorded.")
            section("Finding recommendation", finding.get("recommendations") or finding.get("recommendation"))
        if include_ai:
            advice_by_position = {}
            for item in snapshot.get("ai_suggestions", []):
                if item.get("status") != "success":
                    continue  # A failed/timed-out attempt is never advice.
                position = item.get("finding_position")
                if (type(position) is not int or not 0 <= position < len(findings)
                        or item.get("scan_id") != snapshot.get("scan_id")
                        or item.get("finding_fingerprint") != fingerprint(snapshot["scan_id"], position, findings[position])):
                    raise ValueError("AI advice does not match the saved finding.")
                validate_response(item["response"])
                advice_by_position[position] = item
            paragraph("AI-assisted recommendations", heading)
            paragraph("Unverified advisory information. AI suggestions are separate from the original static-analysis findings. A developer must review and test them. CodePulse AI has not fixed or modified any source files.")
            if not findings:
                paragraph("No findings recorded; no finding-level AI recommendations are available.")
            for position, finding in enumerate(findings):
                paragraph(f"Finding {position+1}: {finding.get('issue_type', 'Not recorded')}", heading)
                paragraph(f"Finding identifier: scan {snapshot.get('scan_id', 'Not recorded')} / position {position}", small)
                paragraph("File: " + str(finding.get("file", "Not recorded")))
                paragraph("Line: " + str(finding.get("line") if finding.get("line") is not None else "Not recorded"), small)
                item = advice_by_position.get(position)
                if item is None:
                    paragraph("AI suggestion not generated or saved.")
                    continue
                response = item["response"]
                paragraph("Generation status: Successfully generated and saved; advice is UNVERIFIED.", small)
                paragraph("Model: " + response["model"], small)
                paragraph("Suggestion generated (UTC): " + str(item.get("generated_at") or "Not recorded"), small)
                if item.get("input_truncated"):
                    paragraph("The model received a labeled shortened diagnostic excerpt. The original analyzer explanation above is retained in full.", small)
                for label, key in [("AI explanation", "explanation"), ("Suggested fix", "suggested_fix"), ("Illustrative code - review before use", "example_code"), ("Verification steps", "verification")]:
                    if response.get(key):
                        paragraph(label, heading)
                        paragraph(response[key], preserve_spaces=key == "example_code")
                paragraph(response["disclaimer"], small)
            paragraph("Combined report summary", heading)
            paragraph(f"Findings with saved AI recommendations: {len(advice_by_position)}. Findings without saved AI recommendations: {len(findings)-len(advice_by_position)}.")
            paragraph("Only the latest saved successful recommendation for each finding is included. Failed attempts do not replace an earlier success. Generation success is not verification of a repair. Scan coverage limitations apply to this report.", small)
        if skipped:
            paragraph("Skipped files", heading)
            for item in skipped:
                paragraph(str(item.get("file", "Not recorded")) + ": " + str(item.get("reason", "Not recorded")))
        for name, key in [("Warnings", "warnings"), ("Recommendations", "recommendations"), ("Limitations", "limitations")]:
            section(name, snapshot.get(key))
        if replaced:
            paragraph("Font coverage", heading)
            paragraph("Unsupported characters are represented by their Unicode code points: " +
                      ", ".join(f"[U+{code:04X}]" for code in sorted(replaced)) +
                      (". Stored text is unchanged; this PDF font cannot display every Unicode character." if include_ai else ". Download JSON for the exact original Unicode text."), small)

        def page_footer(canvas, doc):
            canvas.saveState()
            canvas.setStrokeColor(colors.HexColor("#dbe5f3"))
            canvas.line(doc.leftMargin, 40, A4[0]-doc.rightMargin, 40)
            canvas.setFont("CodePulseBody", 7)
            canvas.setFillColor(colors.HexColor("#64748b"))
            canvas.drawString(doc.leftMargin, 27, "Generated (UTC): " + generated)
            canvas.drawRightString(A4[0]-doc.rightMargin, 27, "Page " + str(doc.page))
            canvas.restoreState()

        document.build(story, onFirstPage=page_footer, onLaterPages=page_footer)
        return output.getvalue()
    except ReportError:
        raise
    except Exception as exc:
        raise ReportError("PDF report generation failed. JSON and CSV reports are still available.") from exc
