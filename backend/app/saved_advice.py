"""Pure validation/identity helpers for advisory responses. No filesystem or AI calls."""
import hashlib
import json
from pydantic import ConfigDict, Field
from .ollama_client import Suggestion


class SavedResponse(Suggestion):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=1, max_length=200)
    disclaimer: str = Field(min_length=1, max_length=2000)


def validate_response(response):
    # Validate without normalizing/replacing the original response strings.
    SavedResponse.model_validate(response)
    return response


def fingerprint(scan_id, position, finding):
    original = {name: finding[name] for name in ("file", "line", "severity", "issue_type", "certainty", "explanation")}
    content = json.dumps(dict(scan_id=scan_id, position=position, finding=original),
                         ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def request_finding(finding):
    """Bound only the prompt copy; the complete immutable finding stays in history."""
    result = dict(finding)
    suffix = "\n[TRUNCATED EXCERPT: remaining diagnostic text omitted for the AI input limit. Do not assume omitted context.]"
    text = result["explanation"]
    truncated = len(text) > 3000
    if truncated:
        excerpt = text[:3000-len(suffix)]
        boundary = max(excerpt.rfind(" "), excerpt.rfind("\n"))
        if boundary > len(excerpt)/2:
            excerpt = excerpt[:boundary]
        result["explanation"] = excerpt + suffix
    return result, truncated
