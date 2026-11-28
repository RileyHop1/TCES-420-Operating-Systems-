#!/usr/bin/env python3
"""
TCES 420 Project 3 -- Scheduler log verifier.

Usage:
    python3 scripts/verify.py output.txt [options]

Reads the scheduler's stdout log and validates every job's lifecycle
independently. A job is identified by the pair (owner, job), because
job IDs are only unique within a submission thread.

Expected log grammar (one event per line, key=value fields):

    [SCHEDULER]  event=START ...
    [SUBMISSION] owner=O job=J event=SUBMIT phases=N to=CPU
    [CPU|IO]     owner=O job=J event=EXECUTE phase=K total=N type=T duration=D
    [CPU|IO]     owner=O job=J event=TRANSITION phase=K total=N from=W to=Q
    [CPU|IO]     owner=O job=J event=COMPLETE phase=K total=N from=W to=FINISHED
    [SUBMISSION] owner=O job=J event=FREE reclaimer=R
    [SCHEDULER]  event=SHUTDOWN status=NORMAL

Per-job lifecycle enforced:

    SUBMIT -> (EXECUTE -> TRANSITION)* -> EXECUTE(final) -> COMPLETE -> FREE

Exit code 0 when every check passes, 1 when any check fails, 2 on usage
or I/O errors.

Log verification is evidence of correct *observed* execution only. It
does not prove the absence of data races or memory leaks.

Standard library only.
"""

import argparse
import re
import sys
from collections import OrderedDict, defaultdict

WORKER_TAGS = ("CPU", "IO")
QUEUES = ("CPU", "IO", "FINISHED")

LINE_RE = re.compile(r"^\[(SCHEDULER|SUBMISSION|CPU|IO)\]((?: [a-z_]+=[A-Za-z0-9_]+)+)$")
FIELD_RE = re.compile(r" ([a-z_]+)=([A-Za-z0-9_]+)")

# Required fields per (tag, event). Extra fields are allowed.
SCHEMA = {
    ("SCHEDULER", "START"): ("event",),
    ("SCHEDULER", "SHUTDOWN"): ("event",),
    ("SUBMISSION", "SUBMIT"): ("owner", "job", "event", "phases", "to"),
    ("SUBMISSION", "FREE"): ("owner", "job", "event", "reclaimer"),
}
for _w in WORKER_TAGS:
    SCHEMA[(_w, "EXECUTE")] = ("owner", "job", "event", "phase", "total", "type", "duration")
    SCHEMA[(_w, "TRANSITION")] = ("owner", "job", "event", "phase", "total", "from", "to")
    SCHEMA[(_w, "COMPLETE")] = ("owner", "job", "event", "phase", "total", "from", "to")

INT_FIELDS = ("owner", "job", "phases", "phase", "total", "duration", "reclaimer")

# Failure categories, in report order. Each maps to a summary label.
CATEGORIES = OrderedDict([
    ("malformed", "Unrecognized or malformed scheduler events"),
    ("lifecycle_markers", "Scheduler START/SHUTDOWN markers"),
    ("duplicate_submit", "Duplicate job submissions"),
    ("exec_before_submit", "Events before job submission"),
    ("not_cpu_first", "Jobs not beginning with a CPU phase"),
    ("phase_count", "Jobs with incorrect phase count"),
    ("duplicate_phase", "Duplicate phase executions"),
    ("missing_phase", "Missing phase executions"),
    ("out_of_order", "Out-of-order phases"),
    ("wrong_worker", "Incorrect worker types"),
    ("invalid_transition", "Invalid queue transitions"),
    ("premature_complete", "Premature job completions"),
    ("duplicate_complete", "Duplicate job completions"),
    ("exec_after_complete", "Activity after job completion"),
    ("premature_free", "Reclamations before completion"),
    ("duplicate_free", "Duplicate memory reclamations"),
    ("wrong_owner_free", "Jobs reclaimed by incorrect owners"),
    ("unfinished", "Jobs remaining unfinished"),
    ("not_reclaimed", "Completed jobs not reclaimed"),
])


class Issue(object):
    __slots__ = ("category", "key", "phase", "lineno", "line", "reason")

    def __init__(self, category, reason, key=None, phase=None, lineno=None, line=None):
        self.category = category
        self.reason = reason
        self.key = key
        self.phase = phase
        self.lineno = lineno
        self.line = line

    def format(self):
        parts = []
        if self.key is not None:
            parts.append("owner=%d job=%d" % self.key)
        if self.phase is not None:
            parts.append("phase=%s" % self.phase)
        if self.lineno is not None:
            parts.append("line %d" % self.lineno)
        head = ("[" + ", ".join(parts) + "] ") if parts else ""
        out = "    " + head + self.reason
        if self.line is not None:
            out += "\n        > " + self.line
        return out


class JobState(object):
    """Lifecycle state for a single (owner, job) pair."""

    def __init__(self, key, total, lineno):
        self.key = key
        self.total = total              # declared phase count
        self.submit_line = lineno
        self.location = "CPU"           # queue the job currently sits in,
                                        # or None while a worker holds it
        self.executing = None           # phase number currently running
        self.executed = {}              # phase -> (worker, type, lineno)
        self.next_phase = 1
        self.completed_line = None
        self.freed_line = None


class Verifier(object):
    def __init__(self, expected_jobs, expected_submitters, expected_per_submitter,
                 expected_phases):
        self.expected_jobs = expected_jobs
        self.expected_submitters = expected_submitters
        self.expected_per_submitter = expected_per_submitter
        self.expected_phases = expected_phases

        self.jobs = OrderedDict()       # (owner, job) -> JobState
        self.issues = defaultdict(list)
        self.submit_events = 0
        self.execute_events = 0
        self.complete_events = 0
        self.free_events = 0
        self.type_counts = {"CPU": 0, "IO": 0}
        self.duration_totals = {"CPU": 0, "IO": 0}
        self.start_lines = []
        self.shutdown_lines = []
        self.event_lines = 0
        self.last_lineno = 0

    # ------------------------------------------------------------ utilities

    def fail(self, category, reason, key=None, phase=None, lineno=None, line=None):
        self.issues[category].append(Issue(category, reason, key, phase, lineno, line))

    # ------------------------------------------------------------- parsing

    def parse(self, lineno, raw):
        """Return (tag, fields) or None if the line is malformed."""
        line = raw.rstrip("\r\n")
        if not line.strip():
            return None, "blank line"
        m = LINE_RE.match(line)
        if not m:
            return None, "line does not match '[TAG] key=value ...' grammar"
        tag = m.group(1)
        fields = {}
        for k, v in FIELD_RE.findall(m.group(2)):
            if k in fields:
                return None, "duplicate field '%s'" % k
            fields[k] = v
        event = fields.get("event")
        schema = SCHEMA.get((tag, event))
        if schema is None:
            return None, "unknown event '%s' for tag [%s]" % (event, tag)
        missing = [f for f in schema if f not in fields]
        if missing:
            return None, "missing field(s): %s" % ", ".join(missing)
        for f in INT_FIELDS:
            if f in fields:
                if not fields[f].isdigit():
                    return None, "field '%s' is not a non-negative integer" % f
                fields[f] = int(fields[f])
        for f in ("type", "from", "to"):
            if f in fields and fields[f] not in QUEUES:
                return None, "field '%s' has unknown value '%s'" % (f, fields[f])
        if tag in WORKER_TAGS and fields["type" if event == "EXECUTE" else "from"] == "FINISHED":
            return None, "worker field cannot be FINISHED"
        return (tag, fields), None

    # ------------------------------------------------------- event handling

    def feed(self, lineno, raw, is_last_line_unterminated=False):
        self.last_lineno = lineno
        line = raw.rstrip("\r\n")
        parsed, err = self.parse(lineno, raw)
        if parsed is None:
            if is_last_line_unterminated:
                err = "truncated final line (no newline): " + err
            self.fail("malformed", err, lineno=lineno, line=line)
            return
        if is_last_line_unterminated:
            # A well-formed but unterminated last line still indicates a cut.
            self.fail("malformed", "final line has no trailing newline (output truncated?)",
                      lineno=lineno, line=line)
        tag, f = parsed
        self.event_lines += 1
        ev = f["event"]

        if tag == "SCHEDULER":
            if ev == "START":
                self.start_lines.append(lineno)
            else:
                self.shutdown_lines.append(lineno)
            return

        key = (f["owner"], f["job"])

        if ev == "SUBMIT":
            self.on_submit(key, f, lineno, line)
        elif ev == "FREE":
            self.on_free(key, f, lineno, line)
        elif ev == "EXECUTE":
            self.on_execute(tag, key, f, lineno, line)
        elif ev == "TRANSITION":
            self.on_transition(tag, key, f, lineno, line)
        elif ev == "COMPLETE":
            self.on_complete(tag, key, f, lineno, line)

    def _check_total(self, job, f, lineno, line):
        if f["total"] != job.total:
            self.fail("phase_count",
                      "event reports total=%d but job was submitted with phases=%d"
                      % (f["total"], job.total),
                      key=job.key, phase=f.get("phase"), lineno=lineno, line=line)

    def _lookup(self, key, f, lineno, line, what):
        job = self.jobs.get(key)
        if job is None:
            self.fail("exec_before_submit",
                      "%s for a job that has not been submitted" % what,
                      key=key, phase=f.get("phase"), lineno=lineno, line=line)
        return job

    def on_submit(self, key, f, lineno, line):
        self.submit_events += 1
        if key in self.jobs:
            self.fail("duplicate_submit",
                      "job already submitted at line %d" % self.jobs[key].submit_line,
                      key=key, lineno=lineno, line=line)
            return
        job = JobState(key, f["phases"], lineno)
        self.jobs[key] = job
        if f["phases"] != self.expected_phases:
            self.fail("phase_count",
                      "submitted with phases=%d, expected %d"
                      % (f["phases"], self.expected_phases),
                      key=key, lineno=lineno, line=line)
        if f["to"] != "CPU":
            self.fail("invalid_transition",
                      "new job submitted to %s queue; jobs must enter the CPU queue" % f["to"],
                      key=key, lineno=lineno, line=line)
            job.location = f["to"]

    def on_execute(self, tag, key, f, lineno, line):
        self.execute_events += 1
        k, ptype = f["phase"], f["type"]
        if ptype in self.type_counts:
            self.type_counts[ptype] += 1
            self.duration_totals[ptype] += f["duration"]

        job = self._lookup(key, f, lineno, line, "EXECUTE")
        if job is None:
            return
        self._check_total(job, f, lineno, line)

        if job.freed_line is not None:
            self.fail("exec_after_complete",
                      "phase executed after job was reclaimed (line %d)" % job.freed_line,
                      key=key, phase=k, lineno=lineno, line=line)
        elif job.completed_line is not None:
            self.fail("exec_after_complete",
                      "phase executed after job completed (line %d)" % job.completed_line,
                      key=key, phase=k, lineno=lineno, line=line)

        if ptype != tag:
            self.fail("wrong_worker",
                      "%s phase executed by a %s worker" % (ptype, tag),
                      key=key, phase=k, lineno=lineno, line=line)

        if k == 1 and ptype != "CPU":
            self.fail("not_cpu_first",
                      "first phase has type %s; jobs must begin with a CPU phase" % ptype,
                      key=key, phase=k, lineno=lineno, line=line)

        if k < 1 or k > job.total:
            self.fail("out_of_order",
                      "phase index %d outside valid range 1..%d" % (k, job.total),
                      key=key, phase=k, lineno=lineno, line=line)
        elif k in job.executed:
            self.fail("duplicate_phase",
                      "phase already executed at line %d" % job.executed[k][2],
                      key=key, phase=k, lineno=lineno, line=line)
        elif k != job.next_phase:
            self.fail("out_of_order",
                      "expected phase %d, got phase %d" % (job.next_phase, k),
                      key=key, phase=k, lineno=lineno, line=line)

        if job.executing is not None:
            self.fail("invalid_transition",
                      "phase started while phase %d still running (no TRANSITION/COMPLETE)"
                      % job.executing,
                      key=key, phase=k, lineno=lineno, line=line)
        elif job.location != tag and job.completed_line is None:
            where = job.location if job.location is not None else "no queue"
            self.fail("invalid_transition",
                      "executed by %s worker but job was routed to %s" % (tag, where),
                      key=key, phase=k, lineno=lineno, line=line)

        if k not in job.executed and 1 <= k <= job.total:
            job.executed[k] = (tag, ptype, lineno)
        job.executing = k
        job.location = None
        job.next_phase = max(job.next_phase, k + 1)

    def on_transition(self, tag, key, f, lineno, line):
        k, src, dst = f["phase"], f["from"], f["to"]
        job = self._lookup(key, f, lineno, line, "TRANSITION")
        if job is None:
            return
        self._check_total(job, f, lineno, line)

        if job.completed_line is not None:
            self.fail("exec_after_complete",
                      "transition after job completed (line %d)" % job.completed_line,
                      key=key, phase=k, lineno=lineno, line=line)
        if src != tag:
            self.fail("invalid_transition",
                      "logged by %s worker but claims from=%s" % (tag, src),
                      key=key, phase=k, lineno=lineno, line=line)
        if dst == "FINISHED":
            self.fail("invalid_transition",
                      "TRANSITION to FINISHED; completion must use event=COMPLETE",
                      key=key, phase=k, lineno=lineno, line=line)
        if job.executing != k:
            running = ("phase %d" % job.executing) if job.executing else "nothing"
            self.fail("invalid_transition",
                      "transition after phase %d but %s was executing" % (k, running),
                      key=key, phase=k, lineno=lineno, line=line)
        elif job.executed.get(k, (None,))[0] != tag:
            self.fail("invalid_transition",
                      "transition logged by %s worker, phase ran on %s"
                      % (tag, job.executed.get(k, ("?",))[0]),
                      key=key, phase=k, lineno=lineno, line=line)
        if k >= job.total:
            self.fail("invalid_transition",
                      "transition after final phase %d; job should have completed" % k,
                      key=key, phase=k, lineno=lineno, line=line)

        job.executing = None
        job.location = dst

    def on_complete(self, tag, key, f, lineno, line):
        self.complete_events += 1
        k = f["phase"]
        job = self._lookup(key, f, lineno, line, "COMPLETE")
        if job is None:
            return
        self._check_total(job, f, lineno, line)

        if job.completed_line is not None:
            self.fail("duplicate_complete",
                      "job already completed at line %d" % job.completed_line,
                      key=key, phase=k, lineno=lineno, line=line)
            return
        if f["to"] != "FINISHED":
            self.fail("invalid_transition",
                      "COMPLETE must move job to FINISHED, got to=%s" % f["to"],
                      key=key, phase=k, lineno=lineno, line=line)
        if f["from"] != tag:
            self.fail("invalid_transition",
                      "logged by %s worker but claims from=%s" % (tag, f["from"]),
                      key=key, phase=k, lineno=lineno, line=line)

        missing = [p for p in range(1, job.total + 1) if p not in job.executed]
        if k != job.total or missing:
            reason = "completed after phase %d of %d" % (k, job.total)
            if missing:
                reason += "; phases never executed: %s" % ",".join(map(str, missing))
            self.fail("premature_complete", reason,
                      key=key, phase=k, lineno=lineno, line=line)
        if job.executing != k:
            running = ("phase %d" % job.executing) if job.executing else "nothing"
            self.fail("invalid_transition",
                      "completion after phase %d but %s was executing" % (k, running),
                      key=key, phase=k, lineno=lineno, line=line)

        job.completed_line = lineno
        job.executing = None
        job.location = "FINISHED"

    def on_free(self, key, f, lineno, line):
        self.free_events += 1
        job = self._lookup(key, f, lineno, line, "FREE")
        if job is None:
            return
        if f["reclaimer"] != f["owner"]:
            self.fail("wrong_owner_free",
                      "job owned by submission thread %d reclaimed by thread %d"
                      % (f["owner"], f["reclaimer"]),
                      key=key, lineno=lineno, line=line)
        if job.freed_line is not None:
            self.fail("duplicate_free",
                      "job already reclaimed at line %d" % job.freed_line,
                      key=key, lineno=lineno, line=line)
            return
        if job.completed_line is None:
            self.fail("premature_free",
                      "job reclaimed before reaching the Finished Queue",
                      key=key, lineno=lineno, line=line)
        job.freed_line = lineno

    # ----------------------------------------------------- end-of-log checks

    def finish(self):
        if len(self.start_lines) != 1:
            self.fail("lifecycle_markers",
                      "expected exactly 1 START marker, found %d" % len(self.start_lines))
        elif self.start_lines[0] != 1:
            self.fail("lifecycle_markers",
                      "START marker is not the first line (line %d)" % self.start_lines[0],
                      lineno=self.start_lines[0])
        if len(self.shutdown_lines) != 1:
            self.fail("lifecycle_markers",
                      "expected exactly 1 SHUTDOWN marker, found %d (output truncated?)"
                      % len(self.shutdown_lines))
        elif self.shutdown_lines[0] != self.last_lineno:
            self.fail("lifecycle_markers",
                      "events logged after SHUTDOWN (line %d)" % self.shutdown_lines[0],
                      lineno=self.shutdown_lines[0])

        for key, job in self.jobs.items():
            missing = [p for p in range(1, job.total + 1) if p not in job.executed]
            for p in missing:
                self.fail("missing_phase",
                          "phase never executed (job submitted at line %d)" % job.submit_line,
                          key=key, phase=p)
            if job.completed_line is None:
                state = ("running phase %d" % job.executing) if job.executing else \
                        ("waiting in %s queue" % job.location)
                self.fail("unfinished",
                          "job never completed (last state: %s)" % state,
                          key=key, lineno=job.submit_line)
            elif job.freed_line is None:
                self.fail("not_reclaimed",
                          "job completed at line %d but was never reclaimed"
                          % job.completed_line,
                          key=key, lineno=job.completed_line)

    # --------------------------------------------------------------- report

    def report(self, max_details, out=sys.stdout):
        w = out.write
        jobs = self.jobs
        per_owner = defaultdict(int)
        for (owner, _), _j in jobs.items():
            per_owner[owner] += 1
        completed = sum(1 for j in jobs.values() if j.completed_line is not None)
        reclaimed = sum(1 for j in jobs.values() if j.freed_line is not None)
        unique_phases = sum(len(j.executed) for j in jobs.values())
        exp_phase_total = self.expected_jobs * self.expected_phases
        bad_phase_jobs = [k for k, j in jobs.items()
                          if len(j.executed) != self.expected_phases
                          or j.total != self.expected_phases]

        rows = []   # (ok, label, value)

        def ratio(label, got, exp):
            rows.append((got == exp, label, "%d/%d" % (got, exp)))

        def zero(label, cat):
            n = len(self.issues.get(cat, ()))
            rows.append((n == 0, label, str(n)))

        ratio("Total jobs submitted", self.submit_events, self.expected_jobs)
        ratio("Submission threads observed", len(per_owner), self.expected_submitters)
        bad_owners = sorted(o for o, n in per_owner.items()
                            if n != self.expected_per_submitter)
        rows.append((not bad_owners and len(per_owner) == self.expected_submitters,
                     "Jobs per submission thread (expected %d)" % self.expected_per_submitter,
                     ", ".join("%d:%d" % (o, per_owner[o]) for o in sorted(per_owner)) or "none"))
        ratio("Unique jobs", len(jobs), self.expected_jobs)
        ratio("Total phases executed", self.execute_events, exp_phase_total)
        ratio("Unique phases executed", unique_phases, exp_phase_total)
        rows.append((not bad_phase_jobs,
                     "Jobs with exactly %d phases" % self.expected_phases,
                     "%d/%d" % (len(jobs) - len(bad_phase_jobs), len(jobs))))
        for cat, label in CATEGORIES.items():
            if cat in ("unfinished", "not_reclaimed", "lifecycle_markers"):
                continue
            zero(label, cat)
        ratio("Jobs completed", completed, self.expected_jobs)
        ratio("Jobs reclaimed", reclaimed, self.expected_jobs)
        zero("Jobs remaining unfinished", "unfinished")
        zero("Completed jobs not reclaimed", "not_reclaimed")
        incorrect_free = sum(len(self.issues.get(c, ()))
                             for c in ("premature_free", "duplicate_free", "wrong_owner_free"))
        rows.append((incorrect_free == 0, "Incorrect memory reclamations", str(incorrect_free)))
        zero("Scheduler START/SHUTDOWN marker problems", "lifecycle_markers")

        w("========== SCHEDULER VERIFICATION ==========\n\n")
        for ok, label, value in rows:
            w("[%s] %s: %s\n" % ("PASS" if ok else "FAIL", label, value))

        w("\nCPU phases executed: %d (total duration %ds)\n"
          % (self.type_counts["CPU"], self.duration_totals["CPU"]))
        w("IO phases executed: %d (total duration %ds)\n"
          % (self.type_counts["IO"], self.duration_totals["IO"]))
        w("Event lines parsed: %d\n" % self.event_lines)

        all_ok = all(ok for ok, _, _ in rows) and not any(self.issues.values())

        if any(self.issues.values()):
            w("\n---------- FAILURE DETAILS ----------\n")
            for cat, label in CATEGORIES.items():
                items = self.issues.get(cat)
                if not items:
                    continue
                w("\n%s (%d):\n" % (label, len(items)))
                shown = items if max_details <= 0 else items[:max_details]
                for issue in shown:
                    w(issue.format() + "\n")
                if len(shown) < len(items):
                    w("    ... %d more (use --max-details 0 to show all)\n"
                      % (len(items) - len(shown)))

        w("\nRESULT: %s\n" % ("ALL CHECKS PASSED" if all_ok else "VERIFICATION FAILED"))
        return all_ok


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Verify a TCES 420 scheduler execution log.")
    ap.add_argument("logfile", help="scheduler stdout capture (e.g. output.txt)")
    ap.add_argument("--submitters", type=int, default=4,
                    help="expected number of submission threads (default 4)")
    ap.add_argument("--jobs-per-submitter", type=int, default=25,
                    help="expected jobs per submission thread (default 25)")
    ap.add_argument("--jobs", type=int, default=None,
                    help="expected total jobs (default submitters * jobs-per-submitter)")
    ap.add_argument("--phases", type=int, default=5,
                    help="expected phases per job (default 5)")
    ap.add_argument("--max-details", type=int, default=10,
                    help="max failure details shown per category; 0 = all (default 10)")
    args = ap.parse_args(argv)

    expected_jobs = args.jobs if args.jobs is not None else \
        args.submitters * args.jobs_per_submitter

    try:
        with open(args.logfile, "r", newline="") as fh:
            data = fh.read()
    except (IOError, OSError) as e:
        sys.stderr.write("verify.py: cannot read %s: %s\n" % (args.logfile, e))
        return 2

    v = Verifier(expected_jobs, args.submitters, args.jobs_per_submitter, args.phases)
    lines = data.split("\n")
    unterminated = not data.endswith("\n")
    if not unterminated:
        lines = lines[:-1]          # drop the empty string after the final \n
    for i, raw in enumerate(lines, start=1):
        v.feed(i, raw, is_last_line_unterminated=(unterminated and i == len(lines)))
    v.finish()
    return 0 if v.report(args.max_details) else 1


if __name__ == "__main__":
    sys.exit(main())
