/* Finder needs a native executable. Keep the same launcher and environment as Terminal. */
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv) {
    char path[PATH_MAX];
    if (!realpath(argv[0], path)) {
        perror("Kvit Voice Trainer");
        return 1;
    }
    char *slash = strrchr(path, '/');
    if (!slash) return 1;
    *slash = '\0';
    const char *relative = "/../Resources/trainer/kvit-voice-trainer";
    if (strlen(path) + strlen(relative) >= sizeof(path)) return 1;
    strcat(path, relative);
    argv[0] = path;
    if (argc > 1 && !strncmp(argv[1], "-psn_", 5)) argv[1] = NULL;
    execv(path, argv);
    perror("Kvit Voice Trainer");
    return 1;
}
