# TCES 420 — Project #3: Centralized Scheduler

## Overview

This project implements a centralized scheduler in C using POSIX threads (`pthreads`). It runs:

- 8 CPU workers
- 4 I/O workers
- 4 job submission threads

Jobs move between three queues according to the type of their current phase:

- Ready/Run queue (CPU)
- I/O Wait queue
- Finished queue

Each submission thread creates 25 jobs, so there are 100 jobs in total. Every job has five phases with randomized types and durations. CPU and I/O execution is simulated with `sleep` rather than real computation or device operations.

## Architecture

### Queues

| Queue | Filled by | Drained by |
|---|---|---|
| Ready/Run (CPU) | Submission threads (new jobs), CPU and I/O workers | CPU workers |
| I/O Wait | CPU and I/O workers | I/O workers |
| Finished | CPU and I/O workers, after a job's final phase | The submission thread that created the job |

Each queue is a linked list with its own mutex and its own counting semaphore.

### Threads

- **CPU and I/O workers** each repeat the same loop:
  1. Take a job from their queue.
  2. Simulate the current phase with `sleep`.
  3. Advance the job to its next phase.
  4. Move the job to the CPU, I/O or Finished queue, depending on what comes next.
- **Submission threads** each:
  - create 25 jobs and submit them to the Ready queue
  - reclaim their own completed jobs from the Finished queue
  - exit once all 25 have been freed.

### Jobs and phases

- A phase is a duration plus a type: `RUNNABLE` (CPU) or `IOBOUND` (I/O).
- The first phase is always CPU. The other four are randomized with `rand_r` using a seed for each thread.
- `Job` is an opaque type. Code outside `utils.c` reaches it only through accessor functions.
- Job IDs are unique only within a submission thread, so a job is identified by the pair (owner ID, job ID).

## Mutual Exclusion

- **Queues:** each queue has its own mutex and counting semaphore.
  - The mutex protects the linked list, its head and tail pointers, and its size during insertion and removal.
  - The semaphore tracks how much work is available, so idle workers block instead of continuously polling.
- **Order of operations:**
  - A worker waits on the semaphore *before* acquiring the queue mutex. Otherwise it could hold the lock while waiting for a producer that needs the same lock to insert a job.
  - Producers release the mutex before signaling availability.
  - Critical sections are kept short, and phase execution happens outside the queue locks, so many workers can run at once.
- **Jobs:** individual jobs need no mutex of their own.
  - Removing a job from a queue gives one worker exclusive access to it.
  - The worker runs the phase, updates the phase index, and hands the job off by inserting it into the next queue.
  - It never touches the job after that handoff.
- **Reclamation:** completed jobs are reclaimed by their original submission thread.
  1. Each submission thread reserves a semaphore token without blocking (`sem_trywait`).
  2. It searches the Finished queue under that queue's mutex.
  3. If no job matches, it puts the token back.
  4. A matching job is detached under the lock and freed after the lock is released.
- **Deadlock:** no operation ever holds two queue mutexes at the same time.

## Development Challenges

- **Memory ownership.** The generated phase array lived on the submission thread's stack. `create_job` was written to copy the phases into heap memory, so each job owns its data independently.
- **Terminating blocked workers.** Workers waiting on empty queues would never wake up on their own. The fix was a `closed` flag on each queue, plus one semaphore post per worker after all submission threads finish. That wakes every worker so it can exit before the queues and synchronization objects are destroyed.

## Building and Running

### Requirements

- C11-compatible compiler (GCC or Clang)
- POSIX threads
- GNU Make
- Python 3.9+ (standard library only), for verification

### Compilation

```bash
make clean
make
```

### Execution

```bash
./build/main > output.txt
```

A full run takes about two minutes.

### Verification

```bash
python3 scripts/verify.py output.txt
```

The verifier exits with `0` if every check passes and `1` if any check fails. It accepts optional arguments: `--submitters`, `--jobs-per-submitter`, `--jobs`, `--phases` and `--max-details`.

To confirm that the verifier rejects bad logs:

```bash
python3 scripts/test_verify.py output.txt --out-dir results/corrupted
```

## Logging

Every event is one line in `key=value` form, with phases numbered from 1:

```text
[SUBMISSION] owner=0 job=3 event=SUBMIT phases=5 to=CPU
[CPU] owner=0 job=3 event=EXECUTE phase=1 total=5 type=CPU duration=2
[CPU] owner=0 job=3 event=TRANSITION phase=1 total=5 from=CPU to=IO
[IO] owner=0 job=3 event=EXECUTE phase=2 total=5 type=IO duration=3
...
[CPU] owner=0 job=3 event=COMPLETE phase=5 total=5 from=CPU to=FINISHED
[SUBMISSION] owner=0 job=3 event=FREE reclaimer=0
```

`[SCHEDULER] event=START` and `[SCHEDULER] event=SHUTDOWN` mark the start and end of each run.

## Results

- Three initial runs, plus one more after the bug fixes, all passed verification.
- Each run recorded 100 jobs completed and reclaimed, and 500 phase executions (291 CPU and 209 I/O).
- The verifier rejected all 16 deliberately corrupted logs.

These results support the correctness of the observed runs. They do not show that the scheduler is free of data races or memory leaks.

See [VERIFICATION.md](VERIFICATION.md) for full details, including the unrelated bugs found and fixed.

## Project Structure

```text
tcces420-project3/
├── Makefile
├── README.md
├── VERIFICATION.md           # Verification results, change summary, bug list
├── include/
│   ├── scheduler.h           # Thread/job counts, SchedulerContext
│   ├── utils.h               # Queue and Job interfaces
│   ├── cpu.h
│   ├── io.h
│   └── submission.h
├── src/
│   ├── main.c                # Entry point
│   ├── scheduler.c           # Queue/thread setup, shutdown sequence
│   ├── utils.c               # Queue (mutex + semaphore) and Job implementation
│   ├── cpu.c                 # CPU worker loop
│   ├── io.c                  # I/O worker loop
│   └── submission.c          # Job generation and reclamation
├── scripts/
│   ├── verify.py             # Log verifier
│   └── test_verify.py        # Corrupted-log tests for the verifier
├── output.txt                # Verified execution log
└── results/                  # Run logs, verifier reports, corrupted logs, diff
```

## AI Assistance

The Python scripts `scripts/verify.py` and `scripts/test_verify.py` were generated by Claude (Anthropic). Claude also helped make the structured logging changes and the minimal bug fixes. The scheduler's design and its synchronization logic are my own work.
