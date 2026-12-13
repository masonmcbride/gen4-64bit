#include <assert.h>
#include <ntr_process.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
int main(void) {
  uint32_t size = 0;
  assert(HG_GetExecutablePath(NULL, &size) == -1 && size > 1);
  char *path = malloc(size);
  assert(path);
  uint32_t short_size = 1;
  assert(HG_GetExecutablePath(path, &short_size) == -1 && short_size == size);
  assert(HG_GetExecutablePath(path, &size) == 0 &&
         strstr(path, "test_windows_process.exe"));
  assert(HG_SetEnv("GEN4_PROCESS_TEST", "first", 1) == 0);
  assert(HG_SetEnv("GEN4_PROCESS_TEST", "second", 0) == 0);
  assert(!strcmp(getenv("GEN4_PROCESS_TEST"), "first"));
  assert(HG_SetEnv("GEN4_PROCESS_TEST", "second", 1) == 0);
  assert(!strcmp(getenv("GEN4_PROCESS_TEST"), "second"));
  assert(HG_UnsetEnv("GEN4_PROCESS_TEST") == 0 && !getenv("GEN4_PROCESS_TEST"));
  free(path);
  puts("Win32 process path sizing and reset environment protocol: PASS");
  return 0;
}
