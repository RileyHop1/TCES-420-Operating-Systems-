#include "cpu.h"


void *cpu_worker(void *arg) {
    SchedulerContext *ctx = arg;

    while (1) {
        Job *j = pop_queue(ctx->cpu);
        if (j == NULL) break;

        unsigned int id = job_id(j);

        // Read-only values captured for logging.
        unsigned int owner = job_owner_id(j);
        unsigned int phase_num = (unsigned int)job_phase_index(j) + 1;
        unsigned int total = (unsigned int)job_phase_amount(j);

        const Phase *p = job_current_phase(j);
        uint32_t d = phase_duration(p);

        // Execute the CPU phase.
        printf("[CPU] owner=%u job=%u event=EXECUTE phase=%u total=%u "
               "type=%s duration=%u\n",
               owner, id, phase_num, total,
               phase_state_name(phase_state(p)), (unsigned int)d);

        sleep(d);
        p = advance_phase(j);

        // Handle completed jobs.
        if (p == NULL) {
            printf("[CPU] owner=%u job=%u event=COMPLETE phase=%u total=%u "
                   "from=CPU to=FINISHED\n",
                   owner, id, phase_num, total);
            push_queue(ctx->finish, j);
            continue;
        }

        Job_State state = phase_state(p);

        // Schedule the next phase.
        switch (state) {
            case RUNNABLE:
                printf("[CPU] owner=%u job=%u event=TRANSITION phase=%u total=%u "
                       "from=CPU to=CPU\n",
                       owner, id, phase_num, total);
                push_queue(ctx->cpu, j);
                break;

            case IOBOUND:
                printf("[CPU] owner=%u job=%u event=TRANSITION phase=%u total=%u "
                       "from=CPU to=IO\n",
                       owner, id, phase_num, total);
                push_queue(ctx->io, j);
                break;

            default:
                fprintf(stderr, "[ERROR] Unknown job state\n");
                exit(EXIT_FAILURE);
        }
    }

    return NULL;
}