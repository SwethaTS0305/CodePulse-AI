"""Bounded, read-only Python analysis. Never imports or executes scanned code."""
import ast
from collections import Counter
import io
import os
from pathlib import Path
import re
import symtable
import tokenize

SKIP = {".git", ".venv", "venv", "node_modules", "__pycache__", "self-healing-ai"}
MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_BYTES = 10 * 1024 * 1024
MAX_FILES = 500
MAX_ENTRIES = 20000
MAX_FINDINGS = 2000


def blocked(path):
    return any(part.lower() == "self-healing-ai" for part in path.parts)


def project_directory(value):
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("Enter an absolute local project folder path.")
    # Check the lexical path before any filesystem access.
    if blocked(path):
        raise ValueError("Analysis of self-healing-ai is excluded.")
    try:
        resolved = path.resolve(strict=True)
        if blocked(resolved):
            raise ValueError("Analysis of self-healing-ai is excluded.")
        if not resolved.is_dir():
            raise ValueError("The project path must be a folder, not a file.")
        with os.scandir(resolved):
            pass
    except (OSError, RuntimeError) as exc:
        raise ValueError("Folder does not exist or cannot be accessed.") from exc
    return resolved


def used_imports(tree, source):
    """Use symbol-table scope boundaries, retaining conservative export handling."""
    module = symtable.symtable(source, "<analysis>", "exec")
    used = set()
    exported = set()
    annotations = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == "__all__" for t in targets):
                if isinstance(node.value, (ast.List, ast.Tuple, ast.Set)):
                    exported.update(n.value for n in node.value.elts if isinstance(n, ast.Constant) and isinstance(n.value, str))
        annotation = getattr(node, "annotation", None)
        if annotation is None and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            annotation = node.returns
        if annotation is not None:
            for part in ast.walk(annotation):
                if isinstance(part, ast.Constant) and isinstance(part.value, str):
                    annotations.update(re.findall(r"[A-Za-z_]\w*", part.value))

    def referenced(table, name):
        try:
            if table.lookup(name).is_referenced():
                return True
        except KeyError:
            pass
        for child in table.get_children():
            try:
                symbol = child.lookup(name)
            except KeyError:
                continue
            resolves_here = symbol.is_global() if table.get_type() == "module" else symbol.is_free()
            if resolves_here and referenced(child, name):
                return True
        return False

    class Imports(ast.NodeVisitor):
        table = module

        def visit_FunctionDef(self, node):
            self.visit_scope(node)

        visit_AsyncFunctionDef = visit_FunctionDef
        visit_ClassDef = visit_FunctionDef

        def visit_scope(self, node):
            previous = self.table
            matches = [t for t in previous.get_children() if t.get_name() == node.name and t.get_lineno() == node.lineno]
            if not matches:
                return
            self.table = matches[0]
            for statement in node.body:
                self.visit(statement)
            self.table = previous

        def visit_Import(self, node):
            for alias in node.names:
                bound = alias.asname or (alias.name.split(".")[0] if isinstance(node, ast.Import) else alias.name)
                if referenced(self.table, bound) or bound in annotations or (self.table is module and bound in exported):
                    used.add((node.lineno, bound))

        visit_ImportFrom = visit_Import

    Imports().visit(tree)
    return used


def analyze_project(value):
    root = project_directory(value)
    findings, skipped, warnings = [], [], []
    scanned = lines = total_bytes = entries = 0
    partial = False

    def issue(file, line, severity, kind, explanation, certainty):
        nonlocal partial
        if len(findings) >= MAX_FINDINGS:
            partial = True
            return
        findings.append(dict(file=file, line=line, severity=severity,
                             issue_type=kind, explanation=explanation, certainty=certainty))

    def walk_error(error):
        warnings.append("A directory could not be read; results are incomplete.")

    for directory, dirs, files in os.walk(root, followlinks=False, onerror=walk_error):
        folder = Path(directory)
        entries += len(dirs) + len(files)
        if entries > MAX_ENTRIES:
            partial = True
            warnings.append("Directory entry limit reached.")
            break
        # Junctions and symbolic links must not take the scan outside the chosen root.
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP
                         and not (folder / d).is_symlink()
                         and not (folder / d).is_junction())
        for name in sorted(files):
            if not name.lower().endswith(".py"):
                continue
            if scanned >= MAX_FILES or total_bytes >= MAX_TOTAL_BYTES or partial:
                partial = True
                break
            path = folder / name
            relative = path.relative_to(root).as_posix()
            try:
                if path.is_symlink() or path.is_junction():
                    skipped.append(dict(file=relative, reason="Links are not scanned."))
                    continue
                resolved = path.resolve(strict=True)
                if not resolved.is_relative_to(root) or blocked(resolved):
                    skipped.append(dict(file=relative, reason="Outside the allowed project."))
                    continue
                if not resolved.is_file():
                    skipped.append(dict(file=relative, reason="Not a regular file."))
                    continue
                with resolved.open("rb") as stream:
                    raw = stream.read(MAX_FILE_BYTES + 1)
                if len(raw) > MAX_FILE_BYTES:
                    skipped.append(dict(file=relative, reason="File exceeds 512 KiB."))
                    continue
                if total_bytes + len(raw) > MAX_TOTAL_BYTES:
                    partial = True
                    warnings.append("Total scan byte limit reached.")
                    break
                total_bytes += len(raw)
                encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
                source = raw.decode(encoding)
            except (OSError, UnicodeError, SyntaxError, RuntimeError, ValueError):
                skipped.append(dict(file=relative, reason="Unable to read or decode Python source."))
                continue
            scanned += 1
            lines += len(source.splitlines())
            try:
                for token in tokenize.generate_tokens(io.StringIO(source).readline):
                    if token.type == tokenize.COMMENT:
                        for match in re.finditer(r"\b(TODO|FIXME)\b", token.string, re.I):
                            tag = match.group(1).upper()
                            issue(relative, token.start[0], "info", tag.lower(),
                                  f"{tag} comment: {token.string.lstrip('# ').strip()}", "observation")
            except (tokenize.TokenError, IndentationError, SyntaxError):
                pass  # The parser below supplies the syntax diagnostic.
            try:
                tree = ast.parse(source, filename=relative)
                # Compile an AST only, without execution, to catch invalid context
                # such as 'return' outside a function that ast.parse accepts.
                compile(tree, relative, "exec")
            except SyntaxError as exc:
                issue(relative, exc.lineno, "error", "syntax_error", exc.msg, "confirmed")
                continue
            except (ValueError, RecursionError, MemoryError):
                skipped.append(dict(file=relative, reason="Parser resource or source limit reached."))
                continue
            used = used_imports(tree, source)
            for node in ast.walk(tree):
                if isinstance(node, ast.ExceptHandler) and node.type is None:
                    issue(relative, node.lineno, "warning", "bare_except",
                          "Bare except catches all exceptions, including interruptions. Prefer specific exception types.", "heuristic")
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                        continue
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        bound = alias.asname or (alias.name.split(".")[0] if isinstance(node, ast.Import) else alias.name)
                        if (node.lineno, bound) not in used:
                            issue(relative, node.lineno, "warning", "unused_import",
                                  f"Import '{bound}' has no detected name use. Review before removing: exports, dynamic access, and side effects may require it.", "heuristic")
        if partial:
            break
    if partial:
        warnings.append("Scan limit reached; results are partial.")
    severities = dict.fromkeys(("error", "warning", "info"), 0)
    severities.update(Counter(item["severity"] for item in findings))
    recommendations = []
    kinds = {item["issue_type"] for item in findings}
    if "syntax_error" in kinds:
        recommendations.append("Fix confirmed syntax errors first, then run analysis again.")
    if "unused_import" in kinds:
        recommendations.append("Review unused-import heuristics; preserve deliberate exports and import side effects.")
    if "bare_except" in kinds:
        recommendations.append("Replace bare except blocks with the specific exceptions you expect.")
    if kinds & {"todo", "fixme"}:
        recommendations.append("Review TODO and FIXME comments and turn outstanding work into tasks.")
    if skipped or warnings:
        recommendations.append("Review skipped files and warnings; this scan does not cover the entire project.")
    if not findings:
        recommendations.append("No findings in scanned files. This is a basic static check, not a guarantee of correctness or security.")
    return dict(project_path=str(root), summary=dict(python_files_scanned=scanned,
                total_lines_scanned=lines, issues_detected=len(findings), severity=severities,
                skipped_files=len(skipped), partial=partial or bool(warnings) or bool(skipped)),
                findings=findings, skipped_files=skipped, warnings=warnings,
                recommendations=recommendations,
                limitations=["Unused imports use symbol-table scopes with conservative annotation/export handling; dynamic uses and rebinding can still cause missed findings or false positives.",
                              "No project code is executed or changed. Only .py files are checked.",
                              "Limits: 500 files, 512 KiB/file, 10 MiB source, 20,000 directory entries, 2,000 findings."])
