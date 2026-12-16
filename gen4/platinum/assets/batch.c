/* Execute short, independent converter commands without starting a process per file. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int convert(int argc, char **argv);

int main(int argc, char **argv)
{
    if (argc != 2 || strcmp(argv[1], "--batch") != 0)
        return convert(argc, argv);
    char line[16384];
    char *args[512];
    args[0] = argv[0];
    while (fgets(line, sizeof(line), stdin)) {
        if (!strchr(line, '\n')) return 2;
        line[strcspn(line, "\r\n")] = 0;
        int count = 1;
        for (char *field = line; field;) {
            if (count == 511) return 2;
            args[count++] = field;
            field = strchr(field, '\t');
            if (field) *field++ = 0;
        }
        args[count] = NULL;
        int result = convert(count, args);
        if (result) {
            fprintf(stderr, "%s failed on %s\n", argv[0], args[1]);
            return result;
        }
    }
    return ferror(stdin) != 0;
}
