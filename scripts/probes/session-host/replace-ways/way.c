// Stands in for a host that is replaced: `way exec|successor OTHER DIR` starts a program, is replaced by OTHER
// (in place with exec, or by a successor process that it starts before it exits), and OTHER starts a second
// program. Both write their pids to DIR. `way who PID` prints which process macOS holds responsible for PID:
// privacy prompts and Local Network settings name that process's app.
#include <libproc.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
extern char **environ;
int responsibility_get_pid_responsible_for_pid(pid_t);

static pid_t start_sleep(void) {
    pid_t pid;
    char *argv[] = {"/bin/sleep", "30", NULL};
    posix_spawn(&pid, argv[0], NULL, NULL, argv, environ);
    return pid;
}

static void note(const char *dir, const char *name, pid_t pid) {
    char path[1024];
    snprintf(path, sizeof path, "%s/%s", dir, name);
    FILE *f = fopen(path, "w");
    fprintf(f, "%d\n", pid);
    fclose(f);
}

int main(int argc, char **argv) {
    if (argc == 3 && !strcmp(argv[1], "who")) {
        pid_t pid = atoi(argv[2]), r = responsibility_get_pid_responsible_for_pid(pid);
        char self[PROC_PIDPATHINFO_MAXSIZE] = "?", resp[PROC_PIDPATHINFO_MAXSIZE] = "?";
        proc_pidpath(pid, self, sizeof self);
        proc_pidpath(r, resp, sizeof resp);
        printf("%s (pid %d) -> responsible %s (pid %d)\n", strrchr(self, '/') + 1, pid, strrchr(resp, '/') + 1, r);
        return 0;
    }
    if (argc == 4 && !strcmp(argv[1], "after")) {
        note(argv[3], "host-after", getpid());
        note(argv[3], "program-after", start_sleep());
        sleep(30);
        return 0;
    }
    if (argc != 4) return 2;
    const char *dir = argv[3];
    note(dir, "host-before", getpid());
    note(dir, "program-before", start_sleep());
    usleep(300000);
    char *next[] = {argv[2], "after", argv[2], (char *)dir, NULL};
    if (!strcmp(argv[1], "exec")) {
        execv(argv[2], next);
        return 1;
    }
    pid_t successor;
    posix_spawn(&successor, argv[2], NULL, NULL, next, environ);
    return 0;
}
