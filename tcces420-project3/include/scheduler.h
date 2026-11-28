#ifndef SCHEDULER
#define SCHEDULER
#include "utils.h"


#define CPU_WORKERS         8
#define IO_WORKERS          4
#define SUBMISSION_WORKERS  4

#define JOBS_PER_SUBMISSION 25
#define PHASES_PER_JOB      5
#define TOTAL_JOBS (SUBMISSION_WORKERS * JOBS_PER_SUBMISSION)


typedef struct SchedulerContext {
    Queue *cpu;
    Queue *io;
    Queue *finish;
    uint8_t owner_id;
} SchedulerContext;





int run_scheduler(void);






#endif