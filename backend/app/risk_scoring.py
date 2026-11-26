"""Versioned triage estimates, not calibrated failure probabilities."""
VERSION = "heuristic-v1"
LEVELS = ("Low", "Medium", "High", "Critical")
RULES = {
    "syntax_error": (90, "Syntax-error rule: parsing or compilation failed."),
    "bare_except": (65, "Bare-except rule: broad exception handling deserves review."),
    "unused_import": (30, "Possible unused import: review intentional exports and side effects."),
    "fixme": (20, "FIXME comment: maintenance work, not confirmed runtime failure."),
    "todo": (10, "TODO comment: planned work, not confirmed runtime failure."),
}
DISCLAIMER = "Heuristic triage estimate, not a failure probability or proof of software safety."


def risk_level(score):
    if not isinstance(score, (int, float)) or isinstance(score, bool) or not 0 <= score <= 100:
        return None
    return "Low" if score < 25 else "Medium" if score < 50 else "High" if score < 75 else "Critical"


def score_finding(finding):
    finding = finding if isinstance(finding, dict) else {}
    kind = finding.get("issue_type")
    kind = kind if isinstance(kind, str) else ""
    if kind in RULES:
        score, reason = RULES[kind]
        uncertain = False
        factor = "rule_category"
    else:
        severity = finding.get("severity")
        severity = severity if isinstance(severity, str) else ""
        scores = {"error": 70, "warning": 40, "info": 10}
        score = scores.get(severity, 15)
        uncertain = severity not in scores
        factor = "severity_fallback" if not uncertain else "insufficient_evidence_default"
        reason = (f"Unknown rule; existing severity '{severity}' supplies the single fallback weight." if not uncertain
                  else "No recognized rule or severity: conservative triage default 15; evidence is insufficient, not evidence of low actual risk.")
    return dict(score=score, level=risk_level(score), explanation=reason + " Severity, certainty, and category are not added together.",
                factor=factor, insufficient_evidence=uncertain)


def attach_risk(snapshot):
    """Add a derived parallel risk view; preserve original fields/findings verbatim."""
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    raw = snapshot.get("findings")
    findings = raw if isinstance(raw, list) else []
    scores = [dict(finding_index=index, **score_finding(finding)) for index, finding in enumerate(findings)]
    counts = {level: sum(item["level"] == level for item in scores) for level in LEVELS}
    summary = snapshot.get("summary") if isinstance(snapshot.get("summary"), dict) else {}
    scanned = summary.get("python_files_scanned")
    coverage_known = isinstance(scanned, int) and not isinstance(scanned, bool) and scanned > 0
    overall = max((item["score"] for item in scores), default=0) if scores or (isinstance(raw, list) and coverage_known) else None
    if scores:
        explanation = "Maximum finding score; findings are not summed, so duplicate findings cannot inflate this score. Counts describe reported finding instances."
    elif isinstance(raw, list) and coverage_known:
        explanation = "No supported findings in scanned files: observed score 0. This is not proof that the project is defect-free."
    else:
        explanation = "Finding data or scanned-file coverage is missing: insufficient data for a project score."
    if summary.get("partial"):
        explanation += " Coverage is partial; unscanned files are not assessed."
    contributors = []
    for item in scores:
        finding = findings[item["finding_index"]]
        rule = finding.get("issue_type") if isinstance(finding, dict) else None
        rule = rule if isinstance(rule, str) and rule else "Unrecognized rule"
        contributors.append(dict(finding_index=item["finding_index"], rule=rule, score=item["score"], explanation=item["explanation"]))
    contributors.sort(key=lambda item: (-item["score"], item["finding_index"]))
    risk = dict(version=VERSION, disclaimer=DISCLAIMER, findings=scores,
                summary=dict(total_findings=len(findings), counts_by_level=counts, score=overall,
                             level=risk_level(overall), explanation=explanation,
                             insufficient_evidence_count=sum(item["insufficient_evidence"] for item in scores),
                             main_contributors=contributors[:5]))
    return dict(snapshot, risk=risk)
