"""Documented file-wide reference, NOT a recovered historical release.

Uses file-wide Name loads and substring matches in string literals to suppress
unused-import findings. It intentionally has no lexical scope/rebinding model.
Only the packaged temporary benchmark files are passed to this reference.
"""
import ast
import io
from pathlib import Path
import re
import tokenize

VERSION = "filewide-reference-v1"


def analyze_project(folder):
    findings = []
    files = sorted(Path(folder).glob("*.py"))
    for path in files:
        source = path.read_text(encoding="utf-8-sig")
        def issue(rule, line):
            findings.append(dict(issue_type=rule, line=line))
        try:
            for token in tokenize.generate_tokens(io.StringIO(source).readline):
                if token.type == tokenize.COMMENT:
                    for match in re.finditer(r"\b(TODO|FIXME)\b", token.string, re.I):
                        issue(match.group(1).lower(), token.start[0])
        except (tokenize.TokenError, SyntaxError, IndentationError):
            pass
        try:
            tree = ast.parse(source, filename=path.name)
            compile(tree, path.name, "exec")  # Compile only, never execute.
        except SyntaxError as exc:
            issue("syntax_error", exc.lineno)
            continue
        used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        strings = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.type is None:
                issue("bare_except", node.lineno)
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                    continue
                for alias in node.names:
                    if alias.name == "*":
                        continue
                    name = alias.asname or (alias.name.split(".")[0] if isinstance(node, ast.Import) else alias.name)
                    if name not in used and not any(name in text for text in strings):
                        issue("unused_import", node.lineno)
    return dict(findings=findings, summary=dict(python_files_scanned=len(files), partial=False))
