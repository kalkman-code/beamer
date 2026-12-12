#include <inttypes.h>
#include <math.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>

typedef struct { double deadline, cpu_seconds; uint64_t iterations; } Worker;

static double monotonic_seconds(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (double)now.tv_sec + (double)now.tv_nsec / 1e9;
}

static void *busy(void *argument) {
    Worker *worker = argument;
    struct timespec cpu_start, cpu_end;
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_start);
    uint64_t value = 1;
    while (monotonic_seconds() < worker->deadline) {
        for (int i = 0; i < 65536; ++i) value = value * 6364136223846793005ULL + 1;
        worker->iterations += 65536;
        // Keep the arithmetic observable to an optimising compiler.
        __asm__ volatile("" : "+r"(value));
    }
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu_end);
    worker->cpu_seconds = (double)(cpu_end.tv_sec - cpu_start.tv_sec) +
                         (double)(cpu_end.tv_nsec - cpu_start.tv_nsec) / 1e9;
    return NULL;
}

int main(int argc, char **argv) {
    if (argc != 3) return 2;
    char *end = NULL;
    long count = strtol(argv[1], &end, 10);
    if (!end || *end || count < 1 || count > 512) return 2;
    double seconds = strtod(argv[2], &end);
    if (!end || *end || !isfinite(seconds) || seconds <= 0 || seconds > 180) return 2;
    Worker *workers = calloc((size_t)count, sizeof(*workers));
    pthread_t *threads = calloc((size_t)count, sizeof(*threads));
    if (!workers || !threads) return 2;
    double started = monotonic_seconds();
    long created = 0;
    for (; created < count; ++created) {
        workers[created].deadline = started + seconds;
        if (pthread_create(&threads[created], NULL, busy, &workers[created])) break;
    }
    puts("ready");
    fflush(stdout);
    uint64_t iterations = 0;
    uint64_t minimum = UINT64_MAX;
    double cpu_seconds = 0;
    for (long i = 0; i < created; ++i) {
        pthread_join(threads[i], NULL);
        iterations += workers[i].iterations;
        if (workers[i].iterations < minimum) minimum = workers[i].iterations;
        cpu_seconds += workers[i].cpu_seconds;
    }
    printf("{\"threads\":%ld,\"seconds\":%.6f,\"cpu_seconds\":%.6f,"
           "\"minimum_worker_iterations\":%" PRIu64 ",\"iterations\":%" PRIu64 "}\n",
           created, monotonic_seconds() - started, cpu_seconds, minimum, iterations);
    free(threads);
    free(workers);
    return created == count ? 0 : 1;
}
