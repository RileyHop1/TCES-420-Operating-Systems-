#ifndef UTILITIES
#define UTILITIES

#include <pthread.h>
#include <semaphore.h>
#include <stdint.h>
#include <string.h>
#include <stdlib.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <unistd.h>
#include <stdbool.h>

// Represents the execution type of a job phase.
typedef enum Job_State {
    RUNNABLE,
    IOBOUND
} Job_State;

typedef struct Phase {
    uint32_t duration;
    Job_State state;
} Phase;
// Opaque structure declarations.
typedef struct Queue Queue;
typedef struct Job Job;

/* ==================== Queue Interface ==================== */

// Creates and initializes an empty thread-safe queue.
// Terminates the program if initialization fails.
Queue *create_queue(void);

// Releases the queue and its internal resources.
// The queue must be empty and unused by other threads.
// Sets the caller's pointer to NULL upon success.
// Returns 0 on success or 1 for invalid input.
int destroy_queue(Queue **queue_ptr);

// Inserts a job at the back of the queue.
// Synchronization is handled internally.
// The job must not already belong to a queue.
int push_queue(Queue *queue, Job *job);

// Removes and returns the job at the front of the queue.
// Blocks when no jobs are available.
// Returns NULL if the semaphore wait fails.
Job *pop_queue(Queue *queue);

/* ===================== Job Interface ===================== */

// Creates a job with the specified IDs and phases.
// Allocates and copies the supplied phase array.
// Returns NULL if validation or allocation fails.
Job *create_job(size_t phase_count,
                uint8_t job_id,
                uint8_t owner_id,
                const Phase *source_phases);

// Releases the job and its internal phase array.
// Requires exclusive access to the job.
// The job must not belong to a queue.
// Sets the caller's pointer to NULL upon success.
// Returns 0 on success or 1 for invalid input.
int destroy_job(Job **job_ptr);

// Returns a read-only pointer to the current phase.
// Returns NULL if the job is invalid or complete.
// The caller must not free the returned pointer.
const Phase *job_current_phase(Job *job);

// Advances the job to its next phase and returns it.
// Requires exclusive access to the job.
// Returns NULL if the job is invalid or complete.
// The caller must not free the returned pointer.
const Phase *advance_phase(Job *job);

// Returns the total number of phases associated with a job.
// Returns 0 if the job pointer is NULL.
size_t job_phase_amount(const Job *job);

// Returns the execution duration of a phase.
uint32_t phase_duration(const Phase *phase);

// Returns the state of a given phase.
Job_State phase_state(const Phase *phase);

int remove_job_by_owner(Queue *queue, uint8_t owner_id);

Phase create_phase(Job_State state, uint32_t duration);

void close_queue(Queue *queue, size_t worker_count);

uint8_t job_id(const Job *job);

/* ============ Read-Only Logging Accessors ============ */

// Returns the owner (submission thread) ID of a job.
// Read-only; does not modify the job.
uint8_t job_owner_id(const Job *job);

// Returns the zero-based index of the job's current phase.
// Equals job_phase_amount(job) once every phase has run.
// Read-only; does not modify the job.
size_t job_phase_index(const Job *job);

// Returns a constant log label ("CPU" or "IO") for a phase state.
const char *phase_state_name(Job_State state);

#endif
