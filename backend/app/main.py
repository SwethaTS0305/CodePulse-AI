from pathlib import Path
from datetime import datetime, timezone
import logging
import re
from time import perf_counter
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Query, Path as APIPath
from pydantic import BaseModel, ConfigDict, Field
from urllib.parse import urlsplit

from .analyzer import analyze_project
from .source_context import read_source_context
from . import history
from .saved_advice import fingerprint, request_finding, validate_response
from .risk_scoring import attach_risk
from .evaluation import run_benchmark, EvaluationError
from .reports import render_report, ReportError, ReportUnavailable
from .ai_reports import render_ai_pdf
from .ollama_client import OllamaError, models as ollama_models, suggest, inference_status
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"

app = FastAPI(title="CodePulse AI")
app.mount("/static", StaticFiles(directory=FRONTEND_DIR / "static"), name="static")


@app.get("/", response_class=FileResponse, include_in_schema=False)
def dashboard():
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/health")
def health():
    return {"status": "healthy"}


class AnalysisRequest(BaseModel):
    project_path: str = Field(min_length=1, max_length=4096)


def require_local(request: Request):
    # This endpoint exposes local filesystem reads: accept only local clients
    # and same-origin browser requests. Do not enable permissive CORS.
    if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(status_code=403, detail="Analysis is available only from this computer.")
    host = request.headers.get("host", "")
    try:
        parsed = urlsplit("//" + host)
        # Access .port explicitly: urlsplit alone accepts invalid/out-of-range ports.
        port = parsed.port
        valid = (parsed.hostname in {"127.0.0.1", "localhost", "::1"}
                 and re.fullmatch(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", host, re.IGNORECASE)
                 and (port is None or 0 <= port <= 65535))
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(status_code=403, detail="Use the local dashboard address.")
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{host}":
        raise HTTPException(status_code=403, detail="Use the analysis form on the local dashboard.")


from .auth_web import install as install_auth
install_auth(app, FRONTEND_DIR, require_local)

@app.post("/api/analyze")
def analyze(payload: AnalysisRequest, request: Request):
    require_local(request)
    started_at = datetime.now(timezone.utc)
    started_clock = perf_counter()
    try:
        result = analyze_project(payload.project_path.strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    completed_at = datetime.now(timezone.utc)
    duration = perf_counter() - started_clock
    try:
        metadata = history.save_scan(
            result, started_at=started_at, completed_at=completed_at, duration_seconds=duration,
            db_path=getattr(request.app.state, "history_db_path", None))
    except history.HistoryError:
        logging.getLogger(__name__).warning("History could not be saved; returning analysis without a scan ID.")
        result["warnings"].append("History could not be saved. Analysis results are still available.")
    else:
        result.update(metadata)
    return attach_risk(result)


class FindingInput(BaseModel):
    file: str = Field(min_length=1, max_length=1024)
    line: int | None = Field(default=None, ge=1)
    severity: str = Field(max_length=20)
    issue_type: str = Field(max_length=100)
    explanation: str = Field(max_length=3000)
    certainty: str = Field(max_length=30)


class SuggestionRequest(BaseModel):
    model: str = Field(min_length=1, max_length=200)
    finding: FindingInput


@app.get("/api/ollama/status")
def ollama_status(request: Request):
    require_local(request)
    try:
        available = ollama_models()
        return {"available": True, "models": available, "model_available": bool(available),
                "inference": {model: inference_status(model) for model in available},
                "message": "Ollama connected. Select a local model." if available else "Ollama connected, but no local models are installed. Download a model separately, then refresh."}
    except OllamaError as exc:
        return {"available": False, "models": [], "model_available": False, "inference": {}, "message": str(exc)}


@app.post("/api/ollama/suggest")
def ollama_suggest(payload: SuggestionRequest, request: Request):
    require_local(request)
    try:
        return suggest(payload.model, payload.finding.model_dump())
    except OllamaError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/scans")
def scan_history(request: Request, limit: int = Query(20, ge=1, le=100),
                 offset: int = Query(0, ge=0, le=9223372036854775807),
                 include_summary: bool = Query(False)):
    require_local(request)
    try:
        return history.list_scans(limit=limit, offset=offset, include_summary=include_summary,
                                  db_path=getattr(request.app.state, "history_db_path", None))
    except history.HistoryError as exc:
        raise HTTPException(status_code=503, detail="Scan history is temporarily unavailable.") from exc


class DeleteConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation: Literal["DELETE SCAN"]


class ClearHistoryConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation: Literal["DELETE ALL HISTORY"]


def _delete_history(request, scan_id=None):
    require_local(request)
    try:
        return history.delete_scans(scan_id, db_path=getattr(request.app.state, "history_db_path", None))
    except history.HistoryError as exc:
        raise HTTPException(status_code=503, detail="History could not be deleted. No changes were committed; refresh history before trying again.") from exc


@app.delete("/api/scans")
def clear_scan_history(payload: ClearHistoryConfirmation, request: Request):
    return {"deleted_count": _delete_history(request)}


@app.delete("/api/scans/{scan_id}")
def delete_scan(payload: DeleteConfirmation, request: Request,
                scan_id: int = APIPath(..., ge=1, le=9223372036854775807)):
    count = _delete_history(request, scan_id)
    if not count:
        raise HTTPException(status_code=404, detail="Scan not found.")
    return {"deleted_count": count, "scan_id": scan_id}


@app.get("/api/scans/{scan_id}")
def scan_snapshot(request: Request, scan_id: int = APIPath(..., ge=1, le=9223372036854775807)):
    require_local(request)
    try:
        snapshot = history.load_scan(scan_id, db_path=getattr(request.app.state, "history_db_path", None))
    except history.HistoryError as exc:
        raise HTTPException(status_code=503, detail="Scan history is temporarily unavailable.") from exc
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Scan not found.")
    return attach_risk(snapshot)

class ReviewStatusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["unreviewed", "reviewed", "fixed", "accepted"]

class SavedSuggestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=200)
    finding_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")

@app.post("/api/scans/{scan_id}/findings/{position}/suggest")
def saved_suggestion(payload: SavedSuggestionRequest, request: Request,
                     scan_id: int = APIPath(..., ge=1, le=9223372036854775807),
                     position: int = APIPath(..., ge=0, le=9223372036854775807)):
    snapshot = scan_snapshot(request, scan_id)

    if position >= len(snapshot["findings"]):
        raise HTTPException(status_code=404, detail="Finding not found.")

    finding = snapshot["findings"][position]
    expected = fingerprint(scan_id, position, finding)

    if payload.finding_fingerprint != expected:
        raise HTTPException(
            status_code=409,
            detail="The finding does not match this saved scan. Reopen the saved scan and try again."
        )

    try:
        source_context, source_truncated = read_source_context(
            snapshot["project_path"],
            finding["file"],
            finding["line"]
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    prompt_finding, finding_truncated = request_finding(finding)

    try:
        result = suggest(payload.model, prompt_finding, source_context)
    except OllamaError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    try:
        validate_response(result)
        if result["model"] != payload.model:
            raise ValueError("Unexpected model in response.")
    except (ValueError, TypeError, KeyError) as exc:
        raise HTTPException(
            status_code=503,
            detail="Ollama returned an invalid suggestion. No advice was saved."
        ) from exc

    try:
        metadata = history.save_suggestion(
            scan_id,
            position,
            expected,
            result,
            input_truncated=finding_truncated or source_truncated,
            db_path=getattr(request.app.state, "history_db_path", None)
        )
    except history.FindingConflict as exc:
        raise HTTPException(
            status_code=409,
            detail="The saved finding changed or is unavailable. No advice was attached."
        ) from exc
    except history.HistoryError:
        return dict(
            result,
            saved=False,
            scan_id=scan_id,
            finding_position=position,
            finding_fingerprint=expected,
            warning="AI advice was generated but could not be saved. It will not appear in the AI-Generated Improvement PDF."
        )

    return dict(result, saved=True, **metadata)


@app.put("/api/scans/{scan_id}/findings/{position}/review")
def update_finding_review(
    payload: ReviewStatusRequest,
    request: Request,
    scan_id: int = APIPath(..., ge=1, le=9223372036854775807),
    position: int = APIPath(..., ge=0, le=9223372036854775807)
):
    snapshot = scan_snapshot(request, scan_id)

    if position >= len(snapshot["findings"]):
        raise HTTPException(status_code=404, detail="Finding not found.")

    try:
        return history.save_review_status(
            scan_id,
            position,
            payload.status,
            db_path=getattr(request.app.state, "history_db_path", None)
        )
    except history.FindingConflict as exc:
        raise HTTPException(status_code=404, detail="Finding not found.") from exc
    except history.HistoryError as exc:
        raise HTTPException(
            status_code=503,
            detail="Finding review status could not be saved."
        ) from exc
    
@app.get("/api/scans/{scan_id}/report")
def scan_report(request: Request, scan_id: int = APIPath(..., ge=1, le=9223372036854775807),
                report_format: Literal["json", "csv", "pdf"] = Query("json", alias="format"),
                include_ai: bool = Query(False)):
    if include_ai:
        require_local(request)
        if report_format != "pdf":
            raise HTTPException(status_code=422, detail="Combined reports are available only in PDF format.")
        try:
            snapshot = history.load_scan(scan_id, include_ai=True, db_path=getattr(request.app.state, "history_db_path", None))
        except history.HistoryError as exc:
            raise HTTPException(status_code=503, detail="Saved scan or AI advice is temporarily unavailable.") from exc
        if snapshot is None:
            raise HTTPException(status_code=404, detail="Scan not found.")
        snapshot = attach_risk(snapshot)
    else:
        snapshot = scan_snapshot(request, scan_id)
    try:
        content, media_type = render_report(snapshot, report_format, include_ai=True) if include_ai else render_report(snapshot, report_format)
    except ReportUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ReportError as exc:
        logging.getLogger(__name__).exception("Saved-scan PDF report generation failed.")
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return Response(content=content, media_type=media_type, headers={
        "Content-Disposition": f'attachment; filename="codepulse-scan-{scan_id}{"-combined" if include_ai else ""}.{report_format}"',
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    })


@app.get("/api/scans/{scan_id}/ai-report")
def ai_scan_report(
    request: Request,
    scan_id: int = APIPath(..., ge=1, le=9223372036854775807),
):
    require_local(request)

    try:
        snapshot = history.load_scan(
            scan_id,
            include_ai=True,
            db_path=getattr(request.app.state, "history_db_path", None),
        )
    except history.HistoryError as exc:
        raise HTTPException(
            status_code=503,
            detail="Saved scan or AI advice is temporarily unavailable.",
        ) from exc

    if snapshot is None:
        raise HTTPException(status_code=404, detail="Scan not found.")

    try:
        content = render_ai_pdf(snapshot)
    except ReportUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ReportError as exc:
        logging.getLogger(__name__).exception(
            "AI improvement PDF generation failed."
        )
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return Response(
        content=content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": (
                f'attachment; filename="codepulse-scan-{scan_id}-ai-improvement.pdf"'
            ),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )

@app.get("/api/evaluation")
def fixture_evaluation(request: Request):
    require_local(request)
    try:
        return run_benchmark()
    except EvaluationError as exc:
        raise HTTPException(status_code=503, detail="Included fixture evaluation is unavailable.") from exc


