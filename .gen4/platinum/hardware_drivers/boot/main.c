/* SPDX-License-Identifier: MIT */
#include <nitro.h>
#include <ntr_host.h>
#include "../os/startup.h"

#ifdef _WIN32
#include <ntr_process.h>
#define _NSGetExecutablePath HG_GetExecutablePath
#define execv HG_ExecV
#define setenv HG_SetEnv
#define unsetenv HG_UnsetEnv
#else
#include <mach-o/dyld.h>
#endif
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "../../../../.gen4/common/audio/native_audio.h"
#include "nvram.h"

extern void NitroMain(void);
extern void SIM_pxiInit(void);
extern int SIM_procPxiThread(void *);
extern int SIM_procPxi7to9Thread(void *);
extern int HG_BackupSync(void);
extern volatile unsigned short s_reg_PAD_KEYINPUT;
#ifdef PLATINUM_GAME_OVERLAYS
extern int HG_PrepareGameOverlays(void);
#endif

static const char reset_key[] = "PLATINUM_RESET_PARAMETER";
static char executable[4096];
static char **launch_arguments;

_Noreturn void HG_NativeResetCartridge(u32 parameter)
{
    /* The original main accepts clean and error resets. Keep the reason
       across the native process restart alongside the persistent save. */
    if (parameter > 1 || setenv(reset_key, parameter ? "1" : "0", 1)) {
        fprintf(stderr, "Could not set Platinum reset parameter %u\n", parameter);
        abort();
    }

    CARD_WaitRomAsync();
    CARD_WaitBackupAsync();
    if (!HG_BackupSync()) {
        perror("Platinum save synchronization");
        abort();
    }
    HG_BackupClose();
    fflush(NULL);
    execv(executable, launch_arguments);
    perror("Platinum reset");
    abort();
}

int main(int argc, char **argv)
{
    HG_StartupMark("main");
#ifdef PLATINUM_GAME_OVERLAYS
    if (!HG_PrepareGameOverlays()) {
        perror("native overlay registration");
        return 1;
    }
    HG_StartupMark("bindings_ready");
    if (argc == 2 && !strcmp(argv[1], "--check-startup")) {
        puts("Native startup check: overlay images and bindings verified");
        return 0;
    }
#endif
    const char *cartridge = getenv("PLATINUM_CARTRIDGE");
    const char *save = getenv("PLATINUM_SAVE");
    const char *firmware = getenv("PLATINUM_FIRMWARE");
    if (argc != 1 || !cartridge || !*cartridge || !save || !*save || !firmware || !*firmware) {
        fprintf(stderr, "%s requires PLATINUM_CARTRIDGE, PLATINUM_SAVE and PLATINUM_FIRMWARE\n", argv[0]);
        return 2;
    }

    uint32_t executable_size = sizeof(executable);
    if (_NSGetExecutablePath(executable, &executable_size) != 0) {
        fputs("Platinum executable path is too long\n", stderr);
        return 2;
    }
    launch_arguments = argv;

    if (!HG_CartridgeInitialize(cartridge, (void *)HW_ROM_HEADER_BUF)) {
        perror(cartridge);
        return 2;
    }
    if (!HG_BackupOpen(save, 512 * 1024)) {
        perror(save);
        HG_CartridgeShutdown();
        return 2;
    }
    HG_StartupMark("cartridge_save_ready");

    *(vu32 *)HW_RED_RESERVED = HG_CartridgeIdentity();
    *(vu32 *)HW_BOOT_CHECK_INFO_BUF = HG_CartridgeIdentity();
    const char *reset = getenv(reset_key);
    *(vu32 *)HW_RESET_PARAMETER_BUF = reset && !strcmp(reset, "1");
    unsetenv(reset_key);

    SIM_pxiInit();
    if (!HG_NVRAM_Initialize(firmware)) {
        perror(firmware);
        HG_BackupClose();
        HG_CartridgeShutdown();
        return 2;
    }
    HG_SoundInitialize();
    HG_StartupMark("sound_ready");

    s_reg_PAD_KEYINPUT = 0x03FF;
    *(vu16 *)HW_BUTTON_XY_BUF = 0x2C00;

    if (!HG_RuntimeInitialize(HG_SoundRenderPCM)
        || !HG_CreateThread(SIM_procPxiThread, "PXI ARM7", NULL)
        || !HG_CreateThread(SIM_procPxi7to9Thread, "PXI ARM9", NULL)) {
        fputs("Platinum native runtime startup failed\n", stderr);
        return 2;
    }

    HG_StartupMark("nitro_main");
    NitroMain();
    CARD_WaitRomAsync();
    CARD_WaitBackupAsync();
    HG_BackupClose();
    HG_NVRAM_Shutdown();
    HG_CartridgeShutdown();
    return 0;
}
