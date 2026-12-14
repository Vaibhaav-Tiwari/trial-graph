# ckd_criteria_v4.json: the cited file and the file the graph was written from

The cited file is sha256 `a6cdb6da...` (normalizer.git_commit `ae957c4`). The CKD graph was written from sha256 `be2c8075...` (`c99d441`). They differ only in `normalizer.git_commit`, `generated_at`, and the refusal-reason text of one unparsed clause. Every parsed criterion, every parse status and the summary are identical, so the graph content is the same. Both files are in trial-graph-6's artifact store; neither is in this repository (6.8 MB).

Check output:

```
a sha256 be2c80754593e577adec74586d7bb788c22f8c985bc33fac71951feb755d37ac
b sha256 a6cdb6dad09314fa44e782e0b339e32527264e2402fa0eeb7815240d7c3ed8c1
normalizer.git_commit c99d441 -> ae957c4
generated_at 2026-12-14T20:30:32+00:00 -> 2026-12-14T20:33:48+00:00
summary identical: True
normalizer fields that differ: ['git_commit']
same clause keys: True 16460
clauses that differ in any field: 1
clauses whose parse_status or criteria differ: 0
   ('NCT07498335', 'exclusion', 35) reason 'guard: operator contradicts clause' -> 'guard: negated exclusion'
```

Script:

```python
"""Compare two criteria files: which fields differ, and whether any parsed criterion or parse status differs."""
import hashlib, json, sys
a_path, b_path = sys.argv[1], sys.argv[2]
a, b = (json.load(open(p)) for p in (a_path, b_path))
sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()
print("a sha256", sha(a_path)); print("b sha256", sha(b_path))
print("normalizer.git_commit", a["normalizer"].get("git_commit"), "->", b["normalizer"].get("git_commit"))
print("generated_at", a["generated_at"], "->", b["generated_at"])
print("summary identical:", a["summary"] == b["summary"])
na, nb = a["normalizer"], b["normalizer"]
print("normalizer fields that differ:", sorted(k for k in set(na) | set(nb) if na.get(k) != nb.get(k)))
key = lambda x: (x["nct_id"], x["kind"], x["index"])
da, db = {key(x): x for x in a["clauses"]}, {key(x): x for x in b["clauses"]}
print("same clause keys:", set(da) == set(db), len(da))
diff = [k for k in da if da[k] != db.get(k)]
print("clauses that differ in any field:", len(diff))
print("clauses whose parse_status or criteria differ:",
      sum(1 for k in diff if (da[k]["parse_status"], da[k]["criteria"]) != (db[k]["parse_status"], db[k]["criteria"])))
for k in diff:
    for f in sorted(set(da[k]) | set(db[k])):
        if da[k].get(f) != db[k].get(f):
            print("  ", k, f, repr(da[k].get(f)), "->", repr(db[k].get(f)))
```
