#include "scheduler.h"
#include "cpu.h"
#include "io.h"
#include "submission.h"



int run_scheduler(void) {

    printf("[SCHEDULER] event=START cpu_workers=%d io_workers=%d "
           "submitters=%d jobs_per_submitter=%d total_jobs=%d\n",
           CPU_WORKERS, IO_WORKERS, SUBMISSION_WORKERS,
           JOBS_PER_SUBMISSION, TOTAL_JOBS);

    Queue *cpu = create_queue();
    Queue *io = create_queue();
    Queue *sub = create_queue();


    SchedulerContext cxtWorker = {
        .cpu = cpu,
        .io = io,
        .finish = sub,
        .owner_id = 0
    };

    SchedulerContext cxtSub[SUBMISSION_WORKERS];

    for (int i = 0; i < SUBMISSION_WORKERS; ++i) {
        cxtSub[i] = (SchedulerContext) {
            .cpu = cpu,
            .io = io,
            .finish = sub,
            .owner_id = i
        };
    }

    pthread_t cpu_threads[CPU_WORKERS];
    pthread_t io_threads[IO_WORKERS];
    pthread_t sub_threads[SUBMISSION_WORKERS];

    for (int i = 0; i < CPU_WORKERS; ++i) {
        int result = pthread_create(
            &cpu_threads[i],
            NULL,
            cpu_worker,
            &cxtWorker
        );

        if (result != 0) {
            fprintf(stderr, "[ERROR] pthread_create: %s\n",
                    strerror(result));
            exit(EXIT_FAILURE);
        }
    }

    for (int i = 0; i < IO_WORKERS; ++i) {
        int result = pthread_create(
            &io_threads[i],
            NULL,
            io_worker,
            &cxtWorker
        );

        if (result != 0) {
            fprintf(stderr, "[ERROR] pthread_create: %s\n",
                    strerror(result));
            exit(EXIT_FAILURE);
        }
    }

    for (int i = 0; i < SUBMISSION_WORKERS; ++i) {
        int result = pthread_create(
            &sub_threads[i],
            NULL,
            submission_worker,
            &cxtSub[i]
        );

        if (result != 0) {
            fprintf(stderr, "[ERROR] pthread_create: %s\n",
                    strerror(result));
            exit(EXIT_FAILURE);
        }
    }

    for (int i = 0; i < SUBMISSION_WORKERS; ++i) {
        pthread_join(sub_threads[i], NULL);
    }

    close_queue(cpu, CPU_WORKERS);
    close_queue(io, IO_WORKERS);

    for (int i = 0; i < CPU_WORKERS; ++i) {
        pthread_join(cpu_threads[i], NULL);
    }

    for (int i = 0; i < IO_WORKERS; ++i) {
        pthread_join(io_threads[i], NULL);
    }

    destroy_queue(&cpu);
    destroy_queue(&io);
    destroy_queue(&sub);

    printf("[SCHEDULER] event=SHUTDOWN status=NORMAL\n");

    return 0;

}