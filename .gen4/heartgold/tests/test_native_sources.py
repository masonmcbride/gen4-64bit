"""Focused regressions for source-validated native representation changes."""
import argparse
import importlib.util
import hashlib
import json
from pathlib import Path
import re
import subprocess
from fixture_state import run as fixture_run, workspace as fixture_workspace, load_json
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
GAME = ROOT / "upstream/pokeheartgold"
WORK = None
spec = importlib.util.spec_from_file_location("native_sources", ROOT / "cmake/native_sources.py")
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


def semantic_adapt(relative, original):
    result = native.adapt(relative, original, GAME)
    for quoted, angled in native.coordinated_header_edits(relative, native.apply_pristine_compat(relative, original)):
        result = result.replace(angled, quoted)
    return result


def expected_common_storage(relative, text):
    if relative == 'lib/NitroDWC/src/net_common.c':
        text = text.replace('MI_CpuFill8(&p, 0, 12);', 'MI_CpuFill8(&p, 0, sizeof(p));')
        text = text.replace('DWC_Alloc(4, 7712)', 'DWC_Alloc(4, sizeof(NetAuthWork))')
        text = text.replace('MI_CpuFill8(allocated, 0, 7712)', 'MI_CpuFill8(allocated, 0, sizeof(NetAuthWork))')
        text = text.replace('DWC_Free(4, gDwcNasLoginWork, 7712)',
                            'DWC_Free(4, gDwcNasLoginWork, sizeof(NetAuthWork))')
    return text


def easy_chat_resource(member):
    import struct
    archive = (GAME / 'files/a/0/7/6').read_bytes()
    cursor = 16
    while cursor < len(archive):
        tag, size = struct.unpack_from('<4sI', archive, cursor)
        if tag == b'BTAF':
            start, end = struct.unpack_from('<II', archive, cursor + 12 + member * 8)
        if tag == b'GMIF':
            asset = archive[cursor + 8 + start:cursor + 8 + end]
        cursor += size
    if asset[0] != 0x10:
        return asset
    length = int.from_bytes(asset[1:4], 'little')
    image, cursor = bytearray(), 4
    while len(image) < length:
        flags = asset[cursor]; cursor += 1
        for bit in range(7, -1, -1):
            if len(image) == length: break
            if flags & (1 << bit):
                a, b = asset[cursor:cursor+2]; cursor += 2
                distance = ((a & 15) << 8 | b) + 1
                for _ in range((a >> 4) + 3): image.append(image[-distance])
            else:
                image.append(asset[cursor]); cursor += 1
    return bytes(image)


class NativeSourceAdaptations(unittest.TestCase):
    def test_source_templates_follow_the_checkout_path(self):
        from unittest.mock import patch
        with patch.object(native, '__file__', '/tmp/a different checkout/cmake/native_sources.py'):
            for relative in ('src/party_menu.c', 'src/screen_fade.c'):
                original = (GAME / relative).read_text()
                output = native.adapt(relative, original, GAME)
                self.assertIn('/tmp/a different checkout/', output)
                self.assertNotIn(str(ROOT), output)
                self.assertNotIn('$PROJECT_ROOT', output)

    def test_catalogue_cache_observes_changes_and_rejects_truncated_gzip(self):
        import gzip
        from native_image_graph import read_catalogue
        with tempfile.TemporaryDirectory(dir=WORK) as directory:
            path = Path(directory) / 'catalogue.json.gz'
            path.write_bytes(gzip.compress(b'{"version":1}', mtime=0))
            self.assertEqual(read_catalogue(path), {'version': 1})
            path.write_bytes(gzip.compress(b'{"version":2}', mtime=0))
            self.assertEqual(read_catalogue(path), {'version': 2})
            path.write_bytes(path.read_bytes()[:-3])
            with self.assertRaises((EOFError, OSError)):
                read_catalogue(path)

    def test_patch_engine_rejects_corrupt_output_and_invalid_edits(self):
        import copy
        relative = 'src/pokemon_summary_scene.c'
        original = (GAME / relative).read_text()
        record = native._source_catalogue['native_patches'][relative]
        expected = native.adapt(relative, original, GAME)
        self.assertEqual(native.apply_patch_record(relative, original, record), expected)
        for edits in ([[-1, 0, '']], [[0, len(original.splitlines()) + 1, '']],
                      [[2, 1, ''], [1, 1, '']], [[0, -1, '']], [[0, 0, 42]]):
            damaged = copy.deepcopy(record)
            damaged['edits'] = edits
            with self.subTest(edits=edits), self.assertRaisesRegex(ValueError, 'Invalid native adaptation patch'):
                native.apply_patch_record(relative, original, damaged)
        damaged = copy.deepcopy(record)
        damaged['output_sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'output drift'):
            native.apply_patch_record(relative, original, damaged)
        with self.assertRaisesRegex(ValueError, 'source drift'):
            native.apply_patch_record(relative, original + '// changed', record)

    def test_irq_edits_match_previous_outputs_and_reject_drift(self):
        # Hashes capture the complete outputs of the former embedded snapshots.
        expected = {
            'src/application/battle_room_results.c': 'e34eea9e5e02dc9f61b2dfa2c3f7541cca48d7de86a761efe15db8fd590a498f',
            'src/application/plaza_game_mime_jr_top.c': 'ecb8f39b3b2dde241af051fd8dee385a9ff5ff53164fc9431c2215e7e3167a1d',
            'src/application/trade_sequence/trade_sequence.c': '33f57b98c98eba93a886a40e32c119cbdcc42999e608fa4c24c2a9ed7f1b4d55',
            'src/battle/link_battle_screen.c': '797b2d236a8330669ab133aeb37241a1bcfb77f545b4d4ab3a406bc53ff92380',
            'src/frontier/battle_factory_app.c': '3a16e215503fc61b4982cd70a92d99f019d391033b46716ddcec38e714a5db41',
            'src/global_terminal/global_terminal_connect.c': '25deff79766365385e68ed92e35fdedd33e6835827992ca28a955d69a3b4664c',
            'src/gts/gts.c': '6ceacc7c872e31da9e36087c7ced186bcee6f2f2fc04220baf46193510ef45e9',
            'src/hall_of_fame_showcase.c': '73305c0c54405d50680384a2b55070a8db89b5f262148b4e30895821d2ec6afa',
            'src/wireless_trade_select_mon.c': '9f5704e5ced31463e7dbd6deaf526c0809029145d83df8366c543c3775019013',
        }
        for relative, digest in expected.items():
            with self.subTest(source=relative):
                original = (GAME / relative).read_text()
                result = native.adapt(relative, original, GAME)
                self.assertEqual(hashlib.sha256(result.encode()).hexdigest(), digest)
                with self.assertRaises(ValueError):
                    native.adapt(relative, original + '\n// source drift\n', GAME)

    def test_summary_portrait_finishes_each_geometry_frame(self):
        relative = 'src/pokemon_summary_scene.c'
        adapted = native.adapt(relative, (GAME / relative).read_text(), GAME)
        draw = adapted.split('void PokemonSummary_DrawPokepic(', 1)[1].split('\n}', 1)[0]
        code = r'''
#include <assert.h>
typedef struct { void *pokepicManager; } PokemonSummary;
enum { GX_SORTMODE_MANUAL = 1, GX_BUFFERMODE_Z = 0 };
static unsigned draws, swaps;
static void NNS_G2dSetupSoftwareSpriteCamera(void) {}
static void PokepicManager_DrawAll(void *manager) { assert(manager); ++draws; }
static void G3_SwapBuffers(int sort, int depth) {
    assert(sort == 1 && depth == 0 && draws == swaps + 1); ++swaps;
}
void PokemonSummary_DrawPokepic(''' + draw + '\n}\n' + r'''
int main(void) {
    PokemonSummary summary = { &draws };
    PokemonSummary_DrawPokepic(&summary);
    PokemonSummary_DrawPokepic(&summary);
    assert(draws == 2 && swaps == 2);
}
'''
        with tempfile.TemporaryDirectory(dir=WORK) as folder:
            source, binary = Path(folder)/'summary.c', Path(folder)/'summary'
            source.write_text(code)
            subprocess.run(['clang', '-Werror', str(source), '-o', str(binary)], check=True)
            subprocess.run([str(binary)], check=True)

    def test_overlay_source_listing_matches_imported_registry(self):
        listing = subprocess.check_output([
            sys.executable, '-B', str(ROOT / 'cmake/native_sources.py'),
            '--list-overlay-sources'], text=True).strip().split(';')
        self.assertEqual(listing, list(native.OVERLAY_NATIVE_SOURCES))

    def test_browser_wait_keeps_original_login_pump_without_spending_frame_timeout(self):
        relative = 'src/comm_state.c'
        adapted = native.adapt(relative, (GAME / relative).read_text(), GAME)
        start = adapted.index('static void CommState_WifiLogin(void) {')
        end = adapted.index('    if (loginState ==', start)
        prefix = adapted[start:end]
        fixture = '''
#include <assert.h>
typedef int s32;
static struct { int timer; } work={50}, *sCommState=&work;
static int pending=1, pumps;
static int HG_LocalPlazaJoinIsPending(void) { return pending; }
static s32 WifiConnection_UpdateLogin(void) { pumps++; return 0; }
PREFIX
}
int main(void) {
 for(int i=0;i<200;i++) CommState_WifiLogin();
 assert(pumps==200 && work.timer==50);
 pending=0; CommState_WifiLogin();
 assert(pumps==201 && work.timer==49);
}
'''.replace('PREFIX', prefix)
        with fixture_workspace(WORK,self) as directory:
            source = Path(directory) / 'browser_wait.c'
            executable = Path(directory) / 'browser_wait'
            source.write_text(fixture)
            fixture_run(['cc', '-Werror', str(source), '-o', str(executable)], check=True)
            fixture_run([str(executable)], check=True)

    def test_gamespy_availability_uses_shared_socket_and_original_retry(self):
        relative = 'lib/NitroDWC/src/available_check_poll.c'
        adapted = native.adapt(relative, (GAME / relative).read_text(), GAME)
        adapted = re.sub(r'^#include[^\n]*\n', '', adapted, flags=re.M)
        fixture = '''
#include <stdint.h>
#include <assert.h>
#include <stdlib.h>
typedef uint8_t u8; typedef uint32_t u32;
SOURCE
static u32 clockMs; static int sent, closed;
int CanReceiveOnSocket(int socket) { assert(socket==65537); return 0; }
int gsSocketRecvFrom(int s,u8 *b,int n,int f,SockAddr *a,int *l) { abort(); }
int gsiAvailableCheckParseResponse(u8 *b,int n,SockAddr *a,u32 *r) { abort(); }
void gsSocketClose(int socket) { assert(socket==65537); closed++; }
u32 current_time(void) { return clockMs; }
void gsiAvailableCheckSendPacket(void) { sent++; HG_NativeAvailableCheckState.work.sendTime=clockMs; }
extern u8 aliasState[] __asm("_ov00_0221B0D0");
extern u8 aliasServer[] __asm("_ov00_0221B0D8");
extern u8 aliasIp[] __asm("_ov00_0221B0DC");
extern u8 aliasPacket[] __asm("_ov00_0221B0E0");
extern u8 aliasName[] __asm("_ov00_0221B0E5");
int main(void) {
 u8 *base=(u8*)&HG_NativeAvailableCheckState;
 assert(aliasState==base && aliasServer==base+8 && aliasIp==base+12);
 assert(aliasPacket==base+16 && aliasName==base+21);
 HG_NativeAvailableCheckState.socket=65537;
 clockMs=1999; assert(GSIAvailableCheckThink()==0 && !sent && !closed);
 clockMs=2001; assert(GSIAvailableCheckThink()==0 && sent==1 && !closed);
 clockMs=3999; assert(GSIAvailableCheckThink()==0 && sent==1 && !closed);
 clockMs=4002; assert(GSIAvailableCheckThink()==1 && sent==1 && closed==1);
}
'''.replace('SOURCE', adapted)
        with fixture_workspace(WORK,self) as directory:
            source = Path(directory) / 'availability.c'
            executable = Path(directory) / 'availability'
            source.write_text(fixture)
            for optimization in ('-O0', '-O2'):
                fixture_run(['cc', optimization, '-fno-common', '-Werror', str(source), '-o', str(executable)], check=True)
                fixture_run([str(executable)], check=True)

    def test_native_nintendo_trust_key_is_the_original_game_key(self):
        original = (GAME / 'lib/NitroDWC/asm/dwc_lib_data.s').read_text()
        values = {}
        for field in ('Modulus', 'Exponent'):
            block = original.split('gDwcCaNintendo' + field + ':\n', 1)[1].split('\n\t.balign', 1)[0]
            values[field] = bytes(int(value, 16) for value in re.findall(r'0x([0-9A-Fa-f]{2})', block))
        def der(tag, value):
            size = len(value)
            return bytes([tag]) + (bytes([size]) if size < 128 else bytes([0x81, size])) + value
        expected = der(48, der(2, b'\0' + values['Modulus']) + der(2, values['Exponent']))
        included = (ROOT / 'hardware_drivers/wireless/native_nintendo_ca.inc').read_text()
        actual = bytes(int(value, 16) for value in re.findall(r'0x([0-9a-f]{2})', included))
        self.assertEqual(actual, expected)

    def test_native_auth_fields_use_cartridge_and_firmware_identity(self):
        relative = 'lib/NitroDWC/src/auth_request.c'
        adapted = native.adapt(relative, (GAME / relative).read_text(), GAME)
        function = adapted[adapted.index('int DWCi_Auth_FormatFields(AuthFields *'):]
        function = function[:function.index('\nint DWCi_Auth_AddCommonPostFields')]
        fixture = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <assert.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
typedef unsigned long long u64;
typedef struct { int year, month, day, week; } AuthDate, RTCDate;
typedef struct { int hour, minute, second; } AuthTime, RTCTime;
typedef struct { u32 userIdLo, userIdHi, pseudoUserIdLo, pseudoUserIdHi; u16 password; } AuthWiFiInfoWords, AuthWiFiInfo;
typedef struct { char bytes[148]; } AuthFields;
typedef struct { char bytes[84]; } OSOwnerInfo;
typedef int OSIntrMode;
static unsigned char header[0x160];
#define HW_ROM_HEADER_BUF header
#define MI_CpuFill8(p,v,n) memset(p,v,n)
#define MI_CpuCopy8(p,q,n) memcpy(q,p,n)
#define OS_SNPrintf snprintf
#define OS_SPrintf sprintf
#define OS_Terminate abort
static const char *sFmt_Uint64="%llu", *sFmt_Uint="%u", *sFmt_Hex="%02x", *sFmt_HexHex="%02x%02x";
static const char *sFmt_IntIntIntIntIntInt="%02d%02d%02d%02d%02d%02d", *sFmt_IntColon0000000_Dash00="%02d:0000000-00";
static int route=1, started=1;
static int HG_NetIsStarted(void) { return started; }
static unsigned HG_NetHostAddress(void) { return route; }
static OSIntrMode OS_DisableInterrupts(void) { return 0; }
static void OS_RestoreInterrupts(OSIntrMode value) { (void)value; }
static void OS_GetMacAddress(u8 *out) { memcpy(out,"\x12\x34\x56\x78\x9a\xbc",6); }
static void OS_GetOwnerInfo(OSOwnerInfo *out) { memset(out,0,sizeof(*out)); }
static int RTC_GetDateTime(RTCDate *d, RTCTime *t) { *d=(RTCDate){26,11,20,5}; *t=(RTCTime){1,2,3}; return 0; }
static unsigned DWC_AC_GetApType(void) { return 255; }
static void DWC_AC_GetApSpotInfo(void *out) { (void)out; }
FUNCTION
int main(void) {
 AuthFields fields; AuthWiFiInfo info={1,2,0,0,42};
 memcpy(header+12,"IPKE01",6);
 assert(DWCi_Auth_FormatFields(&fields,&info)==1);
 assert(!strcmp(fields.bytes,"8589934593"));
 assert(!strcmp(fields.bytes+14,"42"));
 assert(!strcmp(fields.bytes+21,"IPKE") && !strcmp(fields.bytes+26,"01"));
 assert(!strcmp(fields.bytes+31,"123456789abc"));
 assert(!fields.bytes[65] && !fields.bytes[78]);
 info=(AuthWiFiInfo){0,0,3,1,7};
 assert(DWCi_Auth_FormatFields(&fields,&info)==1);
 assert(!strcmp(fields.bytes,"4294967299"));
 route=0; assert(DWCi_Auth_FormatFields(&fields,&info)==0);
 route=1; started=0; assert(DWCi_Auth_FormatFields(&fields,&info)==0);
}
'''.replace('FUNCTION', function)
        with fixture_workspace(WORK,self) as directory:
            source = Path(directory) / 'auth.c'
            executable = Path(directory) / 'auth'
            source.write_text(fixture)
            fixture_run(['cc', '-O2', '-Werror', str(source), '-o', str(executable)], check=True)
            fixture_run([str(executable)], check=True)

    def test_linked_auth_labels_share_the_original_states(self):
        report = json.loads((WORK / 'dwc-native/manifest.json').read_text())
        states = [region for region in report['regions']
                  if region.get('bss') in ('gDwcNetCheckState', 'gDwcAuthState')]
        self.assertEqual(len(states), 2)
        output = fixture_run(['nm', '-n', str(WORK / 'heartgold')],
                                check=True, capture_output=True, text=True).stdout
        symbols = {}
        for line in output.splitlines():
            parts = line.split()
            if len(parts) == 3 and any(parts[2].lstrip('_') in state['native_aliases'] for state in states):
                symbols[parts[2].lstrip('_')] = int(parts[0], 16)
        self.assertEqual(set(symbols), {name for state in states for name in state['native_aliases']})
        for state in states:
            owner = symbols[state['bss']]
            for name, offset in state['native_aliases'].items():
                self.assertEqual(symbols[name] - owner, offset, name)

    def test_wifi_connection_alignment_preserves_native_allocations(self):
        relative = 'src/wifi_connection.c'
        self.assertIn(relative, native.OVERLAY_NATIVE_SOURCES)
        adapted = native.adapt(relative, (GAME / relative).read_text(), GAME)
        self.assertIn('Heap_Alloc((enum HeapID)heapId, sizeof(WifiConnection) + 31);', adapted)
        expressions = re.findall(r'\(\(\(uintptr_t\).*?& ~\(uintptr_t\)31\)', adapted)
        self.assertEqual(len(expressions), 4)
        checks = '\n'.join('check((void*)' + value + ', raw);' for value in expressions)
        fixture = '''
#include <stdint.h>
#include <stdlib.h>
#include <assert.h>
static void check(void *aligned, void *raw) {
 assert(!((uintptr_t)aligned&31));
 assert((uintptr_t)aligned>UINT32_MAX);
 assert((char*)aligned>=(char*)raw && (char*)aligned<=(char*)raw+31);
}
int main(void) {
 struct { void *heapMemory, *extraHeapMemory, *recvBuffers[4]; } state, *sWifiConnection=&state;
 int aid=2;
 char *base=malloc(128); assert(base && (uintptr_t)base>UINT32_MAX);
 for (int offset=0; offset<32; offset++) {
  void *raw=base+offset;
  state.heapMemory=state.extraHeapMemory=state.recvBuffers[aid]=raw;
CHECKS
 }
 free(base);
}
'''.replace('CHECKS', checks)
        with fixture_workspace(WORK,self) as directory:
            source = Path(directory) / 'wifi.c'
            executable = Path(directory) / 'wifi'
            source.write_text(fixture)
            for optimization in ('-O0', '-O2'):
                fixture_run(['cc', optimization, '-Werror', str(source), '-o', str(executable)], check=True)
                fixture_run([str(executable)], check=True)

    def test_comm_work_alignment_preserves_native_pointer(self):
        relative = 'src/communication_core.c'
        self.assertIn(relative, native.MAIN_NATIVE_SOURCES)
        adapted = native.adapt(relative, (GAME / relative).read_text(), GAME)
        assignment = re.search(r'sCommCore.work = \(CommWork \*\).*?;', adapted)[0]
        fixture = '''
#include <stdint.h>
#include <stdlib.h>
#include <assert.h>
typedef unsigned char u8;
typedef struct { u8 bytes[0x7d0]; } CommWork;
static struct { void *allocation; CommWork *work; } sCommCore;
int main(void) {
 u8 *base=malloc(sizeof(CommWork)+64); assert(base && (uintptr_t)base>UINT32_MAX);
 for (unsigned offset=0; offset<32; offset++) {
  sCommCore.allocation=base+offset;
ASSIGNMENT
  assert((u8*)sCommCore.work>base+offset);
  assert((u8*)sCommCore.work<=base+offset+32);
  assert(!((uintptr_t)sCommCore.work&31));
  sCommCore.work->bytes[sizeof(CommWork)-1]=7;
 }
 free(base);
}
'''.replace('ASSIGNMENT', assignment)
        with fixture_workspace(WORK,self) as directory:
            source = Path(directory) / 'alignment.c'
            executable = Path(directory) / 'alignment'
            source.write_text(fixture)
            for optimization in ('-O0', '-O2'):
                fixture_run(['cc', optimization, '-Werror', str(source), '-o', str(executable)], check=True)
                fixture_run([str(executable)], check=True)

    def test_native_menu_does_not_poll_unavailable_ds_radio(self):
        for filename, name, data_type, inactive in (
            ('main_menu.c', 'MainMenu_UpdateBeaconWatch', 'MainMenuAppData', '12'),
            ('mystery_gift_app.c', 'MysteryGiftApp_UpdateBeaconWatch',
             'MysteryGiftAppData', 'MYSTERY_GIFT_BEACON_WATCH_OFF'),
        ):
            relative = 'src/application/main_menu/' + filename
            self.assertIn(relative, native.OVERLAY_NATIVE_SOURCES)
            adapted = native.adapt(relative, (GAME / relative).read_text(), GAME)
            signature = f'static void {name}({data_type} *data) {{'
            begin = adapted.index(signature) + len(signature)
            guard = adapted[begin:adapted.index('switch (data->beaconWatchState)', begin)]
            fixture = f'''
#include <assert.h>
enum {{ MYSTERY_GIFT_BEACON_WATCH_OFF = 0 }};
typedef struct {{ int beaconWatchState; }} {data_type};
static int available, polled;
static int HG_NativeWirelessCanScanDSBeacons(void) {{ return available; }}
{signature}
{guard}
polled++;
}}
int main(void) {{
 {data_type} data;
 for (int state=0; state<20; state++) {{
  data.beaconWatchState=state; {name}(&data);
  assert(data.beaconWatchState=={inactive} && polled==0);
 }}
 available=1; data.beaconWatchState=11; {name}(&data);
 assert(data.beaconWatchState==11 && polled==1);
}}
'''
            with fixture_workspace(WORK,self) as directory:
                source = Path(directory) / 'menu.c'
                executable = Path(directory) / 'menu'
                source.write_text(fixture)
                fixture_run(['cc', '-Werror', str(source), '-o', str(executable)], check=True)
                fixture_run([str(executable)], check=True)

    def test_wireless_beacon_alignment_preserves_native_pointer(self):
        relative = 'src/comm_wireless.c'
        original = (GAME / relative).read_text()
        adapted = native.adapt(relative, original, GAME)
        begin = adapted.index('        raw = work->beaconBuffer;')
        end = adapted.index('        sCommWireless.work->ggid', begin)
        expression = adapted[begin:end]
        fixture = '''
#include <stdint.h>
#include <stdlib.h>
#include <assert.h>
typedef uint8_t u8; typedef uint32_t u32;
typedef struct { u8 bytes[0x5c]; } CommBeacon;
typedef struct { void *beaconBuffer; CommBeacon *beacon; } Work;
static void align_beacon(Work *work) {
 u8 *raw; u32 remainder, adjustment;
EXPRESSION
}
int main(void) {
 u8 *allocation=malloc(0x200); assert(allocation && (uintptr_t)allocation>UINT32_MAX);
 for (unsigned offset=0; offset<32; offset++) {
  Work work={allocation+offset,0}; align_beacon(&work);
  assert((uintptr_t)work.beacon>UINT32_MAX && !((uintptr_t)work.beacon&31));
  assert((u8*)work.beacon>allocation+offset);
  assert((u8*)work.beacon<=allocation+offset+32);
  assert((u8*)work.beacon+sizeof(CommBeacon)<=allocation+offset+0x90);
  work.beacon->bytes[6]=3;
 }
 free(allocation); return 0;
}
'''.replace('EXPRESSION', expression)
        with fixture_workspace(WORK,self) as directory:
            source = Path(directory) / 'beacon.c'
            binary = Path(directory) / 'beacon'
            source.write_text(fixture)
            for opt in ('-O0', '-O2'):
                result = fixture_run(['xcrun', 'clang', opt, str(source), '-o', str(binary)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                result = fixture_run([str(binary)], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_bag_heap_reservation_tracks_native_pointer_width(self):
        relative = 'src/application/bag/bag_app.c'
        original = (GAME / relative).read_text()
        adapted = native.adapt(relative, original, GAME)
        creation = re.search(r'Heap_Create\(HEAP_ID_3, HEAP_ID_6, ([^;]+)\);', adapted)[1]
        self.assertEqual(creation, '0x42000 * (sizeof(void *) / sizeof(u32))')
        fixture = '''typedef unsigned int u32;
_Static_assert(EXPRESSION == EXPECTED, "Bag heap ABI budget");
'''.replace('EXPRESSION', creation)
        with fixture_workspace(WORK,self) as directory:
            source = Path(directory)/'budget.c'
            for target, expected in [('arm64-apple-macos', 0x84000), ('armv5te-none-eabi', 0x42000)]:
                source.write_text(fixture.replace('EXPECTED', str(expected)))
                result = fixture_run(['xcrun', 'clang', '-target', target, '-fsyntax-only', str(source)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_easy_chat_ncgr_upload_preserves_wire_bytes_and_native_pointer(self):
        image = easy_chat_resource(9)
        relative = 'src/gf_gfx_loader.c'
        adapted = native.adapt(relative, (GAME / relative).read_text(), GAME)
        function = re.search(r'static u32 GfGfxLoader_LoadImageMappingInternal\([^;{]+\) \{.*?\n\}', adapted, re.S)[0]
        self.assertEqual(adapted.count('GfGfxLoader_LoadImageMappingInternal(data, dataSize,'), 2)
        harness = r'''
#include <nitro/types.h>
#include <nitro/gx.h>
#include <nitro/fx.h>
#include <nnsys/g2d_internal.h>
#include <assert.h>
#include <stdlib.h>
#include <stdio.h>
#include "resource_decode.h"
static unsigned char original[65536], vram[2][0x3340+16];
static size_t length;
static void *owner;
static unsigned uploads, frees;
static void release_image(void *p) {
    assert(p==owner && !memcmp(p,original,length));
    ++frees; free(p); owner=NULL;
}
#define Heap_Free release_image
static void upload(const NNSG2dCharacterData *view,u32 base,NNS_G2D_VRAM_TYPE type,NNSG2dImageProxy *proxy) {
    HG_NCGR_View wire; assert(hg_ncgr_decode(owner,length,&wire));
    assert((uintptr_t)owner>UINT32_MAX && (uintptr_t)view->pRawData>UINT32_MAX);
    assert((uintptr_t)view<(uintptr_t)owner || (uintptr_t)view>=(uintptr_t)owner+length);
    assert(view->pRawData==wire.pixels && view->szByte<=wire.size);
    assert(view->H==wire.height && view->W==wire.width && view->pixelFmt==wire.pixel_format);
    assert(view->mapingType==wire.mapping && view->characterFmt==wire.character_format);
    assert(base==0 && type>=1 && type<=2);
    memcpy(vram[type-1],view->pRawData,view->szByte); ++uploads;
}
void NNS_G2dLoadImage1DMapping(const NNSG2dCharacterData *v,u32 b,NNS_G2D_VRAM_TYPE t,NNSG2dImageProxy *p) { upload(v,b,t,p); }
void NNS_G2dLoadImage2DMapping(const NNSG2dCharacterData *v,u32 b,NNS_G2D_VRAM_TYPE t,NNSG2dImageProxy *p) { upload(v,b,t,p); }
FUNCTION
static void *copy_image(void) {
    owner=malloc(length); assert(owner); memcpy(owner,original,length); return owner;
}
int main(int argc,char **argv) {
    FILE *f=fopen(argv[1],"rb"); assert(f); length=fread(original,1,sizeof original,f); fclose(f);
    HG_NCGR_View wire; assert(hg_ncgr_decode(original,length,&wire) && wire.size==0x3340);
    memset(vram,0xa5,sizeof vram);
    for(int screen=1;screen<=2;++screen) {
        NNSG2dImageProxy proxy={0};
        assert(GfGfxLoader_LoadImageMappingInternal(copy_image(),length,0,0,screen,0,&proxy)==0x3340);
        assert(!memcmp(vram[screen-1],wire.pixels,wire.size));
        for(unsigned i=0;i<16;++i) assert(vram[screen-1][wire.size+i]==0xa5);
    }
    assert(GfGfxLoader_LoadImageMappingInternal(copy_image(),length,1,32,1,0,NULL)==32);
    assert(uploads==3 && frees==3);
    assert(!GfGfxLoader_LoadImageMappingInternal(copy_image(),length,0,0x3341,1,0,NULL));
    assert(!GfGfxLoader_LoadImageMappingInternal(copy_image(),length-1,0,0,1,0,NULL));
    assert(!GfGfxLoader_LoadImageMappingInternal(copy_image(),length,2,0,1,0,NULL));
    assert(!GfGfxLoader_LoadImageMappingInternal(NULL,0,0,0,1,0,NULL));
    memset(original+44,0xff,4);
    assert(!GfGfxLoader_LoadImageMappingInternal(copy_image(),length,0,0,1,0,NULL));
    assert(uploads==3 && frees==7 && !owner);
}
'''.replace('FUNCTION', function)
        with fixture_workspace(WORK,self) as directory:
            work = Path(directory)
            (work/'image.ncgr').write_bytes(image)
            (work/'probe.c').write_text(harness)
            result = fixture_run(['xcrun', 'clang', '-DSDK_PORT', '-DSDK_64BIT', '-DSDK_BUILD_MACOS',
                '-DSDK_VERSION_MAJOR=4', '-DSDK_AARCH64',
                '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                '-I'+str(ROOT/'hardware_drivers/g2d'), '-I'+str(ROOT/'upstream/libntr/include'),
                '-I'+str(WORK/'include'),
                '-idirafter'+str(GAME/'lib/include'), str(work/'probe.c'), '-o', str(work/'probe')],
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            fixture_run([str(work/'probe'), str(work/'image.ncgr')], check=True, capture_output=True)

    def test_easy_chat_palette_and_retained_animation_ownership(self):
        relative = 'src/gf_gfx_loader.c'
        adapted = native.adapt(relative, (GAME / relative).read_text(), GAME)
        palette = re.search(r'static void GfGfxLoader_PartiallyLoadPaletteInternal\([^;{]+\) \{.*?\n\}', adapted, re.S)[0]
        animation = re.search(r'static void \*GfGfxLoader_GetAnimBankInternal\([^;{]+\) \{.*?\n\}', adapted, re.S)[0]
        self.assertEqual(adapted.count('GfGfxLoader_PartiallyLoadPaletteInternal(data, dataSize,'), 2)
        self.assertEqual(adapted.count('GfGfxLoader_GetAnimBankInternal(data, dataSize,'), 2)
        harness = r'''
#include <nitro/types.h>
#include <nitro/gx.h>
#include <nitro/fx.h>
#include <nnsys/g2d_internal.h>
#include <assert.h>
#include <stdlib.h>
#include <stdio.h>
#include "resource_decode.h"
#include "nanr_decode.h"
enum HeapID { TEST_HEAP };
static unsigned char original[65536];
static size_t length;
static void *raw;
static unsigned live, uploads;
static void *allocate(enum HeapID heap,u32 bytes) { assert(heap==TEST_HEAP); void *p=malloc(bytes); assert(p); ++live; return p; }
static void release(void *p) {
    assert(p && live);
    if(p==raw) { assert(!memcmp(raw,original,length)); raw=NULL; }
    --live; free(p);
}
#define Heap_Alloc allocate
#define Heap_Free release
void NNS_G2dLoadPalette(const NNSG2dPaletteData *p,u32 b,NNS_G2D_VRAM_TYPE t,NNSG2dImagePaletteProxy *v) { abort(); }
void NNS_G2dLoadPaletteEx(const NNSG2dPaletteData *p,const NNSG2dPaletteCompressInfo *c,u32 b,NNS_G2D_VRAM_TYPE t,NNSG2dImagePaletteProxy *v) {
    HG_NCLR_View wire; assert(hg_nclr_decode(raw,length,&wire));
    size_t size; const unsigned char *cmp=hg_g2d_block(raw,length,"RLCN","PMCP",&size);
    assert(cmp && c->numPalette==hg_nclr_u16(cmp));
    assert(c->pPlttIdxTbl==cmp+hg_nclr_u32(cmp+4));
    assert((uintptr_t)c->pPlttIdxTbl>UINT32_MAX && (uintptr_t)p->pRawData>UINT32_MAX);
    assert(p->pRawData==wire.colors && p->szByte==wire.size && p->fmt==wire.format);
    assert(t==1 || t==2); assert(!b); ++uploads;
}
PALETTE
ANIMATION
static void load(const char *path) { FILE *f=fopen(path,"rb"); assert(f); length=fread(original,1,sizeof original,f); fclose(f); }
static void *copy(void) { raw=allocate(TEST_HEAP,length); memcpy(raw,original,length); return raw; }
int main(int argc,char **argv) {
    load(argv[1]);
    for(int screen=1;screen<=2;++screen) {
        GfGfxLoader_PartiallyLoadPaletteInternal(copy(),length,screen,0,NULL);
        assert(!live && !raw);
    }
    assert(uploads==2);
    size_t size; const u8 *cmp=hg_g2d_block(original,length,"RLCN","PMCP",&size); assert(cmp);
    memset((void *)(cmp+4),0xff,4);
    GfGfxLoader_PartiallyLoadPaletteInternal(copy(),length,1,0,NULL);
    assert(uploads==2 && !live);
    load(argv[2]);
    for(unsigned repeat=0;repeat<100;++repeat) {
        NNSG2dAnimBankData *bank=NULL;
        void *owner=GfGfxLoader_GetAnimBankInternal(copy(),length,TEST_HEAP,&bank);
        assert(owner && bank && live==1 && !raw && (uintptr_t)bank>UINT32_MAX);
        assert(!memcmp(owner,original,length));
        assert((uintptr_t)bank>=(uintptr_t)owner+length);
        assert(bank->numSequences==28 && bank->numTotalFrames==51);
        for(unsigned i=0;i<bank->numSequences;++i) {
            const NNSG2dAnimSequenceData *s=bank->pSequenceArrayHead+i;
            assert(s->pAnmFrameArray>=bank->pFrameArrayHead);
            assert(s->pAnmFrameArray+s->numFrames<=bank->pFrameArrayHead+bank->numTotalFrames);
            for(unsigned j=0;j<s->numFrames;++j) {
                uintptr_t p=(uintptr_t)s->pAnmFrameArray[j].pContent;
                assert(p>=(uintptr_t)owner && p<(uintptr_t)owner+length);
            }
        }
        release(owner); assert(!live);
    }
    NNSG2dAnimBankData *bank=(void *)1;
    assert(!GfGfxLoader_GetAnimBankInternal(copy(),length-1,TEST_HEAP,&bank) && !bank && !live);
}
'''.replace('PALETTE', palette).replace('ANIMATION', animation)
        with fixture_workspace(WORK,self) as directory:
            work = Path(directory)
            for member in (8, 10): (work/f'{member}.bin').write_bytes(easy_chat_resource(member))
            (work/'probe.c').write_text(harness)
            result = fixture_run(['xcrun', 'clang', '-DSDK_PORT', '-DSDK_64BIT', '-DSDK_BUILD_MACOS',
                '-DSDK_VERSION_MAJOR=4', '-DSDK_AARCH64', '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                '-I'+str(ROOT/'hardware_drivers/g2d'), '-I'+str(ROOT/'upstream/libntr/include'),
                '-I'+str(WORK/'include'), '-idirafter'+str(GAME/'lib/include'),
                str(work/'probe.c'), str(ROOT/'hardware_drivers/g2d/nanr_decode.c'), '-o', str(work/'probe')],
                capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            fixture_run([str(work/'probe'), str(work/'10.bin'), str(work/'8.bin')], check=True, capture_output=True)

    def test_soundplate_volume_restore_stays_in_decibel_table(self):
        relative = 'lib/NitroSystem/src/snd_player.c'
        adapted = native.adapt(relative, (GAME / relative).read_text(), GAME)
        move = native.span(adapted, 'void NNS_SndPlayerMoveVolume(',
                           '\n#pragma force_active off').removesuffix('\n#pragma force_active off')
        header = (GAME / 'lib/include/nnsys/snd_internal.h').read_text()
        fader_type = native.span(header, 'typedef struct SndFader {', '} SndFader;')
        fader = (GAME / 'lib/NitroSystem/src/snd_fader.c').read_text()
        fader = re.sub(r'^#include[^\n]*\n', '', fader, flags=re.M)
        fixture = '''#include <assert.h>
#include <limits.h>
#include <stddef.h>
typedef int s32; typedef int BOOL;
FADER_TYPE
typedef struct { SndFader fader; int status; } NNSSndSeqPlayer;
typedef struct { NNSSndSeqPlayer *player; } NNSSndHandle;
#define SND_HANDLE_PLAYER(handle) ((handle)->player)
#define SND_SEQ_PLAYER_STATUS_FADEOUT 2
s32 NNSi_SndFaderGet(SndFader *fader);
FADER
MOVE
int main(void) {
    NNSSndSeqPlayer player={0}; NNSSndHandle handle={&player};
    // Field soundplates use 128 to restore full BGM after water ambience.
    // Every intermediate and final value must index the 128-entry table.
    int targets[]={128, INT_MAX, 0, -1, INT_MIN, 127, 64, 128};
    for(unsigned i=0;i<sizeof(targets)/sizeof(*targets);++i) {
        int expected=targets[i]<0?0:(targets[i]>127?127:targets[i]);
        NNS_SndPlayerMoveVolume(&handle,targets[i],15);
        for(int frame=0;frame<=15;++frame) {
            int volume=NNSi_SndFaderGet(&player.fader)>>8;
            assert(volume>=0 && volume<128);
            NNSi_SndFaderUpdate(&player.fader);
        }
        assert(NNSi_SndFaderGet(&player.fader)==expected*256);
    }
    // Instant fades, detached handles, and a pending stop retain their behavior.
    NNS_SndPlayerMoveVolume(&handle,128,0);
    assert(NNSi_SndFaderGet(&player.fader)==127*256);
    player.status=SND_SEQ_PLAYER_STATUS_FADEOUT;
    NNS_SndPlayerMoveVolume(&handle,0,0);
    assert(NNSi_SndFaderGet(&player.fader)==127*256);
    handle.player=0; NNS_SndPlayerMoveVolume(&handle,128,15);
}
'''.replace('FADER_TYPE', fader_type).replace('FADER', fader).replace('MOVE', move)
        with fixture_workspace(WORK,self) as directory:
            source, exe = Path(directory)/'sound_fade.c', Path(directory)/'sound_fade'
            source.write_text(fixture)
            result = fixture_run(['xcrun', 'clang', '-std=c11', '-Wall', '-Werror',
                                     '-fsanitize=address,undefined', str(source), '-o', str(exe)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            fixture_run([str(exe)], check=True, capture_output=True)

    def test_sound_attribute_slots_own_native_handles(self):
        relative = 'src/sound.c'
        original = (GAME / relative).read_text()
        adapted = native.adapt(relative, original, GAME)
        self.assertIn(relative, native.MAIN_NATIVE_SOURCES)
        record = re.search(r'struct SND_WORK \{.*?\n\};', adapted, re.S)[0]
        getter = native.span(adapted, 'void *GF_SdatGetAttrPtr(u32 attr) {',
                             '\nint GF_Snd_SaveState').removesuffix('\nint GF_Snd_SaveState')
        fixture = '''#include <stdint.h>
#include <stddef.h>
#include <assert.h>
typedef uint8_t u8; typedef uint16_t u16; typedef uint32_t u32;
typedef struct { int unused; } NNSSndArc, NNSSndHandle, SOUND_CHATOT, SysTask;
typedef void *NNSSndHeapHandle;
typedef void *NNSSndWaveOutHandle;
#define SND_HEAP_SIZE 0xBEAE0
#define SND_HANDLE_MAX 9
#define FALSE 0
#define GF_ASSERT(x) assert(x)
typedef struct SND_WORK SND_WORK;
RECORD
static SND_WORK data;
static SND_WORK *GetSoundDataPointer(void) { return &data; }
GETTER
int main(void) {
    SOUND_CHATOT chatot;
    SysTask task;
    assert((uintptr_t)&task > UINT32_MAX);
    data.myChatot=&chatot;
    SysTask **slot=GF_SdatGetAttrPtr(35);
    assert(sizeof(data.cryStopTask)==sizeof(*slot));
    assert((uintptr_t)slot % _Alignof(SysTask *)==0);
    assert(*slot==NULL);
    *slot=&task; assert(data.cryStopTask==&task); assert(data.myChatot==&chatot);
    *slot=NULL; assert(data.myChatot==&chatot);
    data.queuedBankInfo=0xabc;
    NNSSndWaveOutHandle *first=GF_SdatGetAttrPtr(0), *second=GF_SdatGetAttrPtr(1);
    assert(sizeof(data.waveOut14Handle)==sizeof(*first));
    assert(sizeof(data.waveOut15Handle)==sizeof(*second));
    *first=&task; *second=&chatot;
    assert(data.waveOut14Handle==&task && data.waveOut15Handle==&chatot);
    assert(data.queuedBankInfo==0xabc);
}
'''.replace('RECORD', record).replace('GETTER', getter)
        with fixture_workspace(WORK,self) as directory:
            source, exe = Path(directory)/'sound.c', Path(directory)/'sound'
            source.write_text(fixture)
            result = fixture_run(['xcrun', 'clang', '-std=c11', '-Wall', '-Werror',
                                     str(source), '-o', str(exe)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            fixture_run([str(exe)], check=True, capture_output=True)

    def test_battle_owned_tasks_survive_native_teardown(self):
        header = native.adapt('include/battle/battle.h',
                              (GAME / 'include/battle/battle.h').read_text(), GAME)
        adapted = native.adapt('src/battle/battle_main.c',
                              (GAME / 'src/battle/battle_main.c').read_text(), GAME)
        names = ('drawGraphicsTask', 'criticalHpMusicTask', 'scrollBgTask')
        fields = '\n'.join(re.search(r'    SysTask \*' + name + ';', header)[0] for name in names)
        assignments = '\n'.join(re.search(r'    battleSystem->' + name + r' = [^;]+;', adapted)[0] for name in names)
        self.assertNotIn('(u32)', assignments)
        cleanup = '\n'.join(re.search(r'    SysTask_Destroy\([^;]*battleSystem->' + name + r'\);', adapted)[0] for name in names[:2])
        fixture = '''#include <stdint.h>
#include <assert.h>
typedef struct { int id; } SysTask;
typedef struct { FIELDS } BattleSystem;
#define Task_DrawBattleGraphics 0
#define Task_UpdateCriticalHpMusic 0
#define VBlankTask_ScrollBattleBackground 0
static SysTask tasks[3]; static unsigned destroyed;
static SysTask *SysTask_CreateOnMainQueue(int cb, BattleSystem *data, int priority) { (void)cb; (void)data; return &tasks[priority==60000 ? 0 : 1]; }
static SysTask *SysTask_CreateOnVBlankQueue(int cb, BattleSystem *data, int priority) { (void)cb; (void)data; (void)priority; return &tasks[2]; }
static void SysTask_Destroy(SysTask *p) { assert(p==&tasks[destroyed++]); }
int main(void) { BattleSystem system={0}, *battleSystem=&system;
    assert((uintptr_t)tasks>UINT32_MAX);
ASSIGNMENTS
    assert(system.scrollBgTask==&tasks[2]);
CLEANUP
    assert(destroyed==2);
}
'''.replace('FIELDS', fields).replace('ASSIGNMENTS', assignments).replace('CLEANUP', cleanup)
        with fixture_workspace(WORK,self) as directory:
            source, exe = Path(directory)/'tasks.c', Path(directory)/'tasks'
            source.write_text(fixture)
            result = fixture_run(['xcrun', 'clang', '-std=c11', '-Wall', '-Werror',
                                     str(source), '-o', str(exe)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            fixture_run([str(exe)], check=True, capture_output=True)

    def test_font_oam_sprite_array_preserves_adjacent_heap_header(self):
        relative = 'src/font_sprite.c'
        original = (GAME / relative).read_text()
        adapted = native.adapt(relative, original, GAME)
        self.assertIn(relative, native.MAIN_NATIVE_SOURCES)
        self.assertNotIn('12 * count', adapted)
        record = re.search(r'struct FontOAMSprite \{.*?\n\};', adapted, re.S)[0]
        writer = native.span(adapted, 'static void TextOBJ_CreateSprites(const TextOBJTemplate *template, FontOAMCell *list, FontSpriteData *sprites, TextOBJ *object) {',
                             '\nstatic void TextOBJ_DeleteSprites').removesuffix('\nstatic void TextOBJ_DeleteSprites')
        allocation = re.search(r'object->sprites = Heap_Alloc\(template->heapID, [^;]+;', adapted)[0]
        old_allocation = re.search(r'object->sprites = Heap_Alloc\(template->heapID, [^;]+;', original)[0]
        fixture = '''#include <stdint.h>
#include <assert.h>
#include <string.h>
typedef struct { int unused; } Sprite;
typedef struct { int heapID; } TextOBJTemplate;
typedef struct FontOAMCell { int x,y,index; struct FontOAMCell *prev,*next; } FontOAMCell;
typedef struct { int unused; } FontSpriteData;
typedef struct FontOAMSprite FontOAMSprite;
RECORD
typedef struct { FontOAMSprite *sprites; } TextOBJ;
#define GF_ASSERT(x) assert(x)
static _Alignas(8) unsigned char arena[1024];
static unsigned extent;
static void *Heap_Alloc(int heap, unsigned size) { (void)heap; extent=size; memset(arena,0xa5,sizeof arena); return arena; }
static Sprite sprite;
static Sprite *FontOAM_CreateCellSprite(const TextOBJTemplate *t, FontOAMCell *n, FontSpriteData *s) { (void)t; (void)n; (void)s; return &sprite; }
WRITER
int main(void) {
    TextOBJ obj, *object=&obj; TextOBJTemplate tmpl={5}, *template=&tmpl;
    FontOAMCell list={0}, nodes[2]={{0}}; FontSpriteData proxies[2];
    int count=2;
    list.prev=&nodes[0]; nodes[0].prev=&nodes[1]; nodes[1].prev=&list; nodes[1].x=4;
    OLD_ALLOCATION
    assert(extent==24 && sizeof(FontOAMSprite)==16);
    TextOBJ_CreateSprites(template,&list,proxies,object);
    unsigned damaged; memcpy(&damaged,arena+extent,4); assert(damaged==32);
    ALLOCATION
    assert(extent==sizeof(FontOAMSprite)*count);
    TextOBJ_CreateSprites(template,&list,proxies,object);
    assert(object->sprites[1].x==32 && object->sprites[1].sprite==&sprite);
    for (unsigned i=extent;i<sizeof arena;i++) assert(arena[i]==0xa5);
}
'''.replace('RECORD', record).replace('WRITER', writer).replace('OLD_ALLOCATION', old_allocation).replace('ALLOCATION', allocation)
        with fixture_workspace(WORK,self) as directory:
            source, exe = Path(directory)/'font.c', Path(directory)/'font'
            source.write_text(fixture)
            result = fixture_run(['xcrun', 'clang', '-std=c11', '-Wall', '-Werror',
                                     str(source), '-o', str(exe)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            fixture_run([str(exe)], check=True, capture_output=True)

    def test_battle_bag_page_number_window_keeps_pointer_width(self):
        relative = 'src/battle/battle_bag_menu.c'
        original = (GAME / relative).read_text()
        adapted = native.adapt(relative, original, GAME)
        self.assertIn(relative, native.OVERLAY_NATIVE_SOURCES)
        self.assertNotIn('(u32)(windows)', adapted)
        macro = re.search(r'^#define PAGE_NUMBER_WINDOW.*$', adapted, re.M)[0]
        fixture = '''#include <stdint.h>
#include <assert.h>
typedef struct { void *bg; unsigned char fields[8]; void *pixels; } Window;
MACRO
int main(void) {
    Window windows[26]={0};
    assert((uintptr_t)windows > UINT32_MAX);
    assert(PAGE_NUMBER_WINDOW(windows) == &windows[25]);
    PAGE_NUMBER_WINDOW(windows)->pixels = windows;
    assert(windows[25].pixels == windows);
}
'''.replace('MACRO', macro)
        with fixture_workspace(WORK,self) as directory:
            source, exe = Path(directory)/'bag.c', Path(directory)/'bag'
            source.write_text(fixture)
            result = fixture_run(['xcrun', 'clang', '-std=c11', '-Wall', '-Werror',
                                     str(source), '-o', str(exe)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            fixture_run([str(exe)], check=True, capture_output=True)

    def test_battle_input_callbacks_keep_native_function_pointers(self):
        relative = 'src/battle/battle_controller_opponent.c'
        original = (GAME / relative).read_text()
        adapted = native.adapt(relative, original, GAME)
        self.assertIn(relative, native.OVERLAY_NATIVE_SOURCES)
        self.assertNotRegex(adapted, r'inputTasks\[\d\] = \(u32\)')
        header = native.adapt('include/battle/battle.h',
                              (GAME / 'include/battle/battle.h').read_text(), GAME)
        field = re.search(r'    SysTaskFunc inputTasks\[6\];', header)[0]
        for relative in native.BATTLE_CALLBACK_HEADERS[1:]:
            result = native.adapt(relative, (GAME / relative).read_text(), GAME)
            self.assertIn('#include <battle/battle.h>', result)
            self.assertNotIn('#include "battle.h"', result)
        macros = adapted[adapted.index('#define SET_INPUT_TASKS('):
                         adapted.index('\nvoid OpponentData_SetInputTasks(')]
        groups = re.findall(r'#define (SET_\w+_INPUT_TASKS)\(opponentData\)\s+SET_INPUT_TASKS\(opponentData, ([^)]+)\)', macros)
        self.assertEqual(len(groups), 4)
        fixture = '''#include <stdint.h>
#include <assert.h>
typedef void (*SysTaskFunc)(void *, void *);
typedef struct { FIELD unsigned marker; } OpponentData;
static unsigned seen;
'''.replace('FIELD', field)
        for _, names in groups:
            for index, name in enumerate(names.split(', ')):
                fixture += f'static void {name}(void *task, void *data) {{ assert(task == data); seen={index + 1}; }}\n'
        fixture += macros + '\nint main(void) { OpponentData data={0}; data.marker=0xabc;\n'
        fixture += '_Static_assert(sizeof(data.inputTasks[0]) == sizeof(SysTaskFunc), "callback width");\n'
        for group, names in groups:
            fixture += f'{group}(&data);\n'
            for index, name in enumerate(names.split(', ')):
                fixture += f'assert((uintptr_t){name} > UINT32_MAX); assert(data.inputTasks[{index}] == {name});\n'
                fixture += f'data.inputTasks[{index}](&data, &data); assert(seen == {index + 1});\n'
        fixture += 'assert(data.marker == 0xabc); }\n'
        with fixture_workspace(WORK,self) as directory:
            source, exe = Path(directory)/'callbacks.c', Path(directory)/'callbacks'
            source.write_text(fixture)
            result = fixture_run(['xcrun', 'clang', '-std=c11', '-Wall', '-Werror',
                                     str(source), '-o', str(exe)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            fixture_run([str(exe)], check=True, capture_output=True)

    def test_battle_hp_bar_vram_pointer_width(self):
        relative = 'src/battle/battle_hp_bar.c'
        self.assertIn(relative, native.OVERLAY_NATIVE_SOURCES)
        original = (GAME / relative).read_text()
        adapted = native.adapt(relative, original, GAME)
        expected = '#include <stdint.h>\n' + original
        for name, count in [('vramAddr', 27), ('vramBaseAddr', 6)]:
            self.assertEqual(original.count('(u32)' + name), count)
            expected = expected.replace('(u32)' + name, '(uintptr_t)' + name)
        self.assertEqual(adapted, expected)
        self.assertNotRegex(adapted, r'\(\s*u32\s*\)\s*vram(?:Base)?Addr\b')
        # The adaptation must not apply to another source with identical text.
        with self.assertRaisesRegex(ValueError, 'No native adaptation is registered'):
            native.adapt('src/unrelated.c', original, GAME)
        self.assertEqual((GAME / relative).read_text(), original)

        # Execute every adapted VRAM address expression. Replace only external
        # region-table and image-proxy inputs with controlled byte offsets.
        expressions = re.findall(r'\(void \*\)\((\(uintptr_t\)vram(?:Base)?Addr[^;\n]*?baseAddrOfVram\[NNS_G2D_VRAM_TYPE_2DMAIN\])\)', adapted)
        self.assertEqual(len(expressions), 33)
        fixture = '#include <stdint.h>\n#include <assert.h>\nint main(void) {\n'
        fixture += 'void *vramAddr, *vramBaseAddr; uintptr_t base;\n'
        fixture += 'unsigned offset=0x20, imageOffset=0x1800, i=6, sizeTop=5;\n'
        for base in ('0x1011cc600ULL', '0x011cc600ULL'):
            fixture += f'base={base}; vramAddr=vramBaseAddr=(void *)base;\n'
            for expression in expressions:
                expression = re.sub(r'\b\w+(?:\[[^\]]+\])+\.offset', 'offset', expression)
                expression = expression.replace(
                    'imgProxy->vramLocation.baseAddrOfVram[NNS_G2D_VRAM_TYPE_2DMAIN]', 'imageOffset')
                delta = re.sub(r'\(uintptr_t\)vram(?:Base)?Addr', '0', expression)
                fixture += f'assert(({expression}) == base + ({delta}));\n'
        # Exact LLDB reproducer: 0x011cde20 must retain the upper 32 bits.
        fixture += 'assert((uintptr_t)(void *)0x1011cc600ULL + 0x1820 == 0x1011cde20ULL);\n}\n'
        with fixture_workspace(WORK,self) as directory:
            source, exe = Path(directory)/'hp_bar.c', Path(directory)/'hp_bar'
            source.write_text(fixture)
            result = fixture_run(['xcrun', 'clang', '-std=c11', '-Wall', '-Werror',
                                     str(source), '-o', str(exe)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            fixture_run([str(exe)], check=True, capture_output=True)

    def test_mailbox_icon_resources_match_archive_types(self):
        text = native.adapt('src/application/mailbox_app_sprites.c',
            (GAME/'src/application/mailbox_app_sprites.c').read_text(), GAME)
        getters = (GAME/'src/pokemon_icon_idx.c').read_text()
        icons = GAME/'files/poketool/icongra/poke_icon'
        resources = {}
        for kind, getter in re.findall(
                r'SpriteSystem_Load(Cell|Anim)ResObjFromOpenNarc\('
                r'data->spriteSystem, data->spriteManager, data->monIconNarc, '
                r'(\w+)\(\), FALSE, 0x37F0\);', text):
            index = int(re.search(r'u32 '+getter+r'\(void\)\s*\{\s*return (\d+);', getters)[1])
            data = json.loads((icons/f'poke_icon_{index:08d}.json').read_text())
            self.assertIn('cellCount' if kind=='Cell' else 'sequenceCount', data,
                          f'{kind} loader selected member {index} with the wrong asset type')
            resources[kind] = data
        self.assertEqual(set(resources), {'Cell', 'Anim'})
        # The animations must reference cells present in the selected bank.
        for result in resources['Anim']['animationResults']:
            self.assertLess(result['index'], resources['Cell']['cellCount'])

    def test_options_teardown_releases_callback_before_resources(self):
        original = (GAME / 'src/options_app.c').read_text()
        adapted = native.adapt('src/options_app.c', original, GAME)
        function = native.span(adapted,
            'static BOOL OptionsApp_Free(OptionsApp_Data *data) {',
            '\nstatic void OptionsApp_SetupBgConfig').removesuffix(
                '\nstatic void OptionsApp_SetupBgConfig')
        # Execute both original cleanup states and deliver a simulated frame
        # between them. Resource destruction fails if its callback still owns it.
        fixture = r'''
#define CHECK(condition) do { if (!(condition)) __builtin_trap(); } while (0)
#include <stddef.h>
typedef int BOOL;
#define TRUE 1
#define FALSE 0
#define MENU_ENTRY_COUNT 2
#define GX_PLANEMASK_NONE 0
typedef struct { int numStrings; void *strings[1]; } Entry;
typedef struct { int setupAndFreeState; Entry menuEntries[2]; void *msgData; } OptionsApp_Data;
static int registered=1, released, resources;
static void Main_SetVBlankIntrCB(void *cb, void *arg) { CHECK(!cb && !arg); registered=0; }
static void release(void) { CHECK(!registered); ++resources; }
#define GF_DestroyVramTransferManager() release()
#define OptionsApp_FreeWindows(x) release()
#define String_Delete(x) release()
#define DestroyMsgData(x) release()
#define OptionsApp_FreeGraphicsDummy(x) release()
#define OptionsApp_FreeBgConfig(x) do { release(); released=1; } while(0)
#define OptionsApp_FreeSpriteRenderer(x) release()
#define HBlankInterruptDisable() ((void)0)
#define GfGfx_DisableEngineAPlanes() ((void)0)
#define GfGfx_DisableEngineBPlanes() ((void)0)
#define GX_SetVisiblePlane(x) ((void)0)
#define GXS_SetVisiblePlane(x) ((void)0)
'''
        fixture += function + r'''
int main(void) {
    OptionsApp_Data data={0}; data.menuEntries[0].numStrings=1;
    CHECK(!OptionsApp_Free(&data));
    CHECK(released && resources==7 && data.setupAndFreeState==1);
    CHECK(!registered); /* A frame here must not access released resources. */
    CHECK(OptionsApp_Free(&data) && data.setupAndFreeState==0);
    CHECK(resources==7);
}
'''
        from audit_overlays import arguments
        entries = json.loads((WORK / 'compile_commands.json').read_text())
        entry = next(e for e in entries if e['file'].endswith('/src/intro_movie.c'))
        flags = arguments(entry)
        flags.remove('-fsyntax-only')
        with fixture_workspace(WORK,self) as directory:
            source, exe = Path(directory)/'cleanup.c', Path(directory)/'cleanup'
            source.write_text(fixture)
            result = fixture_run(flags + ['-UNDEBUG', str(source), '-o', str(exe)],
                cwd=entry['directory'], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            fixture_run([str(exe)], check=True, capture_output=True)
        exit_code = native.span(adapted, 'BOOL OptionsMenu_Exit(', '\nBOOL OptionsMenu_Main(')
        self.assertIn('enum HeapID heapID = data->heapID;', exit_code)
        self.assertNotIn('Heap_Destroy(data->heapID)', exit_code)

    def test_startup_queue_alignment_is_native(self):
        original=(GAME/'src/system.c').read_text()
        adapted=native.adapt('src/system.c',original,GAME)
        calls=re.findall(r'SysTaskQueue_PlacementNew\((\d+), OS_AllocFromArenaLo\(OS_ARENA_MAIN, SysTaskQueue_GetArenaSize\(\1\), (_Alignof\(SysTaskQueue\))\)\)',adapted)
        self.assertEqual([count for count,_ in calls],['160','32','32','4'])

    def test_explicit_compiler_arithmetic_operations(self):
        for relative, (_, declaration, old, new) in native.COMPILER_OPERATIONS.items():
            original = (GAME / relative).read_text()
            adapted = semantic_adapt(relative, original)
            self.assertNotIn(declaration, adapted)
            self.assertNotIn(old, adapted)
            self.assertEqual(adapted.count(new), 1)
            # The only additional edit in disc catch is its existing qsort declaration.
            expected = original.replace(declaration, "").replace(old, new)
            if relative in native.QSORT_DECLARATIONS:
                expected = expected.replace(native.QSORT_DECLARATIONS[relative], "#include <nitro/math/qsort.h>")
            self.assertEqual(adapted, expected)
            with self.assertRaisesRegex(ValueError, 'Native adaptation source drift'):
                native.adapt(relative, original + "\n", GAME)

    def test_eight_case_adaptations(self):
        relative = 'src/application/pokedex/pokedex_main_seq.c'
        original = (GAME / relative).read_text()
        old = '\nPokedexApp_MainSeq_62(PokedexAppData *pokedexApp) {'
        self.assertEqual(semantic_adapt(relative, original), original.replace(old, '\nstatic int PokedexApp_MainSeq_62(PokedexAppData *pokedexApp) {'))
        for changed in (original.replace(old, old.replace('PokedexAppData', 'void')),
                        original.replace('static int PokedexApp_MainSeq_62(', 'static void PokedexApp_MainSeq_62('),
                        original.replace('[POKEDEXAPP_MAINSEQ_62] = PokedexApp_MainSeq_62,', '/* drift */')):
            with self.assertRaises(ValueError):
                native.adapt(relative, changed, GAME)
        relative = 'src/field/weather_manager.c'
        original = (GAME / relative).read_text()
        expected = original
        for table in ('sSnowFallSpeeds', 'sSnowSlowdownIntervals'):
            expected = expected.replace('static const ' + table + '[]', 'static const int ' + table + '[]')
        expected = expected.replace('int table0[4];', 'const int *table0;').replace('int table1[4];', 'const int *table1;')
        expected = expected.replace(
            'files.paletteFile = NARC_AllocAndReadWholeMember(weatherSystem->narc, weatherSystem->bgGfx[bgGfxId].paletteId, HEAP_ID_FIELD1);\n        NNS_G2dGetUnpackedPaletteData(files.paletteFile, &files.paletteData);',
            'files.paletteFile = GfGfxLoader_GetPlttDataFromOpenNarc(weatherSystem->narc, weatherSystem->bgGfx[bgGfxId].paletteId, &files.paletteData, HEAP_ID_FIELD1);')
        expected = expected.replace(
            'files.charFile = NARC_AllocAndReadWholeMember(weatherSystem->narc, weatherSystem->bgGfx[bgGfxId].charId, HEAP_ID_FIELD1);\n        NNS_G2dGetUnpackedCharacterData(files.charFile, &files.charData);',
            'files.charFile = GfGfxLoader_GetCharDataFromOpenNarc(weatherSystem->narc, weatherSystem->bgGfx[bgGfxId].charId, FALSE, &files.charData, HEAP_ID_FIELD1);')
        self.assertEqual(semantic_adapt(relative, original), expected)
        for fragment in ('2, 2, 2, 2', '16, 32, 16, 10', 'int table0[4]', 'table1[index]', 'table0[index]'):
            with self.assertRaises(ValueError):
                native.adapt(relative, original.replace(fragment, fragment + ' /* drift */'), GAME)
        for relative, callback in native.SINIT_CALLBACKS.items():
            original = (GAME / relative).read_text()
            before = ('#pragma define_section SINIT ".sinit" abs32 RWX\n#pragma section SINIT begin\n'
                      'SDK_FORCE_EXPORT static void (*NitroStaticInit_[])(void) = { ' + callback + ' };\n#pragma section SINIT end')
            after = ('SDK_FORCE_EXPORT static void (*NitroStaticInit_[])(void) '
                     '__attribute__((section("__DATA,__ntr_sinit"))) = { ' + callback + ' };')
            result = semantic_adapt(relative, original)
            self.assertNotIn(before, result)
            self.assertEqual(result.count(after), 1)
            for changed in (original.replace('{ ' + callback + ' };', '{ OtherCallback };'),
                            original.replace('".sinit"', '".changed"'), original + '\n' + before):
                with self.assertRaises(ValueError):
                    native.adapt(relative, changed, GAME)

    def test_sdk_force_export_native_retention(self):
        code = ('#include <nitro/types.h>\n'
                'volatile int observed;\n'
                'static void callback(void) { ++observed; }\n'
                'SDK_FORCE_EXPORT static void (*NitroStaticInit_[])(void) '
                '__attribute__((section("__DATA,__ntr_sinit"))) = { callback };\n')
        with fixture_workspace(WORK,self) as directory:
            obj = Path(directory) / 'sinit.o'
            fixture_run(['clang', '-x', 'c', '-O2', '-DSDK_PORT', '-DSDK_AARCH64', '-DSDK_64BIT',
                '-DSDK_CW_FORCE_EXPORT_SUPPORT', '-I' + str(ROOT / 'upstream/libntr/include'),
                '-c', '-', '-o', str(obj)], input=code, text=True, capture_output=True, check=True)
            symbols = fixture_run(['nm', '-m', str(obj)], text=True, capture_output=True, check=True).stdout
            line = next(line for line in symbols.splitlines() if line.endswith('_NitroStaticInit_'))
            self.assertIn('__ntr_sinit', line)
            self.assertIn('no dead strip', line)
            self.assertIn('_callback', symbols)

    def test_original_alignment_contract(self):
        code = ('#include <cw/function_target.h>\n'
                'ALIGN(4) static const unsigned char a[3] = {1,2,3};\n'
                'static const ALIGN(4) short b[2] = {1,2};\n'
                '_Static_assert(__alignof__(a) == 4, "file storage alignment");\n'
                '_Static_assert(__alignof__(b) == 4, "inline placement alignment");\n'
                'void f(void) { ALIGN(4) static const unsigned short c[2] = {1,2};\n'
                '_Static_assert(__alignof__(c) == 4, "block static alignment"); }\n')
        fixture_run(['clang', '-x', 'c', '-std=c11', '-I' + str(GAME / 'lib/include'), '-fsyntax-only', '-'],
                       input=code, text=True, capture_output=True, check=True)

    def test_private_function_declarations(self):
        self.assertEqual(len(native.PRIVATE_FUNCTIONS), 5)
        self.assertEqual(sum(len(entries) for _, entries in native.PRIVATE_FUNCTIONS.values()), 103)
        for relative, (header, declarations) in native.PRIVATE_FUNCTIONS.items():
            original = (GAME / relative).read_text()
            result = semantic_adapt(relative, original)
            include = '#include "' + header.removeprefix('include/') + '"'
            forwards = ['static ' + prototype for prototype, state in declarations if state == 'needed']
            expected = original.replace(include, include + '\n\n' + '\n'.join(forwards)) if forwards else original
            self.assertEqual(result, expected)  # All bodies, calls and tables unchanged.
            with self.assertRaises(ValueError):
                native.adapt(relative, original.replace(include, '/* changed include */'), GAME)
            for prototype, state in declarations:
                definition = 'static ' + prototype[:-1] + ' {'
                self.assertEqual(result.count('static ' + prototype), int(state != 'none'))
                self.assertEqual(result.count(definition), 1)
                for changed in (original.replace(definition, prototype[:-1] + ' {'),
                                original.replace(definition, definition + '\n}\n' + definition)):
                    with self.assertRaises(ValueError):
                        native.adapt(relative, changed, GAME)
                if state == 'existing':
                    with self.assertRaises(ValueError):
                        native.adapt(relative, original.replace('static ' + prototype, prototype), GAME)
                else:
                    # A new use before a formerly self-declaring definition, or
                    # an unexpected forward, must trigger a source review.
                    with self.assertRaises(ValueError):
                        native.adapt(relative, original + '\nstatic ' + prototype, GAME)
                    if state == 'none':
                        name = re.search(r'\b(\w+)\(', prototype)[1]
                        with self.assertRaises(ValueError):
                            native.adapt(relative, '// ' + name + '\n' + original, GAME)
        for header in {entry[0] for entry in native.PRIVATE_FUNCTIONS.values()}:
            original = (GAME / header).read_text()
            expected = original
            for candidate, declarations in native.PRIVATE_FUNCTIONS.values():
                if candidate != header:
                    continue
                for prototype, _ in declarations:
                    expected = native.drop(expected, prototype)
                    for changed in (original.replace(prototype, '/* changed prototype */'),
                                    original + '\n' + prototype):
                        with self.assertRaises(ValueError):
                            native.adapt(header, changed, GAME)
            self.assertEqual(semantic_adapt(header, original), expected)

    def test_three_source_interfaces(self):
        relative = 'lib/NitroDWC/src/http_engine_request.c'
        original = (GAME / relative).read_text()
        declaration = 'extern int STD_CompareNString(const char *a, const char *b, u32 n);'
        self.assertEqual(native.adapt(relative, original, GAME),
                         original.replace(declaration, '#include <nitro/std/string.h>'))
        for changed in (original.replace(declaration, '/* drift */'),
                        original.replace('sStr_returncd_4, 8)', 'sStr_returncd_4, n)'),
                        original + '\nint other(void) { return NdEngine_StrNCmp(a, b, n); }',
                        original.replace('STD_CompareNString(a, b, n)', 'STD_CompareNString(a, b, n + 1)')):
            with self.assertRaises(ValueError):
                native.adapt(relative, changed, GAME)
        relative = 'src/lobby/ppw_lobby.cpp'
        original = (GAME / relative).read_text()
        result = native.adapt(relative, original, GAME)
        self.assertIn('using ::va_list;', result)
        with self.assertRaises(ValueError):
            native.adapt(relative, original.replace('using std::va_list;', '/* drift */'), GAME)
        fixture_run(['clang++', '-x', 'c++', '-fsyntax-only', '-'],
            input='#include <stdarg.h>\nusing ::va_list;\n'
                  'void f(int n, ...) { va_list args; va_start(args, n); va_end(args); }\n',
            text=True, capture_output=True, check=True)
        relative = 'src/voice_chat.c'
        original = (GAME / relative).read_text()
        declarations = (
            'extern void MIC_StartAutoSamplingAsync(MICAutoParam *param, void (*callback)(MICResult, void *), void *arg);',
            'extern u8 *MIC_GetLastSamplingAddress(void);',
            'extern void MIC_StopAutoSampling(void);')
        expected = original
        for declaration in declarations:
            expected = native.drop(expected, declaration)
            with self.assertRaises(ValueError):
                native.adapt(relative, original.replace(declaration, '/* drift */'), GAME)
        old = '    if ((u32)(MIC_GetLastSamplingAddress() - address) < size) {'
        expected = expected.replace(old, '    u8 *lastSamplingAddress = MIC_GetLastSamplingAddress();\n'
                                        '    if ((u32)(lastSamplingAddress - address) < size) {')
        result = native.adapt(relative, original, GAME)
        self.assertIn('#include <nitro/spi/ARM9/mic.h>', result)
        self.assertIn('u8 *lastSamplingAddress = MIC_GetLastSamplingAddress();', result)
        self.assertIn('if ((u32)(lastSamplingAddress - address) < size)', result)
        self.assertIn('VoiceChat_AllocAligned(&allocation,', result)
        self.assertNotIn('(u32)*allocation', result)
        self.assertEqual(result.count('count * (8 * HG_VCT_NATIVE_SLOT_SIZE) + 32'), 2)
        with self.assertRaises(ValueError):
            native.adapt(relative, original.replace(old, '/* drift */'), GAME)

    def test_sdk_interface_declarations(self):
        for relative, declarations in native.PRINTF_DECLARATIONS.items():
            original = (GAME / relative).read_text()
            expected = native.native_libc(relative, original) if relative in native.LIBC_DECLARATIONS else original
            for declaration in declarations:
                expected = native.drop(expected, declaration)
                with self.assertRaises(ValueError):
                    native.adapt(relative, original.replace(declaration, '/* declaration changed */'), GAME)
            result = native.adapt(relative, original, GAME)
            self.assertIn('#include <nitro/os/common/printf.h>', result)
            for declaration in declarations:
                self.assertNotIn(declaration, result)
        for relative in ('lib/include/vct/vct_audio_internal.h', 'lib/include/nitro/wm/wm_internal.h'):
            original = (GAME / relative).read_text()
            declaration = 'int MATH_CountPopulation(u32 value);'
            self.assertEqual(native.adapt(relative, original, GAME), native.drop(original, declaration))
            with self.assertRaises(ValueError):
                native.adapt(relative, original.replace(declaration, '/* declaration changed */'), GAME)

    def test_iterator_layout_in_c_cpp_and_ds(self):
        relative = "lib/NitroDWC/src/tree-iterator4.h"
        original = (GAME / relative).read_text()
        adapted = native.adapt(relative, original, GAME)
        self.assertIn("#ifndef SDK_64BIT\n" + "typedef char DwcTreeIteratorSize4[sizeof(Iterator)==4?1:-1];", adapted)
        with self.assertRaisesRegex(ValueError, "Native adaptation source drift"):
            native.adapt(relative, original.replace("void *current;", "void *current; int extra;"), GAME)
        with fixture_workspace(WORK,self) as directory:
            header = Path(directory) / "iterator.h"
            header.write_text(adapted)
            for language in ("c", "c++"):
                for target in (["-DSDK_64BIT"], ["-target", "armv5te-none-eabi"]):
                    fixture_run(["/usr/bin/clang", "-x", language, *target,
                        "-fsyntax-only", str(header)], check=True, capture_output=True)

    def test_native_libc_declarations_are_exact_and_calls_unchanged(self):
        for relative, declarations in native.LIBC_DECLARATIONS.items():
            original = (GAME / relative).read_text()
            expected = native.coordinated_adapt(relative, original) if relative in native.COORDINATED_SOURCES else original
            for declaration in declarations:
                expected = native.drop(expected, declaration)
            prepared = native.coordinated_adapt(relative, original) if relative in native.COORDINATED_SOURCES else original
            result = native.native_libc(relative, prepared)
            if relative == 'src/lobby/lobby_channel_map_insert_node.cpp':
                # This unit also corrects native storage layout. Its static
                # assertions are checked by the production C++ compilation;
                # normalize only those edits to keep checking every libc
                # declaration removal and leave all original calls intact.
                result = result.replace('#include <stddef.h>\n#include <stdint.h>\n', '', 1)
                result = result.replace('    u32 w[4];', '    u32 w[3];', 1)
                result = result.replace('    uintptr_t w[6];', '    u32 w[6];', 1)
                result, checks = re.subn(
                    r'\nstatic_assert\(sizeof\(String\).*?'
                    r'static_assert\(offsetof\(Tree, xC\)[^;]+;\n\n',
                    '', result, count=1, flags=re.S)
                self.assertEqual(checks, 1)
            if relative == 'src/lobby/ppw_lobby.cpp':
                expected = native.replace(expected, 'using std::va_list;', 'using ::va_list;')
            headers = '#include <stdio.h>\n#include <string.h>\n'
            if relative == 'src/lobby/ppw_lobby.cpp':
                headers += '#include <cstring>\n'
            expected = headers + expected
            self.assertEqual(result, expected)
            with self.assertRaises(ValueError, msg=relative):
                native.native_libc(relative, prepared.replace(
                    declarations[0], "/* changed declaration */", 1))
        # Compile and run genuine native libc calls with fortification still on.
        with fixture_workspace(WORK,self) as directory:
            for language, suffix in (("c", ".c"), ("c++", ".cpp")):
                source = Path(directory) / ("libc" + suffix)
                relative = "lib/NitroDWC/src/gt_socket.c"
                text = "\n".join(native.LIBC_DECLARATIONS[relative])
                source.write_text(native.native_libc(relative, text) + r"""
#if _FORTIFY_SOURCE != 2
#error Fortification must remain enabled
#endif
#ifndef __cplusplus
#ifndef sprintf
#error Darwin C sprintf fortification macro must remain enabled
#endif
#endif
int main(void) {
    char data[32];
    memset(data, 0, sizeof(data));
    sprintf(data, "%s:%d", "native", 64);
    if (strncmp(data, "native:64", sizeof(data))) return 1;
    memmove(data + 1, data, 10);
    return memcmp(data + 1, "native:64", 10) != 0;
}
""")
                exe = Path(directory) / ("libc-" + language)
                fixture_run(["/usr/bin/clang", "-x", language, "-O2", "-D_FORTIFY_SOURCE=2",
                    str(source), "-o", str(exe)], check=True, capture_output=True)
                fixture_run([str(exe)], check=True, capture_output=True)

    def test_wifi_archive_layout_and_actual_allocation(self):
        relative = "include/wifi_setup/wifi_setup_ui.h"
        original = (GAME / relative).read_text()
        adapted = native.adapt(relative, original, GAME)
        self.assertIn("#ifndef SDK_64BIT\n    u8 unk_88[", adapted)
        with self.assertRaisesRegex(ValueError, "Native adaptation source drift"):
            native.adapt(relative, original.replace("u16 lockId;", "u32 lockId;"), GAME)
        relative = "src/wifi_setup/wifi_setup_share.c"
        original = (GAME / relative).read_text()
        adapted = native.adapt(relative, original, GAME)
        old = "WifiSetupHeap_AllocZeroed(sizeof(WifiSetupArchiveState), 4)"
        self.assertEqual(adapted, original.replace(old,
            "WifiSetupHeap_AllocZeroed(sizeof(WifiSetupArchiveState), _Alignof(WifiSetupArchiveState))"))
        with self.assertRaises(ValueError):
            native.adapt(relative, original.replace(old, "changed"), GAME)
        # Use the actual native header and compile the entire adapted source to IR.
        # No heap or SDK mocks: the original heap remains a separate runtime blocker.
        from audit_overlays import arguments
        entries = json.loads((WORK / "compile_commands.json").read_text())
        entry = next(e for e in entries if e["file"].endswith("/src/intro_movie.c"))
        flags = arguments(entry)
        flags.remove("-fsyntax-only")
        with fixture_workspace(WORK,self) as directory:
            directory = Path(directory)
            source, exe = directory / "layout.c", directory / "layout"
            source.write_text(r"""
#include "wifi_setup/wifi_setup_ui.h"
#include <stdio.h>
int main(void) {
    _Static_assert(_Alignof(WifiSetupArchiveState) > 4, "ARM64 requires stronger alignment");
    _Static_assert(_Alignof(WifiSetupArchiveState) == _Alignof(FSArchive), "native state alignment");
    _Static_assert(offsetof(WifiSetupArchiveState, tables) == 0, "first field");
    _Static_assert(offsetof(WifiSetupArchiveState, filePool) % _Alignof(void*) == 0, "pool alignment");
    printf("%zu %zu\n", sizeof(WifiSetupArchiveState), _Alignof(WifiSetupArchiveState));
    return 0;
}
""")
            fixture_run(flags + [str(source), "-o", str(exe)], cwd=entry["directory"],
                check=True, capture_output=True)
            size, alignment = map(int, subprocess.check_output([str(exe)], text=True).split())
            print(f"Native WifiSetupArchiveState: size={size}, alignment={alignment}")
            generated = WORK / "native" / relative
            ir = directory / "share.ll"
            fixture_run(flags + ["-iquote", str((GAME / relative).parent), "-S", "-emit-llvm",
                str(generated), "-o", str(ir)], cwd=entry["directory"], check=True, capture_output=True)
            function = ir.read_text().split("define void @WifiSetupArchive_Load(", 1)[1].split("\n}", 1)[0]
            calls = re.findall(r"call ptr @WifiSetupHeap_AllocZeroed\(i32 noundef (\d+), i32 noundef (\d+)\)", function)
            self.assertEqual(tuple(map(int, calls[0])), (size, alignment))

    def test_typed_assembly_storage_is_guarded(self):
        for name, owners in native.STORAGE.items():
            source = GAME / "lib/asm" / name
            original = source.read_text()
            result = native.native_storage(original, source)
            for owner in owners.split():
                self.assertRegex(result, r"(?m)^[^\n;]*\b" + owner + r"(?:\[[^\]]*\])?;")
            self.assertNotIn(".space", result)
            if "gSndMainState" in owners:
                self.assertIn("offsetof(SndMainState, preSleep)", result)
                self.assertIn("offsetof(SndPlayerInfo, playerList.numObjects)", result)
                self.assertIn("sizeof(SndPlayerInfo)", result)
            with self.assertRaisesRegex(ValueError, "ownership changed"):
                native.native_storage(original.replace(".space 0xC", ".space 0x10", 1), source)


    def test_every_party_action_and_cancel_value(self):
        original = (GAME / "src/party_menu_list_items.c").read_text()
        result = semantic_adapt("src/party_menu_list_items.c", original)
        entries, expected = native.party_actions(original)
        self.assertEqual(len(entries), 30)
        actual = native.span(result, "static const u32 _02101CB8[] = {", "\n};")
        self.assertEqual(actual, expected)
        self.assertEqual(actual.count("= LIST_CANCEL,"), 3)
        # Take and TakeMail must remain distinct identifiers and callbacks.
        self.assertIn("[PARTY_MON_CONTEXT_MENU_TAKE_MAIL] = PARTY_MON_CONTEXT_MENU_TAKE_MAIL,", actual)
        self.assertNotIn("PARTY_MON_CONTEXT_MENU_TAKEMail", result)
        for action, callback in entries:
            self.assertIn(f"[{action}] = {callback},", result)
        # Every original callback body and the original getter are untouched.
        first, last = original.index("static const u32 _02101CB8[]"), original.index("u32 GetPartyMenuContextMenuActionFunc")
        native_first, native_last = result.index("static const u32 _02101CB8[]"), result.index("u32 GetPartyMenuContextMenuActionFunc")
        self.assertEqual(result[:native_first], original[:first])
        self.assertEqual(result[native_last:result.index("\nvoid HG_PartyMenu_InvokeAction")], original[last:])

    def test_party_source_has_only_verified_dispatch_changes(self):
        original = (GAME / "src/party_menu.c").read_text()
        result = native.adapt("src/party_menu.c", original, GAME)
        self.assertEqual(result.count("HG_PartyMenu_InvokeAction(func, partyMenu,"), 2)
        self.assertNotIn("((PartyMonContextMenuActionFunc)func)", result)

    def test_private_comm_state_helpers_stay_private(self):
        source = (GAME / "src/comm_state.c").read_text()
        original = (GAME / "include/comm_state_internal.h").read_text()
        result = native.adapt("include/comm_state_internal.h", original, GAME)
        private = set(re.findall(r"^static\s+(?:void|BOOL|s32|int)\s+(CommState_\w+)\(", source, re.M))
        self.assertEqual(len(private), 77)
        for name in private:
            self.assertNotRegex(result, rf"\b{name}\s*\(")
        self.assertIn('DWC_Init((void *)', source)
        adapted = native.adapt("src/comm_state.c", source, GAME)
        for name in private:
            self.assertRegex(adapted, rf"static\s+(?:void|BOOL|s32|int)\s+{name}\(")
        self.assertIn("((uintptr_t)work + 31) & ~(uintptr_t)31", adapted)

    def test_changed_source_is_rejected(self):
        text = (GAME / "lib/NitroSystem/src/g2d_char_canvas.c").read_text()
        with self.assertRaises(ValueError):
            native.adapt("lib/NitroSystem/src/g2d_char_canvas.c", text.replace("asm { clz x, x }", "unknown"), GAME)
        with self.assertRaises(ValueError):
            native.adapt("not-a-registered-file.c", "", GAME)
        original = (GAME / "lib/NitroSystem/src/snd_arc.c").read_text()
        with self.assertRaises(ValueError):
            native.adapt("lib/NitroSystem/src/snd_arc.c", original.replace("(u32)arc", "(void *)arc", 1), GAME)

    def test_unchanged_outputs_are_not_rewritten(self):
        with tempfile.TemporaryDirectory(dir=WORK) as directory:
            path = Path(directory) / "native.c"
            native.write_if_changed(path, "same\n")
            stamp = path.stat().st_mtime_ns
            native.write_if_changed(path, "same\n")
            self.assertEqual(path.stat().st_mtime_ns, stamp)

    def test_cli_paths_and_upstream_write_rejection(self):
        with tempfile.TemporaryDirectory(prefix='native "sources" ', dir=WORK) as directory:
            work = Path(directory)
            root = work / "original tree"
            source = root / "lib/NitroSystem/src/g2d_char_canvas.c"
            source.parent.mkdir(parents=True)
            original = (GAME / source.relative_to(root)).read_text()
            source.write_text(original)
            output = work / "build tree" / "canvas.c"
            command = [sys.executable, "-B", str(ROOT / "cmake/native_sources.py"),
                       "--root", str(root), "--input", str(source), "--output", str(output)]
            fixture_run(command, cwd=work, check=True, capture_output=True)
            self.assertTrue(output.read_text().startswith(
                f'#line 1 {json.dumps(str(source), ensure_ascii=False)}\n'))
            stamp = output.stat().st_mtime_ns
            fixture_run(command, cwd=work, check=True, capture_output=True)
            self.assertEqual(output.stat().st_mtime_ns, stamp)
            # An explicit destination in upstream must fail without touching it.
            command[-1] = str(source)
            failure = fixture_run(command, cwd=work, capture_output=True, text=True)
            self.assertNotEqual(failure.returncode, 0)
            self.assertIn("must not overwrite original upstream files", failure.stderr)
            self.assertEqual(source.read_text(), original)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", required=True, type=Path)
    args, unittest_args = parser.parse_known_args()
    WORK = args.work.resolve()
    if not WORK.is_dir():
        parser.error("--work must be an existing build directory")
    unittest.main(argv=[sys.argv[0], *unittest_args])
