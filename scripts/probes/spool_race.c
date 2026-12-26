// Who gets a file of the spool when a hook takes it back while the core claims it? The file operations are those of
// core/crates/cli/src/spool.rs and Owner::empty, without the database: four leavers write x.partial, rename it to x.json
// and take it back; one core lists the folder, renames each x.json to x.taken.json, reads it and removes it.
//   cc -O1 -o /tmp/spool_race scripts/probes/spool_race.c && /tmp/spool_race unlink 15 && /tmp/spool_race rename 15
// On APFS (macOS 27.2.1) some files that are taken back by unlink are read by the core too, and none by rename.
#include <dirent.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define HOOKS 4
#define MOST 400000
#define PATH 1200

static char folder[] = "/tmp/spool-race-XXXXXX", text[600];
static int by_unlink, made[HOOKS];
static atomic_int ended;
static atomic_uchar back[HOOKS][MOST], taken[HOOKS][MOST];

static void *hook(void *which) {
    long k = (long)which;
    char partial[PATH], done[PATH];
    for (int i = 0; i < MOST && !ended; i++) {
        snprintf(partial, PATH, "%s/%ld-%d.partial", folder, k, i);
        snprintf(done, PATH, "%s/%ld-%d.json", folder, k, i);
        int file = open(partial, O_CREAT | O_EXCL | O_WRONLY, 0600);
        if (file < 0 || write(file, text, sizeof text) != sizeof text) abort();
        close(file);
        if (rename(partial, done)) abort();
        made[k] = i + 1;
        usleep(arc4random_uniform(200));
        back[k][i] = !(by_unlink ? unlink(done) : rename(done, partial));
        if (!by_unlink) unlink(partial);
    }
    return NULL;
}

static void *core(void *none) {
    char done[PATH], claimed[PATH], read_text[sizeof text], end[40];
    while (!ended) {
        DIR *list = opendir(folder);
        for (struct dirent *entry; (entry = readdir(list));) {
            long k;
            int i;
            if (sscanf(entry->d_name, "%ld-%d.%39s", &k, &i, end) != 3 || strcmp(end, "json")) continue;
            snprintf(done, PATH, "%s/%s", folder, entry->d_name);
            snprintf(claimed, PATH, "%s/%ld-%d.taken.json", folder, k, i);
            if (rename(done, claimed)) continue;
            int file = open(claimed, O_RDONLY);
            taken[k][i] = file >= 0 && read(file, read_text, sizeof text) == sizeof text;
            if (file >= 0) close(file);
            unlink(claimed);
        }
        closedir(list);
    }
    return none;
}

int main(int count, char **words) {
    if (count != 3 || !mkdtemp(folder)) return fprintf(stderr, "Use spool_race unlink|rename SECONDS.\n"), 1;
    by_unlink = !strcmp(words[1], "unlink");
    pthread_t threads[HOOKS + 1];
    for (long k = 0; k < HOOKS; k++) pthread_create(&threads[k], NULL, hook, (void *)k);
    pthread_create(&threads[HOOKS], NULL, core, NULL);
    sleep((unsigned)atoi(words[2]));
    ended = 1;
    for (int k = 0; k <= HOOKS; k++) pthread_join(threads[k], NULL);
    long files = 0, given = 0, applied = 0, both = 0;
    for (int k = 0; k < HOOKS; k++)
        for (int i = 0; i < made[k]; i++) {
            files++, given += back[k][i], applied += taken[k][i], both += back[k][i] && taken[k][i];
        }
    printf("taken back by %s: %ld files, %ld taken back, %ld read by the core, %ld by both\n", words[1], files, given, applied, both);
    char left[PATH];
    DIR *list = opendir(folder);
    for (struct dirent *entry; (entry = readdir(list));) {
        snprintf(left, PATH, "%s/%s", folder, entry->d_name);
        if (entry->d_name[0] != '.') unlink(left);
    }
    closedir(list);
    return rmdir(folder);
}
