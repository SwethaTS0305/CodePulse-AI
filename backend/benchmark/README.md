# Stage 6 controlled research validation

Datasets: synthetic-v1 is the unchanged 18-case Stage 5 archive in labels-v1.json;
synthetic-v2 in labels.json has 40 fixtures (20 positive, 20 negative) and 200
fixture/rule pairs. Every v2 case has a rationale and five per-rule label reasons;
every positive location has a reason. Labels are authored independently of
predictions. Original source fixtures and analyzer code are unchanged.

Rules: syntax_error, unused_import, todo, fixme, bare_except. Positives are
supported rule occurrences, not necessarily runtime defects. Invalid syntax
prevents secondary AST-only labels; comment markers remain lexical. Wildcard
imports are not enumerated. Intentional exports and quoted type annotations are
negative for unused-import labeling. Conditional branch reachability is not
inferred. globals()["name"] is an intentional use; an overwritten import binding
is unused under this declared policy. These borderline decisions are visible.

Matching: classification uses one boolean per fixture/rule pair. Exact location
uses (rule, 1-based line) within a fixture. Duplicate findings count once. A wrong
line is FP+FN for localization, even if classification is TP. Exact-location TN
is undefined, not zero. Precision=TP/(TP+FP), recall=TP/(TP+FN),
F1=2TP/(2TP+FP+FN); zero denominators produce null/Unavailable.

No versioned historical baseline is available in this project folder. The
filewide-reference-v1 implementation in app/reference_rules.py is an independent
REFERENCE, not a reconstructed historical release. It uses file-wide AST Name
loads plus substring matches in any string literal to suppress unused imports.
It has no lexical scope or assignment-order resolution. The remaining rules use
AST parse/compile and tokenized comments. Both systems receive identical source,
labels and matching rules. No training or learned model is involved.

Known current errors remain documented, not silently repaired:
- Rebinding: symtable tracks whether a name is referenced, not which assignment
  supplied its value. The os import is missed after os=1; the alias variation is
  another FN. A complete fix requires definition/use and control-flow policy.
- Dynamic globals(): imported module usage occurs via a string dictionary key,
  not an AST Name load; current annotation/export-only string handling misses it.
  Broad string suppression would hide unrelated text such as 'most things'.
- Nested global lookup: the current recursive helper follows free variables
  through intermediate functions but not deeper global references. The new
  nested_global_use negative exposes this FP. No production rule changes were
  made; the cases now serve as explicit regression measurements for future work.

Run from project root:

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s backend/tests -v
.\.venv\Scripts\python.exe -B backend/app/evaluation.py
.\.venv\Scripts\python.exe -B backend/app/evaluation.py --dataset synthetic-v1 --repeats 3
```

The default command evaluates v2 with one unmeasured warm-up per fixture/system
and three measured repetitions. perf_counter times include each system's source
read, parse and rule processing; fixture creation and label loading are excluded.
Measured system order alternates. Output includes samples, mean/min/max seconds,
Python/platform, dataset/source SHA-256s and detailed mismatches. Runtime varies
with hardware, filesystem, antivirus and load. The reference omits production
scan safeguards; these tiny-file timings are descriptive, not speedup claims or
production-equivalent throughput comparisons.

measured_results.json is actual output from the documented default command.
It is a measurement artifact, never the backend's data source. API evaluations
are recomputed on demand and never write user scan history or call Ollama.
No fixture is imported/executed: only AST/token analysis of temporary copies.

The benchmark is small and curated, not a held-out real-world dataset. Fixture
balance (20/20) does not mean every rule is balanced (21 of 200 pairs positive).
Do not infer real-project defect prediction accuracy, calibrated risk, or code
repair from these measurements. Risk scoring remains an unchanged heuristic.
