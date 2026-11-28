#include "utils.h"




struct Job {
    uint8_t id;
    uint8_t owner_id;
    Phase *phases;
    size_t amount_phases;
    size_t current_phase;
    Job *next;
};

struct Queue {
    pthread_mutex_t mutex;
    sem_t *available;
    size_t size;
    Job *front;
    Job *back;
    bool closed;
};

/* ==================== Error Handling ==================== */

// Pthread functions return error codes directly.
static void check_pthread(int result, const char *operation) {
    if (result != 0) {
        fprintf(stderr, "[ERROR] %s: %s\n",
                operation, strerror(result));
        exit(EXIT_FAILURE);
    }
}

// Semaphore functions return -1 and set errno on failure.
static void check_semaphore(int result, const char *operation) {
    if (result == -1) {
        perror(operation);
        exit(EXIT_FAILURE);
    }
}

/* ==================== Queue Interface ==================== */

Queue *create_queue(void) {
    Queue *queue = malloc(sizeof(Queue));

    if (queue == NULL) {
        perror("[ERROR] Queue allocation");
        exit(EXIT_FAILURE);
    }

    queue->front = NULL;
    queue->back = NULL;
    queue->size = 0;
    queue->closed = false;

    check_pthread(
        pthread_mutex_init(&queue->mutex, NULL),
        "pthread_mutex_init"
    );

    // macOS does not support unnamed POSIX semaphores.
    // Unique per process and queue, so concurrent runs cannot collide.
    char sem_name[32];
    snprintf(sem_name, sizeof(sem_name), "/sq_%d_%p", (int)getpid(), (void *)queue);
    queue->available = sem_open(sem_name,
                                O_CREAT | O_EXCL, 0600, 0);

    if (queue->available == SEM_FAILED) {
        perror("[ERROR] sem_open");
        exit(EXIT_FAILURE);
    }

    // Remove the name while retaining the open semaphore.
    check_semaphore(
        sem_unlink(sem_name),
        "sem_unlink"
    );

    return queue;
}

void close_queue(Queue *queue, size_t worker_count) {
    check_pthread(
        pthread_mutex_lock(&queue->mutex),
        "pthread_mutex_lock"
    );

    queue->closed = true;

    check_pthread(
        pthread_mutex_unlock(&queue->mutex),
        "pthread_mutex_unlock"
    );

    // Wake every worker waiting on this queue.
    for (size_t i = 0; i < worker_count; ++i) {
        check_semaphore(
            sem_post(queue->available),
            "sem_post"
        );
    }
}

int destroy_queue(Queue **queue_ptr) {
    if (queue_ptr == NULL || *queue_ptr == NULL ||
        (*queue_ptr)->size > 0) {
        fprintf(stderr, "[ERROR] Invalid or nonempty queue\n");
        return 1;
    }

    check_pthread(
        pthread_mutex_destroy(&(*queue_ptr)->mutex),
        "pthread_mutex_destroy"
    );

    check_semaphore(
        sem_close((*queue_ptr)->available),
        "sem_close"
    );

    free(*queue_ptr);
    *queue_ptr = NULL;

    return 0;
}

int push_queue(Queue *queue, Job *job) {
    check_pthread(
        pthread_mutex_lock(&queue->mutex),
        "pthread_mutex_lock"
    );

    if (queue->front) {
        queue->back->next = job;
    } else {
        queue->front = job;
    }

    queue->back = job;
    queue->size++;
    job->next = NULL;

    check_pthread(
        pthread_mutex_unlock(&queue->mutex),
        "pthread_mutex_unlock"
    );

    // Signal that another job is available after insertion.
    check_semaphore(
        sem_post(queue->available),
        "sem_post"
    );

    return 0;
}

int remove_job_by_owner(Queue *queue, uint8_t owner_id) {
    if (queue == NULL) {
        fprintf(stderr, "[ERROR] Invalid queue pointer\n");
        return 1;
    }

    // Reserve an available job without blocking.
    if (sem_trywait(queue->available) != 0) {
        if (errno == EAGAIN) {
            return 1;
        }
        perror("[ERROR] sem_trywait");
        return 1;
    }

    check_pthread(
        pthread_mutex_lock(&queue->mutex),
        "pthread_mutex_lock"
    );

    Job *prev = NULL;
    Job *current = queue->front;

    if (current == NULL) {
        check_pthread(
            pthread_mutex_unlock(&queue->mutex),
            "pthread_mutex_unlock"
        );
        fprintf(stderr, "[ERROR] Semaphore reserved but queue is empty\n");
        return 1;
    }

    while (current != NULL) {
        if (current->owner_id == owner_id) {
            // Remove the job from the linked list.
            if (prev == NULL) {
                queue->front = current->next;
            } else {
                prev->next = current->next;
            }

            // Update the tail if necessary.
            if (queue->back == current) {
                queue->back = prev;
            }

            queue->size--;
            current->next = NULL;

            // Preserve the IDs for logging.
            uint8_t job_id = current->id;
            uint8_t job_owner = current->owner_id;

            check_pthread(
                pthread_mutex_unlock(&queue->mutex),
                "pthread_mutex_unlock"
            );

            destroy_job(&current);

            // owner = the job's recorded owner; reclaimer = the
            // submission thread that freed it. They must match.
            printf("[SUBMISSION] owner=%u job=%u event=FREE reclaimer=%u\n",
                   (unsigned int)job_owner,
                   (unsigned int)job_id,
                   (unsigned int)owner_id);

            return 0;
        }

        prev = current;
        current = current->next;
    }

    // No matching job; restore the semaphore.
    if (sem_post(queue->available) != 0) {
        perror("[ERROR] sem_post");
        exit(EXIT_FAILURE);
    }

    check_pthread(
        pthread_mutex_unlock(&queue->mutex),
        "pthread_mutex_unlock"
    );

    return 1;
}

Job *pop_queue(Queue *queue) {
    // Wait before acquiring the mutex to prevent deadlock.
    if (sem_wait(queue->available) != 0) {
        perror("[ERROR] sem_wait");
        return NULL;
    }

    check_pthread(
        pthread_mutex_lock(&queue->mutex),
        "pthread_mutex_lock"
    );

    if (queue->closed && queue->size == 0) {
        check_pthread(
            pthread_mutex_unlock(&queue->mutex),
            "pthread_mutex_unlock"
        );

        return NULL;
    }

    Job *job = queue->front;

    queue->front = job->next;
    job->next = NULL;
    queue->size--;

    if (queue->size == 0) {
        queue->back = NULL;
    }

    check_pthread(
        pthread_mutex_unlock(&queue->mutex),
        "pthread_mutex_unlock"
    );

    return job;
}

/* ===================== Job Interface ===================== */

Job *create_job(size_t phase_count,
                uint8_t job_id,
                uint8_t owner_id,
                const Phase *source_phases) {

    // Validate input and prevent allocation-size overflow.
    if (phase_count == 0 || source_phases == NULL ||
        phase_count > SIZE_MAX / sizeof(Phase)) {
        fprintf(stderr, "[ERROR] Invalid job parameters\n");
        return NULL;
    }

    Job *job = malloc(sizeof(Job));

    if (job == NULL) {
        perror("[ERROR] Job allocation");
        return NULL;
    }

    job->amount_phases = phase_count;
    job->current_phase = 0;
    job->owner_id = owner_id;
    job->id = job_id;

    Phase *phase_array = malloc(phase_count * sizeof(Phase));

    if (phase_array == NULL) {
        perror("[ERROR] Phase array allocation");
        free(job);
        return NULL;
    }

    // Copy the phases so the job independently owns its memory.
    memcpy(phase_array, source_phases,
           phase_count * sizeof(Phase));

    job->phases = phase_array;
    job->next = NULL;

    return job;
}

int destroy_job(Job **job_ptr) {
    if (job_ptr == NULL || *job_ptr == NULL) {
        fprintf(stderr, "[ERROR] Invalid job pointer\n");
        return 1;
    }

    free((*job_ptr)->phases);
    free(*job_ptr);
    *job_ptr = NULL;

    return 0;
}

const Phase *job_current_phase(Job *job) {
    if (job == NULL ||
        job->current_phase >= job->amount_phases) {
        return NULL;
    }

    return &job->phases[job->current_phase];
}

const Phase *advance_phase(Job *job) {
    if (job_current_phase(job) == NULL) {
        return NULL;
    }

    job->current_phase++;

    // Completion is represented by exhausting the phase array.
    return job_current_phase(job);
}

size_t job_phase_amount(const Job *job) {
    if (job == NULL) {
        return 0;
    }

    return job->amount_phases;
}


uint32_t phase_duration(const Phase *phase) {
    // Prevent dereferencing a NULL phase pointer.
    if (phase == NULL) {
        fprintf(stderr, "[ERROR] Invalid phase pointer\n");
        exit(EXIT_FAILURE);
    }

    return phase->duration;
}

Job_State phase_state(const Phase *phase) {
    // Prevent dereferencing a NULL phase pointer.
    if (phase == NULL) {
        fprintf(stderr, "[ERROR] Invalid phase pointer\n");
        exit(EXIT_FAILURE);
    }

    return phase->state;
}

Phase create_phase(Job_State state, uint32_t duration) {
    Phase phase = {
        .duration = duration,
        .state = state
    };

    return phase;
}

uint8_t job_id(const Job *job) {
    if (job == NULL) {
        fprintf(stderr, "[ERROR] Invalid job pointer\n");
        exit(EXIT_FAILURE);
    }

    return job->id;
}

/* ============ Read-Only Logging Accessors ============ */

uint8_t job_owner_id(const Job *job) {
    if (job == NULL) {
        fprintf(stderr, "[ERROR] Invalid job pointer\n");
        exit(EXIT_FAILURE);
    }

    return job->owner_id;
}

size_t job_phase_index(const Job *job) {
    if (job == NULL) {
        fprintf(stderr, "[ERROR] Invalid job pointer\n");
        exit(EXIT_FAILURE);
    }

    return job->current_phase;
}

const char *phase_state_name(Job_State state) {
    switch (state) {
        case RUNNABLE: return "CPU";
        case IOBOUND:  return "IO";
        default:       return "UNKNOWN";
    }
}