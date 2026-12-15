"""Build and audit the original ARM7 driver, its OS services, and ARM9 WM callers."""
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'compiler/guest32'))
from image import incremental_frontend_flags
from compilation import publish_dependencies
from nitro_wireless import (check_closure, compile_providers, compile_requests, compile_runtime,
                            compile_split, lower_image, translate_veneers)
from source_rules import dispatch, file_sha256, path_parser, write_if_changed


DATA_MEMBERS = ('sub/asm/wireless_rodata.s', 'sub/lib/asm/wmsp_bss.s',
                'sub/asm/rtc_wvr_bss.s')


SERVICES=('OS_thread.c','OS_message.c','OS_mutex.c','OS_alloc.c',
          'to90_arm7_alarm_prefix.c','OS_valarm.c','OS_tick.c','OS_timer.c',
          'OS_interrupt.c','OS_irqTable.c','OS_irqHandler.c','os_alarm_handler.c',
          'os_terminate.c','math_count_population.c')


def arguments(*required, optional=()):
    return path_parser(__doc__, *required, optional=optional).parse_args()


def loader_main():
    """Adapt the pinned ARM7 WVR loader, without advertising an absent WM backend."""
    source, output = map(Path, sys.argv[1:])
    text = source.read_text()
    if file_sha256(source) != "a075af29fcf7e0eced4f1b62ac1a3475849f2d0050e67d20dd046a4fa9b62175":
        raise ValueError("Review changed ARM7 WVR source")

    def change(old, new, count=1):
        nonlocal text
        if text.count(old) != count:
            raise ValueError(f'Expected {count} WVR occurrences of {old!r}')
        text = text.replace(old, new)

    change('#include <nitro/types.h>', '#include <nitro.h>\n#include <stdint.h>\n#include <stdio.h>\n#include <pthread.h>\n#include <ntr_host.h>\nextern pthread_mutex_t osiThreadMutex;')
    change('#include <nitro/pxi/fifo_shared.h>', '#include <nitro/pxi/common/fifo.h>')
    change('#define REG_POWCNT2  (*(volatile u16 *)0x04000304)', '#define REG_POWCNT2 s_reg_SND_POWCNT')
    # The native OS thread record and pointers cannot inhabit the DS byte-sized BSS.
    change('extern u8 WVR_BSS_START[]; // +0 initialized flag, +8 heap handle, +16 0xA4 bytes cleared by WVR_Init', '')
    change('extern u8 wvrWlStack[0x600];', 'static struct { u8 thread[0x400]; u8 wl[0x600]; } wvrStacks;\n#define wvrWlStack wvrStacks.wl')
    change('    *(s32 *)(WVR_BSS_START + 8) = heapHandle;\n    *WVR_BSS_START = 1;\n    MI_CpuFill8(WVR_BSS_START + 16, 0, 0xA4);',
           '    wvrStatus.callback = (void *)(intptr_t)heapHandle;\n    wvrStatus.state = WVR_STATE_IDLE;\n    MI_CpuFill8(&wvrThread, 0, sizeof(wvrThread));')
    # Use the existing, separate ARM7 simulator transport. WM payloads are pointers;
    # WVR payloads remain 32-bit protocol words.
    change('void PXI_SetFifoRecvCallback(int tag, void *callback);', '')
    change('int PXI_SendWordByFifo(int tag, u32 data, int error);', '')
    change('void PMi_SetLED(int led);', '')
    for name, replacement, count in (
        ('PM_SetLEDPattern', 'HG_WvrArm7SetLEDPattern', 2), ('PMi_SetLED', 'HG_WvrArm7SetLED', 2),
        ('PXI_SetFifoRecvCallback', 'PXI_SetFifoRecvCallback7', 3), ('PXI_SendWordByFifo', 'PXI_SendWordByFifo7', 4),
    ):
        change(name + '(', replacement + '(', count)
    change('void WvrPxiReceiveCallback(int tag, u32 word, int error)',
           'void WvrPxiReceiveCallback(PXIFifoTag tag, uPtr word, BOOL error)', 2)
    change('void WvrPxiWmSubstituteCallback(int tag, void *buf, int error)',
           'void WvrPxiWmSubstituteCallback(PXIFifoTag tag, uPtr data, BOOL error)', 2)
    change('    u16 *p = buf;\n    u16 command = *p;\n    if (p) {', '    u16 *p = (u16 *)data;\n    if (p) {\n        u16 command = *p;')
    change('(u32)p, FALSE', '(uPtr)p, FALSE')
    change('    WvrInitParam param;', '    WvrInitParam param = {0};')
    # Use the actual WL declaration. The ARM32 WVR spelling uses integer slots
    # for queue pointers/heap unions and is not an LP64 ABI for WL_InitDriver.
    def declaration(header, name):
        record, = re.findall(rf'typedef struct {name} \{{.*?\}} {name};', header, re.S)
        return record

    wl_header = (source.parents[2] / 'include/wl_internal.h').read_text()
    wl_records = [declaration(wl_header, name) for name in ('WlHeapParam', 'WlInitParam')]
    change(declaration(text, 'WvrInitParam'), '#include "wl_init_layout.h"\ntypedef WlInitParam WvrInitParam;')
    for old, new in (('param.unk_0c', 'param.priority'), ('param.unk_20', 'param.heap.mode'),
                     ('param.unk_24', 'param.heap.source.arena'), ('param.staElement', 'param.camTable'),
                     ('param.unk_30', 'param.camTableSize')):
        change(old, new)
    change('    param.callback = callback;', '    param.heap.sink.heap = (u32)(intptr_t)callback;')
    # SDK_PORT starts its host worker at OS_CreateThread rather than wakeup, and
    # its worker wrapper calls OS_ExitThread when the entry returns. Preserve the
    # original WAITING -> READY -> TERMINATED sequence and exit exactly once.
    for name in ('WvrStartUpThread', 'WvrTerminateThread'):
        change(f'void {name}(void *arg) {{', f'void {name}(void *arg) {{\n    while (wvrThread.state == OS_THREAD_STATE_WAITING) HG_Delay(1);')
    change('    OS_ExitThread();', '    return; /* Native SDK worker performs OS_ExitThread exactly once. */', 2)
    # Host IRQ masking is thread-local; use the SDK's thread-list mutex while
    # reading membership, matching its insertion/removal synchronization.
    change('    for (p = OSi_ThreadInfo.list;', '    pthread_mutex_lock(&osiThreadMutex);\n    for (p = OSi_ThreadInfo.list;')
    for value in (0, 1):
        line = f'                return {value};'
        change(line, '                pthread_mutex_unlock(&osiThreadMutex);\n' + line)
    change('    }\n    return 0;\n}\n\nvoid WvrPxiReceiveCallback(',
           '    }\n    pthread_mutex_unlock(&osiThreadMutex);\n    return 0;\n}\n\nvoid WvrPxiReceiveCallback(')
    # Native VRAM is a host allocation, not an executable ARM7 image. No driver
    # shelter image is installed by this bootstrap; reject such an image explicitly.
    change('        MIi_CpuCopyFast(wvrStatus.image, (u32 *)0x06000000, wvrStatus.imageSize);', '        __builtin_trap(); /* ARM7 executable images require native providers. */')
    change('        MIi_CpuClearFast(0, (u32 *)0x06000000, wvrStatus.imageSize);', '        __builtin_trap(); /* See startup image admission above. */')

    def forward(signature, name, target):
        result, args = signature.split(name)
        arguments = 'param, config' if name == '__VENEER_WMSP_Init' else ''
        prefix = '' if result.strip() == 'void' else 'return '
        return f'{result.strip()} {name}{args} {{ {prefix}{target}({arguments}); }}'

    text, veneers = translate_veneers(text, forward)
    if len(veneers) != 6:
        raise ValueError('Expected six WVR driver veneers')
    # Do not link a different SDK's WMSPWork under the original WmspWork ABI.
    # This port can advertise readiness only once a complete original backend has
    # native implementations, admitted through one explicit typed contract.
    imports = dict(WMSP_Init='init', WMSP_CancelVAlarm='cancelVAlarm', WMSP_CancelAllAlarms='cancelAllAlarms',
                   WMSP_GetRequestThread='requestThread', WMSP_GetIndicateThread='indicateThread',
                   WL_Terminate='terminate', WMSP_GetBuffer4Callback2Wm9='callbackBuffer',
                   WMSP_ReturnResult2Wm9='returnResult', HG_WvrArm7SetLEDPattern='setLEDPattern', HG_WvrArm7SetLED='setLED')
    prefix = '''#include "arm7.h"
    #include <stddef.h>
    _Static_assert(__builtin_types_compatible_p(__typeof__(&WvrPxiReceiveCallback), PXIFifoCallback), "native WVR PXI ABI");
    _Static_assert(__builtin_types_compatible_p(__typeof__(&WvrPxiWmSubstituteCallback), PXIFifoCallback), "native WM PXI ABI");
    _Static_assert(offsetof(WvrStatus, image) == 8 && sizeof(WvrStatus) == 32, "native WVR status");
    _Static_assert(offsetof(WvrInitParam, requestQueue) == 24 && offsetof(WvrInitParam, indicateQueue) == 32, "native WL queue pointers");
    _Static_assert(offsetof(WvrInitParam, heap) == 48 && offsetof(WvrInitParam, camTable) == 72 && sizeof(WvrInitParam) == 88, "native original WL init block");
    static const HG_WvrArm7Backend *HG_wvrBackend;
    '''
    prefix += '\n'.join(f'#define {name} HG_wvrBackend->{field}' for name, field in imports.items())
    prefix += '\n#define wmspW (*HG_wvrBackend->work)'
    change('#pragma force_active on', prefix + '\n#pragma force_active on')
    text += '''
    WvrStatus wvrStatus;
    OSThread wvrThread;
    u8 wvrWlWork[0x700];
    u8 wvrWlStaElement[0x1c0];

    BOOL HG_WvrArm7Initialize(const HG_WvrArm7Backend *backend, s32 heapHandle) {
        if (HG_wvrBackend) return FALSE; /* Initialization owns live callbacks/BSS. */
        if (!backend || !backend->init || !backend->cancelVAlarm || !backend->cancelAllAlarms ||
            !backend->requestThread || !backend->indicateThread || !backend->terminate ||
            !backend->callbackBuffer || !backend->returnResult || !backend->work ||
            !backend->setLEDPattern || !backend->setLED) {
            fputs("ARM7 WVR unavailable: original native WMSP/WL backend is not linked; readiness withheld\\n", stderr);
            return FALSE;
        }
        HG_wvrBackend = backend;
        WVR_Init(heapHandle);
        return TRUE;
    }
    '''
    internal = source.parents[2] / 'include/wmsp_internal.h'
    header = internal.read_text().replace('#include "WM.h"', '#include <nitro/wm.h>')
    header = re.sub(r'#include <nitro/(?:os|mi)/[^>]+>', '#include <nitro.h>', header)
    header = header.replace('u32 MATH_CountPopulation(u32 value);', '')
    header = header.replace('void PM_SetLEDPattern(int pattern);', '')
    header = header.replace('void WMSP_Init(u8 *driver, u32 *config);',
                            'void WMSP_Init(struct WlInitParam *driver, u32 *config);')
    header = '#include "wl_init_layout.h"\n' + header
    write_if_changed(output.parent / 'wmsp_internal.h', header)
    write_if_changed(output.parent / 'wl_init_layout.h',
        '#ifndef HG_WL_INIT_LAYOUT_H\n#define HG_WL_INIT_LAYOUT_H\n#include <nitro.h>\n' +
        '\n'.join(wl_records) + '\n#endif\n')
    write_if_changed(output, text)


def arm7_main():
    args = arguments('game', 'build', 'out', 'llvm-bin', optional=('lowerer', 'codegen', 'depfile'))
    game, out = args.game.resolve(), args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if args.depfile:
        (out/'complete.stamp').unlink(missing_ok=True)
    sources = sorted(source for pattern in ('wl_*.c', 'wmsp_*.c')
                     for source in (game/'sub/lib/src').glob(pattern))
    if not sources:
        raise ValueError('Original ARM7 wireless sources missing')
    includes = [args.build/'include', game/'sub/include', game/'sub/lib/include',
                game/'sub/lib/NitroSDK/include', game/'lib/include', game/'lib/NitroSDK/include',
                game/'include', game/'include/library']
    results, dependencies = compile_split(args.llvm_bin / 'clang', sources, includes, out, args.codegen)
    if args.lowerer:
        for artifact in ("image-evidence.json", "wireless-audit.a"):
            (out / artifact).unlink(missing_ok=True)
        lower_image(game, out, args.llvm_bin.resolve(), args.lowerer.resolve(), results, DATA_MEMBERS)
    if args.depfile:
        publish_dependencies(args.depfile, out / "complete.stamp", dependencies)


def runtime_main():
    args = arguments('build', 'llvm-bin', 'lowerer', optional=('game',))
    game = (args.game or ROOT.parents[1] / 'upstream/pokeheartgold').resolve()
    runtime = ROOT / 'wireless/arm7'
    compile_runtime(game, args.build.resolve() / 'wl-arm7-guest32', args.llvm_bin.resolve(),
                    args.lowerer.resolve(), link_script=game / 'sub/ichneumon_sub.lsf',
                    boot=runtime / 'boot.c',
                    services=SERVICES, data_members=DATA_MEMBERS, expected_members=85)


def compile_wm(stage):
    args = arguments('game', 'build', 'out', 'llvm-bin', 'lowerer')
    stage(args, incremental_frontend_flags(args.game.resolve(), args.build.resolve()))


def check_main():
    raise SystemExit(check_closure(arguments('check-closure').check_closure))


if __name__ == "__main__":
    dispatch('wl_arm7_guest32',
             wl_arm7_guest32=arm7_main,
             native_wvr_arm7=loader_main,
             wl_arm7_image=check_main,
             wl_arm7_runtime=runtime_main,
             wm_guest32=lambda: compile_wm(compile_requests),
             wm_guest32_providers=lambda: compile_wm(compile_providers))
