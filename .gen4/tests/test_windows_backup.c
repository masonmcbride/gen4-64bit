/* Disposable save only. Verify the reference flash and preservation contract.
 */
#define WIN32_LEAN_AND_MEAN
#include <assert.h>
#include <ntr_host.h>
#include <stdio.h>
#include <string.h>
#include <windows.h>
int HG_BackupSync(void);
int main(int argc, char **argv) {
  assert(argc == 2);
  char path[4096];
  snprintf(path, sizeof path, "%s/backup-%lu.tmp", argv[1],
           GetCurrentProcessId());
  /* CREATE_NEW inside HG_BackupOpen prevents replacing an existing file. */
  assert(GetFileAttributesA(path) == INVALID_FILE_ATTRIBUTES);
  assert(HG_BackupOpen(path, 8192));
  assert(HG_BackupSize() == 8192);
  unsigned char bytes[8], input[8];
  memset(input, 0x5a, sizeof input);
  assert(HG_BackupRead(8184, bytes, 8));
  for (unsigned i = 0; i < 8; ++i)
    assert(bytes[i] == 0xff);
  assert(!HG_BackupRead(8191, bytes, 2));
  assert(!HG_BackupErase(8191, 2));
  assert(HG_BackupWrite(8184, input, 8, 0));
  assert(HG_BackupVerify(8184, input, 8));
  HANDLE competing =
      CreateFileA(path, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, NULL,
                  OPEN_EXISTING, 0, NULL);
  assert(competing == INVALID_HANDLE_VALUE &&
         GetLastError() == ERROR_SHARING_VIOLATION);
  memset(input, 0xf0, 8);
  assert(HG_BackupWrite(8184, input, 8, 1));
  assert(HG_BackupRead(8184, bytes, 8));
  for (unsigned i = 0; i < 8; ++i)
    assert(bytes[i] == 0x50);
  assert(HG_BackupSync());
  HG_BackupClose();
  assert(!HG_BackupOpen(path, 4096)); /* Wrong size cannot truncate the save. */
  assert(HG_BackupOpen(path, 8192));
  assert(HG_BackupRead(8184, input, 8));
  assert(!memcmp(bytes, input, 8));
  assert(HG_BackupErase(8184, 8));
  assert(HG_BackupRead(8184, bytes, 8));
  for (unsigned i = 0; i < 8; ++i)
    assert(bytes[i] == 0xff);
  HG_BackupClose();
  assert(DeleteFileA(path));
  puts("Win32 backup: preservation, exclusive writer, boundaries, "
       "program/erase and persistence PASS");
  return 0;
}
