#ifndef SUBMISSION_H
#define SUBMISSION_H
#include "scheduler.h"

// Entry point for a submission thread.
void *submission_worker(void *arg);

#endif // SUBMISSION_H