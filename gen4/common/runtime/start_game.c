/* SPDX-License-Identifier: MIT */
/* Shared native entry point. NitroMain remains in the original engine. */
#include <nitro.h>
#include <ntr_host.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#ifdef _WIN32
#include <ntr_process.h>
#define _NSGetExecutablePath HG_GetExecutablePath
#define execv HG_ExecV
#define setenv HG_SetEnv
#define unsetenv HG_UnsetEnv
#else
#include <mach-o/dyld.h>
#endif

#include "nvram.h"
#include "runtime/runtime.h"
#include "runtime/startup.h"

extern void NitroMain(void);
extern void SIM_pxiInit(void);
extern int SIM_procPxiThread(void *);
extern int SIM_procPxi7to9Thread(void *);
extern int HG_BackupSync(void);
extern volatile unsigned short s_reg_PAD_KEYINPUT;
#if defined(HG_NATIVE_OVERLAYS) || defined(PLATINUM_GAME_OVERLAYS)
extern int HG_PrepareGameOverlays(void);
#endif
#ifdef HG_ORIGINAL_ARM7_WIRELESS
#include "wireless/arm7/runtime.h"
extern void HG_ConfigureArm7Runtime(int (*start)(void), void (*poll)(void));
#endif

#ifdef GEN4_PLATINUM
#include <nitro/os/common/systemCall.h>

/* BIOS SWI 0x0d returns the integer square root without touching CP state. */
u16 SVC_Sqrt(u32 input)
{
    u32 root = 0;
    u32 bit = 1u << 30;
    while (bit > input) {
        bit >>= 2;
    }
    while (bit) {
        if (input >= root + bit) {
            input -= root + bit;
            root = (root >> 1) + bit;
        } else {
            root >>= 1;
        }
        bit >>= 2;
    }
    return (u16)root;
}

#define GAME_PREFIX "PLATINUM"
#define GEN4_GAME_NAME "platinum"
static const char reset_key[] = "PLATINUM_RESET_PARAMETER";
#else
#define GAME_PREFIX "HEARTGOLD"
#ifndef GEN4_GAME_NAME
#define GEN4_GAME_NAME "heartgold"
#endif
extern void HG_NativeWirelessInitialize(void);
#endif

static char executable[4096];
static char **launch_arguments;

_Noreturn void HG_NativeResetCartridge(u32 parameter)
{
#ifdef GEN4_PLATINUM
    /* Preserve the reason for a clean or error reset across exec. */
    if (parameter > 1 || setenv(reset_key, parameter ? "1" : "0", 1)) {
#else
    if (parameter != 0) {
#endif
        fprintf(stderr, "Unsupported native reset parameter: 0x%08x\n", parameter);
        abort();
    }
    CARD_WaitRomAsync();
    CARD_WaitBackupAsync();
    if (!HG_BackupSync()) {
        perror("Native reset: save synchronization");
        abort();
    }
    HG_BackupClose();
    fflush(NULL);
    execv(executable, launch_arguments);
    perror("Native reset");
    abort();
}

static int initialize_runtime(void)
{
    HG_SoundInitialize();
    HG_StartupMark("sound_ready");
    s_reg_PAD_KEYINPUT = 0x03FF;
    *(vu16 *)HW_BUTTON_XY_BUF = 0x2C00;

    if (!HG_RuntimeInitialize(HG_SoundRenderPCM)) return 0;
    HG_StartupMark("desktop_ready");

#ifdef HG_ORIGINAL_ARM7_WIRELESS
    const char *station = getenv("HEARTGOLD_RADIO_STATION");
    if (station && *station) {
        OS_Init();
        HG_ConfigureArm7Runtime(HG_Arm7Start, HG_Arm7Poll);
    }
#endif

    if (!HG_CreateThread(SIM_procPxiThread, "PXI ARM7", NULL)
        || !HG_CreateThread(SIM_procPxi7to9Thread, "PXI ARM9", NULL)) return 0;
#ifndef GEN4_PLATINUM
    /* Hardware inputs are active-low. Verify the SDK reset combination. */
    if (PAD_Read() != 0 || PAD_DetectFold()) return 0;
    s_reg_PAD_KEYINPUT &= (u16)~0x030C;
    if ((PAD_Read() & 0x030C) != 0x030C) return 0;
    s_reg_PAD_KEYINPUT = 0x03FF;
    if (PAD_Read() != 0) return 0;
#endif
    return 1;
}

int main(int argc, char **argv)
{
    HG_StartupMark("main");
    uint32_t size = sizeof(executable);
    if (_NSGetExecutablePath(executable, &size) != 0) {
        fputs("Cannot resolve native executable path\n", stderr);
        return 2;
    }
    if (argc == 2 && !strcmp(argv[1], "--check-profile")) {
        Gen4Profile paths;
        if (!Gen4_ResolveProfile(GEN4_GAME_NAME, GAME_PREFIX, executable, &paths)) return 1;
        puts(paths.save);
        puts(paths.firmware);
        return 0;
    }
    launch_arguments = argv;
#if defined(HG_NATIVE_OVERLAYS) || defined(PLATINUM_GAME_OVERLAYS)
    if (!HG_PrepareGameOverlays()) {
        perror("native overlay registration");
        return 1;
    }
#endif
    HG_StartupMark("bindings_ready");
    if (argc == 2 && !strcmp(argv[1], "--check-startup")) {
        puts("Native startup check: resident images and every binding verified");
        return 0;
    }
    const char *cartridge = getenv(GAME_PREFIX "_CARTRIDGE");
#ifdef GEN4_PLATINUM
    if (argc != 1) return 2;
#else
    if (argc > 1) cartridge = argv[1];
#endif
    if (!cartridge || !*cartridge) {
        cartridge = Gen4_DefaultCartridge(GEN4_GAME_NAME, executable);
        if (!cartridge) return 2;
    }
    if (!HG_CartridgeInitialize(cartridge, (void *)HW_ROM_HEADER_BUF)) {
        perror(cartridge);
        return 2;
    }
    int status = 2;
    Gen4Profile profile;
    if (!Gen4_ResolveProfile(GEN4_GAME_NAME, GAME_PREFIX, executable, &profile)) goto close_rom;
    if (!HG_BackupOpen(profile.save, 512 * 1024)) {
        perror(profile.save);
        goto close_rom;
    }
    fprintf(stderr, "%s save: %s\n", GEN4_GAME_NAME, profile.save);
    HG_StartupMark("cartridge_save_ready");
    *(vu32 *)HW_RED_RESERVED = HG_CartridgeIdentity();
    *(vu32 *)HW_BOOT_CHECK_INFO_BUF = HG_CartridgeIdentity();
#ifdef GEN4_PLATINUM
    const char *reset = getenv(reset_key);
    *(vu32 *)HW_RESET_PARAMETER_BUF = reset && !strcmp(reset, "1");
    unsetenv(reset_key);
#endif
    SIM_pxiInit();
#ifndef GEN4_PLATINUM
    HG_NativeWirelessInitialize();
#endif
    if (!HG_NVRAM_Initialize(profile.firmware)) {
        perror(profile.firmware);
        goto close_save;
    }
    if (initialize_runtime()) {
        HG_StartupMark("nitro_main");
        NitroMain();
        CARD_WaitRomAsync();
        CARD_WaitBackupAsync();
        status = 0;
    } else {
        fputs("Native runtime startup failed\n", stderr);
    }
    HG_NVRAM_Shutdown();
close_save:
    HG_BackupClose();
close_rom:
    HG_CartridgeShutdown();
    return status;
}
