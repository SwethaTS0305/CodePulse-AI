# Stage 7: controlled project-level validation

## Scope and permission

No real projects have been supplied or approved: **0 real projects validated**.
Only the three authored fixture trees in this directory are used. They model
project structures; they are synthetic and are not real-world validation evidence.
The Stage 7 request permits small locally authored test fixtures. No external
repositories, arbitrary folders, private projects or original source projects
are scanned. The CLI accepts no external project-path argument.

## Reproduce

From the CodePulse-AI root, in PowerShell:

```powershell
.\.venv\Scripts\python.exe -B backend/app/project_validation.py
.\.venv\Scripts\python.exe -B backend/app/evaluation.py
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v
```

The first command prints a new JSON report. `measured_results.json` is the
recorded Stage 7 run, not a cached value used by the runner. Runtime and generated
timestamp vary; dataset/analyzer SHA-256s identify the measured inputs.
Fixture source is stored as `.txt` and copied to a fresh temporary directory.
An oversized file is generated locally (512 KiB + 1 byte); it is not bundled.
No project program is imported or executed. AST parsing/compilation is static.
Pre/post file hashes enforce that temporary project files remain unchanged.
Neither history persistence nor Ollama is used; reports omit source contents,
source-derived explanations, absolute temporary paths and comment text.

## Procedure and review policy

1. Inspect each fixture definition and the manifest expectations before running.
   Each expected item identifies relative file, rule, line and review category.
2. Materialize one fixture tree per temporary directory. Record Python/platform,
   dataset and analyzer hashes. Time only the analyzer call with perf_counter;
   the parse-attempt observer is included, setup and hash checks are excluded.
3. Record files actually submitted to ast.parse (including syntax failures), rule
   counts, summary, skipped reasons, warnings, exclusions and source immutability.
4. Match exact (relative file, rule, line) against manual expectations. Syntax
   failures are confirmed static defects. Unused imports and bare handlers are
   potential issues, not proven runtime defects. TODO/FIXME are maintenance
   observations. Unmatched findings are reviewed false positives under the
   declared labels; absent expected findings remain explicit missed expectations.
5. Inspect mismatches manually. Do not rewrite expectations just to match output.
   Make production changes only with reproducible evidence and regression tests.
6. Run the full existing suite, separate synthetic benchmark and syntax checks.

## Measured observations

Python 3.13.7; Windows. One measured call per project; no speed generalization.

| Project | Files examined | Findings | Skipped files | Seconds |
| --- | ---: | ---: | ---: | ---: |
| controlled | 2 | 5 | 0 | 0.004252 |
| clean | 2 | 0 | 0 | 0.004264 |
| structured | 4 | 1 | 1 | 0.008181 |

- **controlled**: two files. One confirmed syntax error, two potential issues
  (unused import and bare handler), and two maintenance observations. All five
  manually reviewed expected locations matched; no false positives or misses.
- **clean**: two files in separate directories; used imports and typed functions.
  No supported-rule findings. This is not proof of correctness or security.
- **structured**: four examined files across src, tools and tests, including a
  filename with spaces and deliberate package exports. One false-positive
  unused-import finding for intentional globals() access. One missed unused
  import whose name is overwritten before use. These reproduce documented Stage 6
  limitations, not newly introduced defects. No analyzer changes were made.
  Five excluded directory fixtures are omitted before parsing; the oversized
  file is explicitly skipped, so coverage is correctly marked partial.

The JSON artifact lists every examined relative path, rule count, classification,
skipped-file reason and duration. Excluded directories are not reported as
skipped-file entries by the analyzer; they are separately enumerated here.

## Safety and limitations

Regression tests cover invalid/rooted/traversal fixture paths, invalid scan paths,
undecodable source, count limits, excluded directories, oversize handling, source
immutability and non-execution. Existing security/API/report/Ollama tests are
retained. Native junction creation is not exercised by this procedure; existing
scanner protections remain unchanged. There are no permissioned real-project
observations, independent external reviewers or representative sampling.
This small sample does not establish statistical generalization, calibrated risk,
precision on real projects, or whole-project runtime correctness.

Stage 6 synthetic detector metrics remain separate in backend/benchmark. Stage 7
project observations do not replace, inflate or combine with those metrics.

## Future permissioned real-project procedure (not run)

Obtain explicit approval for each exact root and scope before any directory read.
Agree excluded paths and whether even file names may contain private information.
Do not scan an ancestor or an unapproved linked target. Review a small project
statically and write rule/line expectations before inspecting analyzer predictions;
use a second reviewer when available and document disagreements. Run the local
analyzer only, with existing safeguards and source immutability checks; do not
execute code, save source snippets or involve AI/history automatically. Record
approved project description, reviewed revision/hash policy, coverage, relative
paths only when approved, findings, skips, timing conditions and uncertainties.
Reconcile each warning as a confirmed defect, potential issue, observation or false
positive. Keep observations separate from synthetic benchmark metrics. Large or
private projects require explicit permission and redaction decisions first.

Stage 7 stops here. No Stage 8 implementation is included.

## Executed verification

Full command: `.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v`.
118 tests passed, 0 failures, 0 errors, 0 skipped (18.105 seconds on the initial
complete run). Syntax compilation passed for all 17 application/test Python files.
Existing app, frontend, benchmark and regression files are byte-for-byte unchanged.
New Stage 7 tests total eight. An initial focused run caught a Windows rooted-path
check missing from the new fixture helper; it was fixed before the complete run.

The separate Stage 6 benchmark was rerun: 40 cases, 200 file/rule units; current
TP=19 FP=3 FN=2 TN=176, precision=0.863636, recall=0.904762, F1=0.883721.
Reference TP=16 FP=0 FN=5 TN=179. These are synthetic metrics, not project-sample
accuracy. Three measured repetitions after warmup averaged 0.070294 seconds for
the current analyzer and 0.026391 seconds for the reference on this run.

Stored source fixtures use numbered `.txt` files in manifest-list order, so Git
exclusion rules cannot accidentally drop the simulated .git/.venv test cases.
Their original paths are materialized only inside temporary fixture directories.

Final post-packaging full run: 118 tests passed in 16.300 seconds; 0 failures,
0 errors, 0 skips. Observations were reproduced after fixture relocation, and
all 17 Python files passed a final syntax compilation check.
