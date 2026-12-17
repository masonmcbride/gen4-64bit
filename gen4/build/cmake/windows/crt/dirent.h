#pragma once
#include <errno.h>
#include <io.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

#define S_ISDIR(mode) (((mode) & _S_IFMT) == _S_IFDIR)
struct dirent { char *d_name; };
typedef struct {
    intptr_t handle;
    struct _finddatai64_t data;
    struct dirent entry;
} DIR;

static inline DIR *opendir(const char *path)
{
    size_t length = strlen(path) + 3;
    char *pattern = (char *)malloc(length);
    DIR *dir = (DIR *)calloc(1, sizeof(DIR));
    if (!dir || !pattern) {
        free(pattern);
        free(dir);
        return NULL;
    }
    snprintf(pattern, length, "%s/*", path);
    dir->handle = _findfirsti64(pattern, &dir->data);
    free(pattern);
    if (dir->handle == -1) {
        free(dir);
        return NULL;
    }
    return dir;
}

static inline struct dirent *readdir(DIR *dir)
{
    if (dir->entry.d_name && _findnexti64(dir->handle, &dir->data) == -1) {
        if (errno == ENOENT) errno = 0;
        return NULL;
    }
    dir->entry.d_name = dir->data.name;
    return &dir->entry;
}

static inline int closedir(DIR *dir)
{
    int result = _findclose(dir->handle);
    free(dir);
    return result;
}
