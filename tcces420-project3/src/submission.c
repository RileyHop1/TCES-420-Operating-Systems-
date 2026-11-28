#include "submission.h"



static void create_phases(Phase *p, unsigned int *seed) {


    p[0] = create_phase(RUNNABLE, (rand_r(seed) % 3) + 1);

    for(int i = 1; i < PHASES_PER_JOB; ++i) {
        uint32_t phase  = (rand_r(seed) % 2);

        if (phase == 0) {
            p[i] = create_phase(RUNNABLE, (rand_r(seed) % 3) + 1);

        } else {
            p[i] = create_phase(IOBOUND, (rand_r(seed) % 3) + 1);
        }

    }


}

void *submission_worker(void *arg) {
    uint8_t jobs_created = 0;
    uint8_t jobs_destroyed = 0;


    SchedulerContext *ctx = arg;
    Queue *cpu = ctx->cpu;
    Queue *sub = ctx->finish;
    uint8_t id = ctx->owner_id;

    unsigned int seed = id + 1;

    while(1) {
        if (jobs_created < JOBS_PER_SUBMISSION) {
            Phase phases[PHASES_PER_JOB];
            create_phases(phases, &seed);

            Job *j = create_job(
                PHASES_PER_JOB, 
                jobs_created, 
                id, 
                phases
            );

            if (j == NULL) {
                exit(EXIT_FAILURE);
            }

            // Log before push_queue transfers ownership of the job,
            // so the SUBMIT entry always precedes its first EXECUTE.
            printf("[SUBMISSION] owner=%u job=%u event=SUBMIT phases=%u "
                   "to=CPU\n",
                (unsigned int)id,
                (unsigned int)jobs_created,
                (unsigned int)job_phase_amount(j));

            push_queue(cpu, j);

            jobs_created++;
        }


        while (remove_job_by_owner(sub, id) == 0) {
            jobs_destroyed++;
        }

        if (jobs_destroyed >= JOBS_PER_SUBMISSION) {
            break;
        }


        sleep(3);
    }
    return NULL;
}

