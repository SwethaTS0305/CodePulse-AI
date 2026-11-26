"use strict";

const form = document.querySelector("#analysis-form");
const message = document.querySelector("#analysis-message");
function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (deleteBusy) return;
  const button = document.querySelector("#analyze-button");
  const description = document.querySelector("#results-description");
  const version = beginResults("Analysis in progress; previous results have been cleared.");
  message.textContent = "Reading Python source and analyzing locally...";
  button.disabled = true;
  form.setAttribute("aria-busy", "true");
  try {
    const response = await codepulseFetch("/api/analyze", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({project_path: document.querySelector("#project-path").value.trim()})
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Check the project folder path and try again.");
    if (version !== analysisVersion) return;
    renderResults(data);
    const summary = data.summary;
    loadHistory(0);
    document.dispatchEvent(new CustomEvent("codepulse:history-changed"));
    message.textContent = `Analysis finished: ${summary.python_files_scanned} files, ${summary.issues_detected} findings${summary.partial ? " (partial coverage)" : ""}. No files were changed.`;
  } catch (error) {
    if (version !== analysisVersion) return;
    message.textContent = `Analysis failed: ${error.message}`;
    description.textContent = "No current results. Correct the error and try again.";
  } finally {
    button.disabled = false;
    form.removeAttribute("aria-busy");
  }
});

const navigation = document.querySelectorAll("nav a");
navigation.forEach((link) => {
  link.addEventListener("click", () => {
    navigation.forEach((item) => {
      item.classList.remove("active");
      item.removeAttribute("aria-current");
    });
    link.classList.add("active");
    link.setAttribute("aria-current", "location");
  });
});


function renderAnalytics(data) {
  const findings = Array.isArray(data.findings) ? data.findings : [];

  // Count findings by severity.
  const severityCounts = {
    error: 0,
    warning: 0,
    info: 0
  };

  // Count findings by analysis rule.
  const ruleCounts = {};

  findings.forEach((finding) => {
    const severity = String(finding.severity || "").toLowerCase();

    if (Object.prototype.hasOwnProperty.call(severityCounts, severity)) {
      severityCounts[severity] += 1;
    }

    const rule = String(finding.issue_type || "unknown");
    ruleCounts[rule] = (ruleCounts[rule] || 0) + 1;
  });

  // Render horizontal severity chart.
  const severityChart = document.querySelector("#severity-chart");
  severityChart.replaceChildren();

  const maxSeverity = Math.max(1, ...Object.values(severityCounts));

  Object.entries(severityCounts).forEach(([severity, count]) => {
    const row = element("div", "", "severity-chart-row");
    const label = element("span", severity.charAt(0).toUpperCase() + severity.slice(1), "chart-label");
    const track = element("div", "", "chart-track");
    const fill = element("div", "", `chart-bar-fill severity-${severity}`);
    const value = element("strong", String(count), "chart-value");

    fill.style.width = `${(count / maxSeverity) * 100}%`;
    track.append(fill);
    row.append(label, track, value);
    severityChart.append(row);
  });

  // Render vertical rule-wise chart.
  const ruleChart = document.querySelector("#rule-chart");
  ruleChart.replaceChildren();

  const rules = Object.entries(ruleCounts)
    .sort((a, b) => b[1] - a[1]);

  if (rules.length === 0) {
    ruleChart.append(element("p", "No findings available for chart analysis.", "chart-empty"));
  } else {
    const maxRule = Math.max(1, ...rules.map(([, count]) => count));
    const columns = element("div", "", "rule-chart-columns");

    rules.forEach(([rule, count]) => {
      const column = element("div", "", "rule-chart-column");
      const value = element("strong", String(count), "rule-chart-value");
      const area = element("div", "", "rule-chart-area");
      const bar = element("div", "", "rule-chart-bar");
      const labelText = rule.replaceAll("_", " ");

      bar.style.height = `${(count / maxRule) * 100}%`;
      bar.title = `${labelText}: ${count}`;
      area.append(bar);

      const label = element("span", labelText, "rule-chart-label");
      column.append(value, area, label);
      columns.append(column);
    });

    ruleChart.append(columns);
  }

  severityChart.setAttribute(
    "aria-label",
    `Severity counts: ${Object.entries(severityCounts)
      .map(([name, count]) => `${name}: ${count}`)
      .join(", ")}`
  );

  ruleChart.setAttribute(
    "aria-label",
    `Rule-wise counts: ${rules.map(([name, count]) => `${name}: ${count}`).join(", ") || "No findings"}`
  );
}
function updateReviewSummary(findings) {
  const statuses = ["unreviewed", "reviewed", "fixed", "accepted"];
  const counts = Object.fromEntries(statuses.map(status => [status, 0]));

  findings.forEach(finding => {
    const status = finding.review_status || "unreviewed";
    if (Object.hasOwn(counts, status)) {
      counts[status] += 1;
    } else {
      counts.unreviewed += 1;
    }
  });

  document.querySelector("#review-total").textContent = findings.length;

  statuses.forEach(status => {
    document.querySelector(`#review-${status}`).textContent = counts[status];
  });
}

async function saveFindingReview(scanId, position, status) {
  const response = await codepulseFetch(
    `/api/scans/${encodeURIComponent(scanId)}/findings/${position}/review`,
    {
      method: "PUT",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({status})
    }
  );

  const result = await response.json();

  if (!response.ok) {
    throw new Error(
      typeof result.detail === "string"
        ? result.detail
        : "Unable to save finding review status."
    );
  }

  return result;
}
function renderResults(data, {historical = false} = {}) {
  const results = document.querySelector("#live-results");
  const description = document.querySelector("#results-description");
  const summary = data.summary;
  const savedAdvice = new Map(
    (data.ai_suggestions || []).map(record => [
      record.finding_position,
      record
    ])
  );
  description.textContent = `${historical ? "Previous scan" : "Latest scan"}${data.scan_id ? " #" + data.scan_id : ""} / ${formatScanTime(data.completed_at)} / ${data.project_path}`;
  const summaryNode = document.querySelector("#scan-summary");
  summaryNode.replaceChildren();
  for (const [label, value] of [
    ["Python files scanned", summary.python_files_scanned], ["Lines scanned", summary.total_lines_scanned],
    ["Issues detected", summary.issues_detected], ["Errors", summary.severity.error],
    ["Warnings", summary.severity.warning], ["Info", summary.severity.info]
  ]) {
    const card = element("div", "", "scan-metric");
    card.append(element("strong", String(value)), element("span", label));
    summaryNode.append(card);
  }

    data.findings.forEach(finding => {
    finding.review_status = finding.review_status || "unreviewed";
  });

  updateReviewSummary(data.findings);

  const reviewMessage = document.querySelector("#review-message");
  reviewMessage.textContent = "";

  renderAnalytics(data);
  document.querySelector("#scan-warning").textContent = summary.partial
    ? "Partial coverage: review skipped files and scan warnings below."
    : (summary.python_files_scanned ? "Scan complete within configured limits. Heuristics require human review." : "No Python files found in the included folders.");
    const body = document.querySelector("#findings-body");
  const searchInput = document.querySelector("#finding-search");
  const severityFilter = document.querySelector("#severity-filter");
  const issueTypeFilter = document.querySelector("#issue-type-filter");
  const sortFilter = document.querySelector("#finding-sort");
  const findingCount = document.querySelector("#finding-count");

  // Populate issue types from the current scan.
  const selectedIssueType = issueTypeFilter.value;
  issueTypeFilter.replaceChildren();

  const allTypesOption = document.createElement("option");
  allTypesOption.value = "all";
  allTypesOption.textContent = "All issue types";
  issueTypeFilter.append(allTypesOption);

  const issueTypes = [...new Set(data.findings.map(f => f.issue_type))].sort();

  issueTypes.forEach((type) => {
    const option = document.createElement("option");
    option.value = type;
    option.textContent = type;
    issueTypeFilter.append(option);
  });

  issueTypeFilter.value = issueTypes.includes(selectedIssueType)
    ? selectedIssueType
    : "all";

  function renderVisibleFindings() {
    const query = searchInput.value.trim().toLowerCase();
    const selectedSeverity = severityFilter.value;
    const selectedType = issueTypeFilter.value;
    const sortOrder = sortFilter.value;

    let visibleFindings = data.findings
      .map((finding, index) => ({ finding, index }))
      .filter(({ finding }) => {
        const matchesSearch = [
          finding.file,
          finding.issue_type,
          finding.explanation
        ].join(" ").toLowerCase().includes(query);

        const matchesSeverity =
          selectedSeverity === "all" ||
          finding.severity.toLowerCase() === selectedSeverity;

        const matchesType =
          selectedType === "all" ||
          finding.issue_type === selectedType;

        return matchesSearch && matchesSeverity && matchesType;
      });

    const severityRank = {
      error: 0,
      warning: 1,
      info: 2
    };

    visibleFindings.sort((a, b) => {
      const difference =
        (severityRank[a.finding.severity.toLowerCase()] ?? 99) -
        (severityRank[b.finding.severity.toLowerCase()] ?? 99);

      return sortOrder === "high" ? difference : -difference;
    });

    body.replaceChildren();

    findingCount.textContent =
      `Showing ${visibleFindings.length} of ${data.findings.length} findings`;

    visibleFindings.forEach(({ finding, index }) => {
      const row = document.createElement("tr");

      row.append(
        element("td", `${finding.file}${finding.line ? ":" + finding.line : ""}`),
        element("td", finding.severity, `severity-${finding.severity}`),
        element("td", `${finding.issue_type} / ${finding.certainty}`),
        element("td", finding.explanation)
      );

      // Keep the original risk score associated with its finding.
      const risk = data.risk?.findings?.[index];
      const riskCell = element(
        "td",
        risk ? `${risk.score} / 100 - ${risk.level}` : "Not available"
      );

      if (risk) {
        riskCell.append(
          element("small", risk.explanation, "risk-explanation")
        );
      }

      row.insertBefore(riskCell, row.lastElementChild);

      const action = element("button", "Suggest a fix", "button ai-action");
      action.type = "button";
      action.disabled = aiBusy || !modelSelect.value;

      action.addEventListener("click", () =>
        getSuggestion(finding, {
          scanId: data.scan_id || null,
          position: index
        })
      );

      row.lastElementChild.append(document.createElement("br"), action);

            const savedRecord = savedAdvice.get(index);

      if (savedRecord) {
        const savedButton = element(
          "button",
          "View saved advice",
          "button secondary"
        );

        savedButton.type = "button";
        savedButton.addEventListener("click", () => {
          showSavedSuggestion(finding, savedRecord);
        });

        row.lastElementChild.append(
          document.createElement("br"),
          savedButton
        );
      }

      // Review status control for this saved finding.
      const reviewCell = document.createElement("td");
      const reviewSelect = document.createElement("select");
      reviewSelect.className = "review-status-select";
      reviewSelect.setAttribute(
        "aria-label",
        `Review status for ${finding.file}, line ${finding.line || "unknown"}`
      );

      const reviewStatuses = [
        ["unreviewed", "Unreviewed"],
        ["reviewed", "Reviewed"],
        ["fixed", "Fixed"],
        ["accepted", "Accepted"]
      ];

      reviewStatuses.forEach(([value, label]) => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = label;
        reviewSelect.append(option);
      });

      reviewSelect.value = finding.review_status || "unreviewed";

      // A scan must be saved before review status can be persisted.
      reviewSelect.disabled = !data.scan_id;

      if (!data.scan_id) {
        reviewSelect.title = "Save the scan to track review status.";
      }

      reviewSelect.addEventListener("change", async () => {
        const previousStatus = finding.review_status || "unreviewed";
        const nextStatus = reviewSelect.value;

        reviewSelect.disabled = true;
        reviewMessage.textContent = "Saving review status...";

        try {
          await saveFindingReview(data.scan_id, index, nextStatus);

          finding.review_status = nextStatus;
          updateReviewSummary(data.findings);
          reviewMessage.textContent = "Review status saved successfully.";
        } catch (error) {
          reviewSelect.value = previousStatus;
          reviewMessage.textContent = error.message;
        } finally {
          reviewSelect.disabled = !data.scan_id;
        }
      });

      reviewCell.append(reviewSelect);
      row.append(reviewCell);
      body.append(row);
    });

    if (visibleFindings.length === 0) {
      const row = document.createElement("tr");
      const cell = element(
        "td",
        data.findings.length
          ? "No findings match your filters."
          : "No findings in the scanned files."
      );
      cell.colSpan = 6;
      row.append(cell);
      body.append(row);
    }
  }

  // Update results whenever a filter changes.
  searchInput.oninput = renderVisibleFindings;
  severityFilter.onchange = renderVisibleFindings;
  issueTypeFilter.onchange = renderVisibleFindings;
  sortFilter.onchange = renderVisibleFindings;

  renderVisibleFindings();
  const recommendations = document.querySelector("#recommendations");
  recommendations.replaceChildren(...data.recommendations.map((text) => element("li", text)));
  document.querySelector("#scan-details").replaceChildren(
    ...data.warnings.map((text) => element("li", text)),
    ...data.skipped_files.map((item) => element("li", `${item.file}: ${item.reason}`)),
    ...data.limitations.map((text) => element("li", text))
  );
  const riskPanel = document.querySelector("#risk-summary");
  riskPanel.replaceChildren();
  riskPanel.hidden = !data.risk;
  if (data.risk) {
    const summary = data.risk.summary;
    riskPanel.append(element("h3", "Heuristic project risk"),
      element("strong", summary.score === null ? "Insufficient data" : `${summary.score} / 100 - ${summary.level}`),
      element("p", data.risk.disclaimer), element("p", summary.explanation),
      element("p", Object.entries(summary.counts_by_level).map(([level, count]) => `${level}: ${count}`).join(" / ")),
      element("small", `Scoring version: ${data.risk.version}. Derived from saved findings using the current scoring rules.`));
    const factors = document.createElement("ul");
    summary.main_contributors.forEach((factor) => factors.append(element("li", `Finding ${factor.finding_index + 1}: ${factor.rule} (${factor.score}) - ${factor.explanation}`)));
    riskPanel.append(factors);
  }
  results.hidden = false;
  activeScanId = data.scan_id || null;
  document.querySelector("#report-controls").hidden = !activeScanId;
  document.querySelector("#report-status").textContent = historical
    ? "Opened a saved snapshot. No new analysis or AI request was made."
    : (activeScanId ? "Scan saved. Static Analysis PDF and AI-Generated Improvement PDF are available." : "This scan was not saved; report downloads are unavailable.");
}

function beginResults(text) {
  document.dispatchEvent(new CustomEvent("codepulse:results-changing"));
  analysisVersion += 1;
  activeScanId = null;
  document.querySelector("#live-results").hidden = true;
  document.querySelector("#ai-suggestion").hidden = true;
  document.querySelector("#report-controls").hidden = true;
  document.querySelector("#report-status").textContent = "";
  document.querySelector("#results-description").textContent = text;
  return analysisVersion;
}

let analysisVersion = 0;
let activeScanId = null;
let historyOffset = 0;
let historyTotal = 0;
let historyVersion = 0;
let historyLoading = false;
let deleteBusy = false;
let deleteSelection = null;
let pendingScanId = null;
let reportBusy = false;
const historyLimit = 20;
let aiBusy = false;
let ollamaState = null;
const modelSelect = document.querySelector("#ollama-model");
const refreshOllama = document.querySelector("#refresh-ollama");
function updateAIActions() {
  document.querySelectorAll(".ai-action").forEach((button) => {
    button.disabled = aiBusy || !modelSelect.value;
  });
}
function renderAIStatus() {
  if (!ollamaState) return;
  const card = document.querySelector(".ollama-controls");
  const connection = document.querySelector("#ollama-status");
  const hint = document.querySelector("#assistant-hint");
  const state = ollamaState.inference?.[modelSelect.value] || {state: "unverified"};
  if (!ollamaState.available) {
    card.dataset.state = "offline";
    connection.textContent = "Server unavailable";
    hint.textContent = ollamaState.message;
  } else if (!modelSelect.value) {
    card.dataset.state = "checking";
    connection.textContent = "Server reachable / No model";
    hint.textContent = "No local models installed. Add a model in Ollama, then refresh.";
  } else {
    card.dataset.state = state.state === "passed" ? "connected" : (state.state === "failed" ? "offline" : "checking");
    connection.textContent = state.state === "passed" ? "Inference verified" : (state.state === "failed" ? "Inference failed" : "Inference not verified");
    hint.textContent = state.state === "failed" ? state.error : `Server reachable. Model installed. ${state.state === "passed" ? "Last suggestion succeeded" : "Generate a suggestion to test inference"}.`;
    if (state.tested_at) hint.textContent += ` Last tested: ${state.tested_at}.`;
  }
  connection.title = hint.textContent;
}

async function loadModels() {
  refreshOllama.disabled = true;
  refreshOllama.setAttribute("aria-busy", "true");
  document.querySelector("#refresh-models-label").textContent = "Refreshing...";
  const card = document.querySelector(".ollama-controls");
  const connection = document.querySelector("#ollama-status");
  const hint = document.querySelector("#assistant-hint");
  card.dataset.state = "checking";
  connection.textContent = "Checking connection";
  try {
    const previous = modelSelect.value;
    const response = await codepulseFetch("/api/ollama/status");
    if (!response.ok) throw new Error("Unable to check Ollama. Restart the backend if this route is missing.");
    const data = await response.json();
    ollamaState = data;
    modelSelect.replaceChildren();
    data.models.forEach((name) => {
      const option = element("option", name);
      option.value = name;
      modelSelect.append(option);
    });
    if (!data.models.length) {
      const option = element("option", "No local model available");
      option.value = "";
      modelSelect.append(option);
    } else if (data.models.includes(previous)) modelSelect.value = previous;
    modelSelect.disabled = !data.models.length;
    renderAIStatus();
  } catch (error) {
    ollamaState = null;
    card.dataset.state = "offline";
    connection.textContent = "Unavailable";
    connection.title = error.message;
    hint.textContent = error.message;
    modelSelect.replaceChildren();
    modelSelect.disabled = true;
  } finally {
    refreshOllama.disabled = false;
    refreshOllama.removeAttribute("aria-busy");
    document.querySelector("#refresh-models-label").textContent = "Refresh models";
    updateAIActions();
  }
}
// Match FindingInput limits. Only the request copy may be shortened.
function prepareSuggestionFinding(finding) {
  for (const [field, limit] of [["file", 1024], ["severity", 20], ["issue_type", 100], ["certainty", 30]]) {
    if (typeof finding[field] !== "string" || Array.from(finding[field]).length > limit) {
      throw new Error(`Finding ${field} cannot be sent within the AI input limits. The full finding remains in your results; review it manually.`);
    }
  }
  const characters = Array.from(finding.explanation);
  const notice = "Explanation shortened for AI input. Only a labeled excerpt was sent; the complete finding remains in results and saved history when available.";
  if (characters.length <= 3000) return {finding: {...finding}, notice: ""};
  const suffix = "\n[TRUNCATED EXCERPT: remaining diagnostic text omitted for the AI input limit. Do not assume omitted context.]";
  const budget = 3000 - Array.from(suffix).length;
  let excerpt = characters.slice(0, budget).join("");
  // Prefer a word boundary, but explicitly label even unbroken-token excerpts.
  const boundary = Math.max(excerpt.lastIndexOf(" "), excerpt.lastIndexOf("\n"));
  if (boundary > excerpt.length / 2) excerpt = excerpt.slice(0, boundary);
  return {finding: {...finding, explanation: excerpt + suffix}, notice};
}

function illustrativeCodeBlock(text) {
  const block = element("div", "", "illustrative-code");
  const pre = document.createElement("pre");
  const code = element("code", typeof text === "string" ? text : "");
  pre.append(code);
  const button = element("button", "", "code-copy");
  button.type = "button";
  button.setAttribute("aria-label", "Copy illustrative code");
  button.title = "Copy illustrative code";
  const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  icon.setAttribute("viewBox", "0 0 24 24");
  icon.setAttribute("fill", "none");
  icon.setAttribute("stroke", "currentColor");
  icon.setAttribute("stroke-width", "1.7");
  icon.setAttribute("aria-hidden", "true");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", "M9 9h11v11H9z M5 15H3V3h12v2");
  icon.append(path);
  const label = element("span", "Copy");
  button.append(icon, label);
  const feedback = element("p", "", "code-copy-feedback");
  feedback.setAttribute("role", "status");
  feedback.setAttribute("aria-live", "polite");
  button.disabled = !code.textContent.length;
  let resetTimer = null;
  button.addEventListener("click", async () => {
    if (button.disabled) return;
    clearTimeout(resetTimer);
    label.textContent = "Copy";
    feedback.textContent = "";
    button.disabled = true;
    try {
      if (!navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
        throw new Error("Clipboard unavailable. Select the code and copy it manually.");
      }
      try {
        // The closure targets this code node, never surrounding text or another block.
        await navigator.clipboard.writeText(code.textContent);
      } catch {
        throw new Error("Copy failed. Clipboard access was denied or unavailable. Select the code and copy it manually.");
      }
      label.textContent = "Copied!";
      feedback.textContent = "Copied! Illustrative code only; review and test before using.";
      resetTimer = setTimeout(() => { label.textContent = "Copy"; feedback.textContent = ""; }, 2000);
    } catch (error) {
      feedback.textContent = error.message;
    } finally {
      button.disabled = !code.textContent.length;
    }
  });
  block.append(button, pre, feedback);
  return block;
}

async function savedFindingFingerprint(scanId, position, finding) {
  // Same canonical UTF-8 JSON as saved_advice.fingerprint(); never use line alone.
  const original = {};
  for (const key of ["certainty", "explanation", "file", "issue_type", "line", "severity"]) original[key] = finding[key];
  const content = JSON.stringify({finding: original, position, scan_id: scanId});
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(content));
  return Array.from(new Uint8Array(digest), (value) => value.toString(16).padStart(2, "0")).join("");
}

function showSavedSuggestion(finding, record) {
  const panel = document.querySelector("#ai-suggestion");
  const status = document.querySelector("#ai-status");
  const content = document.querySelector("#ai-content");
  const response = record.response;

  panel.hidden = false;
  status.textContent =
    `${response.model} / ${finding.file}:${finding.line || "?"} / Saved advice`;

  content.replaceChildren();

    for (const [title, text] of [
    ["Why this was flagged", response.explanation],
    ["Suggested fix", response.suggested_fix],
    ["Explanation of proposed changes", response.change_summary],
    ["How to verify", response.verification]
  ]) {
    if (text) {
      content.append(element("h3", title), element("p", text));
    }
  }

  if (response.improved_code) {
    content.append(
      element("h3", "Proposed improved code"),
      illustrativeCodeBlock(response.improved_code)
    );
  } else {
    content.append(
      element("p", "No reliable improved code was generated for this finding. Generate a new AI suggestion.", "ai-disclaimer")
    );
  }

  content.append(
    element(
      "p",
      `Previously saved on ${formatScanTime(record.generated_at)}. This advice is restored from scan history.`,
      "ai-disclaimer"
    )
  );

  if (record.input_truncated) {
    content.append(
      element(
        "p",
        "The original AI request used a shortened diagnostic excerpt.",
        "ai-disclaimer"
      )
    );
  }

  content.append(element("p", response.disclaimer, "ai-disclaimer"));

  panel.scrollIntoView({ behavior: "smooth", block: "nearest" });
}


async function getSuggestion(finding, context = null) {
  if (deleteBusy) return;
  if (aiBusy || !modelSelect.value) return;
  const selectedModel = modelSelect.value;
  const version = analysisVersion;
  const panel = document.querySelector("#ai-suggestion");
  const status = document.querySelector("#ai-status");
  const content = document.querySelector("#ai-content");
  panel.hidden = false;
  status.textContent = `Asking local Ollama about ${finding.file}:${finding.line || "?"}. The model may take up to two minutes.`;
  content.replaceChildren();
  aiBusy = true;
  let notice = "";
  let requestStarted = false;
  updateAIActions();
  try {
    const prepared = prepareSuggestionFinding(finding);
    notice = prepared.notice;
    if (notice) status.textContent += ` ${notice}`;
    const scanId = context?.scanId || null;
    const findingFingerprint = scanId ? await savedFindingFingerprint(scanId, context.position, finding) : null;
    const url = scanId ? `/api/scans/${scanId}/findings/${context.position}/suggest` : "/api/ollama/suggest";
    const payload = scanId ? {model: selectedModel, finding_fingerprint: findingFingerprint}
      : {model: selectedModel, finding: prepared.finding};
    requestStarted = true;
    const response = await codepulseFetch(url, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload)
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : (response.status === 422 ? "The finding or model does not meet the AI input limits. The original finding is unchanged; review it manually." : "Suggestion request failed."));
    if (scanId && (data.scan_id !== scanId || data.finding_position !== context.position || data.finding_fingerprint !== findingFingerprint)) {
      throw new Error("The response does not match the selected saved finding. Reopen the saved scan before trying again.");
    }
    if (ollamaState) {
      ollamaState.inference = ollamaState.inference || {};
      ollamaState.inference[selectedModel] = {state: "passed", tested_at: new Date().toISOString(), error: null};
      renderAIStatus();
    }
    if (version !== analysisVersion) return;
    status.textContent = `${data.model} / ${finding.file}:${finding.line || "?"}`;
        for (const [title, text] of [
      ["Why this was flagged", data.explanation],
      ["Suggested fix", data.suggested_fix],
      ["Explanation of proposed changes", data.change_summary],
      ["How to verify", data.verification]
    ]) {
      if (text) {
        content.append(element("h3", title), element("p", text));
      }
    }

    if (data.improved_code) {
      content.append(
        element("h3", "Proposed improved code"),
        illustrativeCodeBlock(data.improved_code)
      );
    } else {
      content.append(
        element("p", "No reliable improved code was generated for this finding. Try generating a new AI suggestion.", "ai-disclaimer")
      );
    }
        if (scanId) {
      content.append(element("p", data.saved
        ? `AI advice saved for scan #${scanId}, finding ${context.position + 1} at ${formatScanTime(data.generated_at)}. Included in AI-Generated Improvement PDF.`
        : (data.warning || "AI advice could not be saved; it will not appear in the AI-Generated Improvement PDF.")));
    } else {
      content.append(element("p", "This result is not associated with a saved scan. AI advice was not saved and cannot appear in an AI-Generated Improvement PDF.", "ai-disclaimer"));
    }
    if (notice) content.append(element("p", notice, "ai-disclaimer"));
    content.append(element("p", data.disclaimer, "ai-disclaimer"));
  } catch (error) {
    if (requestStarted && ollamaState) {
      ollamaState.inference = ollamaState.inference || {};
      ollamaState.inference[selectedModel] = {state: "failed", tested_at: new Date().toISOString(), error: error.message};
      renderAIStatus();
    }
    if (version === analysisVersion) status.textContent = `AI suggestions unavailable: ${error.message} Static analysis still works.${notice ? " " + notice : ""}`;
  } finally {
    aiBusy = false;
    updateAIActions();
  }
}
modelSelect.addEventListener("change", () => { renderAIStatus(); updateAIActions(); });
refreshOllama.addEventListener("click", loadModels);
loadModels();


function formatScanTime(value) {
  if (!value) return "Time not recorded";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "Time unavailable" : date.toLocaleString();
}

async function historyJSON(url) {
  const response = await codepulseFetch(url);
  const data = await response.json();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : `Request failed (HTTP ${response.status}).`);
  return data;
}

function historyNotice(text) {
  const row = document.createElement("tr");
  const cell = element("td", text, "history-empty");
  cell.colSpan = 6;
  row.append(cell);
  document.querySelector("#history-body").replaceChildren(row);
}

function updateHistoryPaging() {
  document.querySelector("#clear-history").disabled = deleteBusy || historyLoading || !historyTotal;
  document.querySelector("#history-previous").disabled = deleteBusy || historyLoading || historyOffset === 0;
  document.querySelector("#history-next").disabled = deleteBusy || historyLoading || historyOffset + historyLimit >= historyTotal;
  document.querySelector("#refresh-history").disabled = deleteBusy || historyLoading;
  document.querySelector("#history").setAttribute("aria-busy", String(historyLoading));
}

async function loadHistory(offset = historyOffset) {
  const version = ++historyVersion;
  historyOffset = offset;
  historyLoading = true;
  updateHistoryPaging();
  const status = document.querySelector("#history-message");
  status.textContent = "Loading saved scans...";
  historyNotice("Loading...");
  try {
    const data = await historyJSON(`/api/scans?limit=${historyLimit}&offset=${offset}&include_summary=true`);
    if (version !== historyVersion) return;
    historyTotal = data.total;
    if (!data.total) historyOffset = 0;
    const totals = data.totals;
    document.querySelector("#saved-history-totals").textContent = totals
      ? `Saved scans: ${totals.saved_scans} / Saved findings: ${totals.saved_findings}. Counts describe saved snapshots, not unique projects.`
      : `Saved scans: ${data.total} / Saved findings: unavailable.`;
    if (data.total > 0 && offset >= data.total) return loadHistory(Math.floor((data.total - 1) / historyLimit) * historyLimit);
    const body = document.querySelector("#history-body");
    body.replaceChildren();
    data.scans.forEach((scan) => {
      const row = document.createElement("tr");
      const project = element("td", scan.project_name);
      project.title = scan.project_path;
      const coverage = element("td", "");
      coverage.append(element("span", scan.partial ? "Partial" : "Complete", `status ${scan.partial ? "attention" : "complete"}`));
      const action = element("td", "");
      const open = element("button", "Open", "button secondary");
      open.type = "button";
      open.setAttribute("aria-label", `Open scan ${scan.scan_id} for ${scan.project_name}`);
      open.addEventListener("click", () => openScan(scan.scan_id));
      const remove = element("button", "Delete", "button danger history-delete");
      remove.type = "button";
      remove.setAttribute("aria-label", `Delete scan ${scan.scan_id} for ${scan.project_name}`);
      remove.disabled = deleteBusy;
      remove.addEventListener("click", () => requestHistoryDeletion(scan));
      action.append(open, remove);
      row.append(project, element("td", formatScanTime(scan.completed_at)),
        element("td", String(scan.summary.python_files_scanned)), element("td", String(scan.summary.issues_detected)), coverage, action);
      body.append(row);
    });
    if (!data.scans.length) historyNotice("No saved scans yet. Analyze a project to create your first snapshot.");
    status.textContent = data.total ? "Saved scan history loaded." : "No saved scans yet.";
    document.querySelector("#history-range").textContent = data.total
      ? `${offset + 1}-${offset + data.scans.length} of ${data.total} scans` : "0 saved scans";
  } catch (error) {
    if (version !== historyVersion) return;
    historyTotal = 0;
    document.querySelector("#saved-history-totals").textContent = "Saved-history totals unavailable.";
    historyNotice("History could not be loaded. Use Refresh history to try again.");
    status.textContent = `History unavailable: ${error.message}`;
    document.querySelector("#history-range").textContent = "History unavailable";
  } finally {
    if (version === historyVersion) { historyLoading = false; updateHistoryPaging(); }
  }
}

async function openScan(scanId) {
  if (deleteBusy) return;
  pendingScanId = scanId;
  const version = beginResults(`Loading saved scan #${scanId}...`);
  try {
    const snapshot = await historyJSON(`/api/scans/${scanId}`);
    if (version !== analysisVersion) return;
    renderResults(snapshot, {historical: true});
    document.querySelector("#results").scrollIntoView({block: "start"});
  } catch (error) {
    if (version !== analysisVersion) return;
    document.querySelector("#results-description").textContent = `Could not open saved scan: ${error.message}`;
  } finally {
    if (version === analysisVersion) pendingScanId = null;
  }
}

async function reportDownloadBlob(response, format) {
  if (!response.ok) {
    let detail = null;
    try { detail = (await response.json()).detail; } catch { /* Non-JSON failures still need useful feedback. */ }
    if (typeof detail === "string") throw new Error(detail);
    const status = response.status;
    if (status === 401) throw new Error("Your session expired. Sign in again to download saved reports.");
    if (status === 403) throw new Error("Access denied (HTTP 403). Use the signed-in local dashboard.");
    throw new Error(`Report request failed (HTTP ${status || "unknown"}). No file was downloaded; try again when the server is available.`);
  }
  if (response.redirected) throw new Error("The report request was redirected instead of returning a report. Sign in again and reopen the saved scan.");
  const blob = await response.blob();
  if (!blob.size) throw new Error("The server returned an empty report. No file was downloaded.");
  if (format === "pdf") {
    const mime = (response.headers?.get("Content-Type") || blob.type || "").split(";")[0].trim().toLowerCase();
    if (mime !== "application/pdf") {
      throw new Error("The server did not return a PDF report. Sign in again or reload the dashboard; no file was downloaded.");
    }
    const header = await blob.slice(0, 5).text();
    const trailer = await blob.slice(-1024).text();
    if (header !== "%PDF-" || !trailer.trimEnd().endsWith("%%EOF")) {
      throw new Error("The PDF response was invalid or incomplete. No file was downloaded; try the report again.");
    }
  }
  return blob;
}


async function downloadReport(scanId, aiReport = false) {
  if (deleteBusy) return;

  if (!scanId) {
    document.querySelector("#report-status").textContent =
      "Open a saved scan before downloading a report.";
    return;
  }

  if (reportBusy) return;

  reportBusy = true;
  const status = document.querySelector("#report-status");

  document.querySelectorAll("#report-controls button").forEach((button) => {
    button.disabled = true;
  });

  const label = aiReport
    ? "AI-Generated Improvement PDF"
    : "Static Analysis PDF";

  const endpoint = aiReport
    ? `/api/scans/${scanId}/ai-report`
    : `/api/scans/${scanId}/report?format=pdf`;

  const filename = aiReport
    ? `codepulse-scan-${scanId}-ai-improvement.pdf`
    : `codepulse-scan-${scanId}.pdf`;

  status.textContent = `Preparing ${label}...`;

  try {
    const response = await codepulseFetch(endpoint);
    const blob = await reportDownloadBlob(response, "pdf");
    const url = URL.createObjectURL(blob);
    const link = element("a", "Download report");

    link.href = url;
    link.download = filename;
    document.body.append(link);

    try {
      link.click();
    } finally {
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }

    if (activeScanId === scanId) {
      status.textContent =
        `${label} download requested for scan #${scanId}. Check your browser's downloads.`;
    }
  } catch (error) {
    if (activeScanId === scanId) {
      status.textContent = `Report unavailable: ${error.message}`;
    }
  } finally {
    reportBusy = false;

    document.querySelectorAll("#report-controls button").forEach((button) => {
      button.disabled = false;
    });
  }
}


document.querySelector("#refresh-history").addEventListener("click", () => loadHistory());
document.querySelector("#history-previous").addEventListener("click", () => loadHistory(Math.max(0, historyOffset - historyLimit)));
document.querySelector("#history-next").addEventListener("click", () => loadHistory(historyOffset + historyLimit));
loadHistory(0);

document.querySelector("#download-pdf").addEventListener("click", () => downloadReport(activeScanId));
document.querySelector("#download-ai-pdf").addEventListener("click", () => downloadReport(activeScanId, true));



async function loadEvaluation() {
  const button = document.querySelector("#run-evaluation");
  if (button.disabled) return;

  const status = document.querySelector("#evaluation-status");
  const content = document.querySelector("#evaluation-results");

  button.disabled = true;
  content.hidden = true;
  status.textContent = "Evaluating included fixtures locally...";

  try {
    const data = await historyJSON("/api/evaluation");
    const format = (value) =>
      value === null ? "Unavailable" : value.toFixed(3);

    content.replaceChildren(
      element(
        "p",
        `${data.sample_size} synthetic fixtures; ${data.classification_units} fixture/rule classification units.`
      )
    );

    // Main benchmark metric: fixture/rule classification
    const metrics = data.classification;

    content.append(
      element("h3", "Fixture/rule classification"),
      element(
        "p",
        `TP: ${metrics.tp} / FP: ${metrics.fp} / FN: ${metrics.fn} / TN: ${metrics.tn === null ? "Unavailable" : metrics.tn}`
      ),
      element(
        "p",
        `Precision: ${format(metrics.precision)} / Recall: ${format(metrics.recall)} / F1: ${format(metrics.f1)}`
      )
    );

    content.append(
      element("p", data.matching),
      element("p", data.limitation),
      element(
        "small",
        `Dataset ${data.dataset_version}; SHA-256 ${data.dataset_sha256}`
      )
    );

    if (data.comparison) {
      content.append(
        element("h3", "Current vs documented reference"),
        element("p", data.comparison.explanation)
      );

      function metricTable(rows) {
        const table = document.createElement("table");
        const head = document.createElement("tr");

        [
          "SYSTEM",
          "TP",
          "FP",
          "FN",
          "TN",
          "PRECISION",
          "RECALL",
          "F1"
        ].forEach((text) => head.append(element("th", text)));

        const thead = document.createElement("thead");
        thead.append(head);
        table.append(thead);

        const body = document.createElement("tbody");

        rows.forEach(([label, values]) => {
          const row = document.createElement("tr");
          row.append(element("td", label));

          ["tp", "fp", "fn", "tn"].forEach((key) =>
            row.append(
              element(
                "td",
                values[key] === null ? "Unavailable" : String(values[key])
              )
            )
          );

          ["precision", "recall", "f1"].forEach((key) =>
            row.append(element("td", format(values[key])))
          );

          body.append(row);
        });

        table.append(body);

        const scroll = element("div", "", "table-scroll");
        scroll.append(table);
        return scroll;
      }

      const overall = [];
      

      for (const [system, result] of Object.entries(data.comparison.systems)) {
        // Overall fixture/rule classification only
        overall.push([system, result.classification]);


        // Preserve false-positive and false-negative details
        const mistakes = document.createElement("details");

        mistakes.append(
          element(
            "summary",
            `${system}: false positives and false negatives`
          )
        );

        const list = document.createElement("ul");

        for (const [kind, entries] of Object.entries(result.errors)) {
          entries.forEach((entry) =>
            list.append(
              element(
                "li",
                `${kind}: ${entry.case} / ${entry.issue_type}:${entry.line} - ${entry.label_reason}`
              )
            )
          );
        }

        if (!list.children.length) {
          list.append(element("li", "No mismatches on these fixtures."));
        }

        mistakes.append(list);
        content.append(mistakes);
      }

      // Overall comparison table
      content.append(metricTable(overall));


      content.append(
        element(
          "p",
          `${data.positive_fixtures} rule-positive fixtures / ${data.negative_fixtures} negative fixtures. Balance is at fixture level, not at every rule pair.`
        )
      );

      // Runtime comparison
      content.append(
        element("h3", "Measured fixture runtime"),
        element("p", data.timing.protocol)
      );

      for (const [system, time] of Object.entries(data.timing.systems)) {
        content.append(
          element(
            "p",
            `${system}: mean ${time.mean_seconds.toFixed(6)} seconds (${data.timing.repeats} measured repeats; min ${time.min_seconds.toFixed(6)}, max ${time.max_seconds.toFixed(6)}).`
          )
        );
      }

      content.append(
        element(
          "small",
          `Python ${data.environment.python} / ${data.environment.platform}; detector SHA-256 ${data.detector_sha256}; reference SHA-256 ${data.reference_sha256}`
        )
      );
    }

    content.hidden = false;
    status.textContent =
      "Measured on the included fixtures. No AI or user-project scan was requested.";

  } catch (error) {
    status.textContent = `Evaluation unavailable: ${error.message}`;
  } finally {
    button.disabled = false;
  }
}

document.querySelector("#run-evaluation").addEventListener("click", loadEvaluation);



function requestHistoryDeletion(scan = null) {
  const status = document.querySelector("#deletion-message");
  if (deleteBusy || aiBusy || reportBusy || form.hasAttribute("aria-busy")) {
    status.textContent = "Wait for the current analysis, AI suggestion or download to finish before deleting history.";
    return;
  }
  deleteSelection = scan;
  document.querySelector("#delete-history-title").textContent = scan ? "Delete this saved scan?" : "Clear all saved history?";
  document.querySelector("#delete-history-description").textContent = scan
    ? `${scan.project_name} / scan #${scan.scan_id} / ${formatScanTime(scan.completed_at)}`
    : `Remove all saved scans (currently ${historyTotal}). This also includes scans saved before confirmation completes.`;
  document.querySelector("#clear-history-confirmation").hidden = !!scan;
  document.querySelector("#delete-confirmation").value = "";
  document.querySelector("#confirm-history-delete").disabled = !scan;
  document.querySelector("#delete-history-dialog").showModal();
}
document.querySelector("#delete-confirmation").addEventListener("input", () => {
  document.querySelector("#confirm-history-delete").disabled = document.querySelector("#delete-confirmation").value !== "DELETE ALL HISTORY";
});
document.querySelector("#cancel-history-delete").addEventListener("click", () => document.querySelector("#delete-history-dialog").close());
document.querySelector("#clear-history").addEventListener("click", () => requestHistoryDeletion());
document.querySelector("#delete-history-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (deleteBusy) return;
  const selected = deleteSelection;
  if (!selected && document.querySelector("#delete-confirmation").value !== "DELETE ALL HISTORY") return;
  if (aiBusy || reportBusy || form.hasAttribute("aria-busy")) return;
  deleteBusy = true;
  document.dispatchEvent(new CustomEvent("codepulse:history-changing"));
  // Invalidate pending history/open/suggestion responses before sending a mutation.
  ++historyVersion;
  ++analysisVersion;
  const displayed = activeScanId;
  const opening = pendingScanId;
  document.querySelector("#delete-history-dialog").close();
  document.querySelector("#analyze-button").disabled = true;
  document.querySelectorAll(".history-delete").forEach(button => { button.disabled = true; });
  updateHistoryPaging();
  const status = document.querySelector("#deletion-message");
  status.textContent = "Deleting saved history...";
  try {
    const response = await codepulseFetch(selected ? `/api/scans/${selected.scan_id}` : "/api/scans", {
      method: "DELETE", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({confirmation: selected ? "DELETE SCAN" : "DELETE ALL HISTORY"})
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "History deletion failed.");
    if (!selected || selected.scan_id === displayed || selected.scan_id === opening) {
      beginResults("The saved scan was deleted. Open another saved scan or analyze a project.");
      document.querySelector("#findings-body").replaceChildren();
      document.querySelector("#ai-content").replaceChildren();
      document.querySelector("#scan-summary").replaceChildren();
    }
    status.textContent = `Deleted ${data.deleted_count} saved scan${data.deleted_count === 1 ? "" : "s"}. Source files, accounts and downloaded reports were not changed.`;
  } catch (error) {
    status.textContent = `Deletion not confirmed: ${error.message} Refresh history to check the current saved records before trying again.`;
  } finally {
    deleteBusy = false;
    pendingScanId = null;
    document.dispatchEvent(new CustomEvent("codepulse:history-changed"));
    document.querySelector("#analyze-button").disabled = false;
    await loadHistory(historyOffset);
  }
});
