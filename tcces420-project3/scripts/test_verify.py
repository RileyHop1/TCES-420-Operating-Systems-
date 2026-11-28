#!/usr/bin/env python3
"""
Negative tests for scripts/verify.py.

Usage:
    python3 scripts/test_verify.py output.txt [--out-dir results/corrupted]

Takes a known-good scheduler log, confirms verify.py accepts it, then
produces deliberately corrupted copies and confirms verify.py rejects
each one with a nonzero exit code AND reports the expected failure
category. Corrupted logs and each verifier report are written to
--out-dir for inspection.

Only the log files are corrupted; the C scheduler is never modified.
Standard library only.
"""

import argparse
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
VERIFY = os.path.join(HERE, "verify.py")
sys.path.insert(0, HERE)
from verify import CATEGORIES  # noqa: E402

FIELD_RE = re.compile(r"([a-z_]+)=([A-Za-z0-9_]+)")
TAG_RE = re.compile(r"^\[([A-Z]+)\]")


def info(line):
    m = TAG_RE.match(line)
    f = dict(FIELD_RE.findall(line))
    f["_tag"] = m.group(1) if m else None
    return f


def find(lines, pred, start=0):
    for i in range(start, len(lines)):
        f = info(lines[i])
        if pred(f):
            return i, f
    raise LookupError("no matching line for mutation")


def same_job(f, owner, job):
    return f.get("owner") == owner and f.get("job") == job


def job_lines(lines, owner, job):
    return [i for i, l in enumerate(lines) if same_job(info(l), owner, job)]


def sub(line, key, value):
    return re.sub(r"\b%s=[A-Za-z0-9_]+" % key, "%s=%s" % (key, value), line, count=1)


# ----------------------------------------------------------- mutations
# Each returns (new_lines, description).

def m_duplicate_phase(L):
    i, f = find(L, lambda f: f.get("event") == "EXECUTE" and f.get("phase") == "3")
    return L[:i + 1] + [L[i]] + L[i + 1:], \
        "duplicated EXECUTE phase 3 of owner=%s job=%s (line %d)" % (f["owner"], f["job"], i + 1)


def m_missing_phase(L):
    i, f = find(L, lambda f: f.get("event") == "EXECUTE" and f.get("phase") == "3")
    return L[:i] + L[i + 1:], \
        "deleted EXECUTE phase 3 of owner=%s job=%s (line %d)" % (f["owner"], f["job"], i + 1)


def m_out_of_order(L):
    # Swap the execution order of phases 2 and 3 of one job.
    i, f = find(L, lambda f: f.get("event") == "EXECUTE" and f.get("phase") == "2")
    j, _ = find(L, lambda g: same_job(g, f["owner"], f["job"])
                and g.get("event") == "EXECUTE" and g.get("phase") == "3", i)
    L = list(L)
    L[i], L[j] = sub(L[i], "phase", "3"), sub(L[j], "phase", "2")
    return L, "swapped phase numbers 2<->3 of owner=%s job=%s (lines %d, %d)" \
        % (f["owner"], f["job"], i + 1, j + 1)


def m_invalid_transition(L):
    i, f = find(L, lambda f: f.get("event") == "TRANSITION" and f.get("to") == "IO")
    L = list(L)
    L[i] = sub(L[i], "to", "CPU")
    return L, "changed TRANSITION to=IO -> to=CPU for owner=%s job=%s (line %d)" \
        % (f["owner"], f["job"], i + 1)


def m_premature_completion(L):
    i, f = find(L, lambda f: f.get("event") == "TRANSITION" and f.get("phase") == "3")
    L = list(L)
    L[i] = "[%s] owner=%s job=%s event=COMPLETE phase=3 total=%s from=%s to=FINISHED" \
        % (f["_tag"], f["owner"], f["job"], f["total"], f["from"])
    return L, "replaced TRANSITION after phase 3 with COMPLETE for owner=%s job=%s (line %d)" \
        % (f["owner"], f["job"], i + 1)


def m_incorrect_ownership(L):
    i, f = find(L, lambda f: f.get("event") == "FREE")
    wrong = str((int(f["owner"]) + 1) % 4)
    L = list(L)
    L[i] = sub(L[i], "reclaimer", wrong)
    return L, "FREE of owner=%s job=%s attributed to reclaimer=%s (line %d)" \
        % (f["owner"], f["job"], wrong, i + 1)


def m_missing_reclamation(L):
    i, f = find(L, lambda f: f.get("event") == "FREE")
    return L[:i] + L[i + 1:], \
        "deleted FREE of owner=%s job=%s (line %d)" % (f["owner"], f["job"], i + 1)


def m_duplicate_reclamation(L):
    i, f = find(L, lambda f: f.get("event") == "FREE")
    return L[:i + 1] + [L[i]] + L[i + 1:], \
        "duplicated FREE of owner=%s job=%s (line %d)" % (f["owner"], f["job"], i + 1)


def m_truncated(L):
    text = "\n".join(L) + "\n"
    cut = int(len(text) * 0.6)
    # Cut mid-line to simulate a crash during output.
    while text[cut] == "\n":
        cut += 1
    return text[:cut], "truncated output at byte %d of %d (mid-line)" % (cut, len(text))


def m_wrong_worker(L):
    i, f = find(L, lambda f: f.get("event") == "EXECUTE" and f.get("type") == "CPU")
    L = list(L)
    L[i] = L[i].replace("[CPU]", "[IO]", 1)
    return L, "CPU phase of owner=%s job=%s logged by IO worker (line %d)" \
        % (f["owner"], f["job"], i + 1)


def m_not_cpu_first(L):
    i, f = find(L, lambda f: f.get("event") == "EXECUTE" and f.get("phase") == "1")
    L = list(L)
    L[i] = sub(L[i], "type", "IO")
    return L, "first phase of owner=%s job=%s relabelled type=IO (line %d)" \
        % (f["owner"], f["job"], i + 1)


def m_exec_before_submit(L):
    i, f = find(L, lambda f: f.get("event") == "SUBMIT")
    j, _ = find(L, lambda g: same_job(g, f["owner"], f["job"]) and g.get("event") == "EXECUTE")
    L = list(L)
    line = L.pop(i)
    L.insert(j, line)   # j shifted down by one after pop -> lands after EXECUTE
    return L, "moved SUBMIT of owner=%s job=%s after its first EXECUTE" % (f["owner"], f["job"])


def m_duplicate_completion(L):
    i, f = find(L, lambda f: f.get("event") == "COMPLETE")
    return L[:i + 1] + [L[i]] + L[i + 1:], \
        "duplicated COMPLETE of owner=%s job=%s (line %d)" % (f["owner"], f["job"], i + 1)


def m_premature_free(L):
    i, f = find(L, lambda f: f.get("event") == "FREE")
    s, _ = find(L, lambda g: same_job(g, f["owner"], f["job"]) and g.get("event") == "SUBMIT")
    L = list(L)
    line = L.pop(i)
    L.insert(s + 1, line)
    return L, "moved FREE of owner=%s job=%s to directly after its SUBMIT" % (f["owner"], f["job"])


def m_malformed(L):
    mid = len(L) // 2
    return L[:mid] + ["[CPU] Job 3 executing for 2 seconds"] + L[mid:], \
        "inserted legacy-format line at line %d" % (mid + 1)


def m_execute_after_free(L):
    i, f = find(L, lambda f: f.get("event") == "FREE")
    k, _ = find(L, lambda g: same_job(g, f["owner"], f["job"])
                and g.get("event") == "EXECUTE" and g.get("phase") == "5")
    return L[:i + 1] + [L[k]] + L[i + 1:], \
        "replayed final EXECUTE of owner=%s job=%s after its FREE" % (f["owner"], f["job"])


# (name, mutation, expected category keys -- at least one must be reported)
CASES = [
    ("duplicate_phase",        m_duplicate_phase,        ["duplicate_phase"]),
    ("missing_phase",          m_missing_phase,          ["missing_phase"]),
    ("incorrect_ordering",     m_out_of_order,           ["out_of_order"]),
    ("invalid_transition",     m_invalid_transition,     ["invalid_transition"]),
    ("premature_completion",   m_premature_completion,   ["premature_complete"]),
    ("incorrect_ownership",    m_incorrect_ownership,    ["wrong_owner_free"]),
    ("missing_reclamation",    m_missing_reclamation,    ["not_reclaimed"]),
    ("duplicate_reclamation",  m_duplicate_reclamation,  ["duplicate_free"]),
    ("truncated_output",       m_truncated,              ["unfinished", "lifecycle_markers", "malformed"]),
    ("incorrect_worker_type",  m_wrong_worker,           ["wrong_worker"]),
    ("not_cpu_first",          m_not_cpu_first,          ["not_cpu_first"]),
    ("execute_before_submit",  m_exec_before_submit,     ["exec_before_submit"]),
    ("duplicate_completion",   m_duplicate_completion,   ["duplicate_complete"]),
    ("free_before_completion", m_premature_free,         ["premature_free"]),
    ("malformed_event",        m_malformed,              ["malformed"]),
    ("execute_after_free",     m_execute_after_free,     ["exec_after_complete"]),
]


def run_verify(path):
    p = subprocess.run([sys.executable, VERIFY, path, "--max-details", "5"],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       universal_newlines=True)
    return p.returncode, p.stdout


def reported(output, cat):
    return ("\n%s (" % CATEGORIES[cat]) in output


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("logfile", help="known-good scheduler log")
    ap.add_argument("--out-dir", default="results/corrupted")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    with open(args.logfile) as fh:
        text = fh.read()
    lines = text.rstrip("\n").split("\n")

    failures = 0
    rc, out = run_verify(args.logfile)
    ok = rc == 0 and "RESULT: ALL CHECKS PASSED" in out
    failures += not ok
    print("[%s] baseline %-24s exit=%d (expected 0)" % ("OK  " if ok else "FAIL", "", rc))

    for name, mutate, expect in CASES:
        result, desc = mutate(lines)
        data = result if isinstance(result, str) else "\n".join(result) + "\n"
        path = os.path.join(args.out_dir, "%s.txt" % name)
        with open(path, "w") as fh:
            fh.write(data)
        rc, out = run_verify(path)
        with open(os.path.join(args.out_dir, "%s.verify.txt" % name), "w") as fh:
            fh.write("# corruption: %s\n# exit code: %d\n\n%s" % (desc, rc, out))
        hit = [c for c in expect if reported(out, c)]
        ok = rc != 0 and bool(hit) and "VERIFICATION FAILED" in out
        failures += not ok
        print("[%s] %-24s exit=%d detected=%-40s %s"
              % ("OK  " if ok else "FAIL", name, rc,
                 ",".join(hit) or "NONE", desc))

    print("\n%d/%d negative-test cases behaved as expected"
          % (len(CASES) + 1 - failures, len(CASES) + 1))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
