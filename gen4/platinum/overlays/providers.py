"""Select the native middleware in the shared source checkout."""
from collections import defaultdict
import re
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "common/compiler"))
from source_rules import cmake_quote, sdk_data


def shared_libraries(root, output, plan, *, coff):
    compiler = Path(__file__).resolve().parents[2] / 'heartgold/compiler'
    sys.path.insert(0, str(compiler))
    import native_sources as native
    import native_data_ir as data
    groups = defaultdict(list)

    def prepare(name):
        source = root / name
        if name == 'lib/NitroWiFi/src/socl_resolver.c':
            # The shared SOC layer talks to host sockets. Return the same
            # address in host byte order to lower-level SOCL callers.
            text = source.read_text()
            start = text.index('u32 SOCL_GetHostID(void) {')
            end = text.index('\n}', start)
            dest = 'shared/' + name
            plan[dest] = (text[:start] + '#include "wireless/native_network.h"\n'
                          'u32 SOCL_GetHostID(void) {\n'
                          '    return HG_NetIsStarted() ? Socl_Swap32(HG_NetHostAddress()) : 0;' + text[end:])
            return output / dest
        if coff and name in native.WINDOWS_SOURCES:
            mode = 'windows-native'
        elif name in native._registered:
            mode = 'native'
        else:
            return source
        dest = 'shared/' + name
        plan[dest] = native.render_resolved(root, source, mode)
        if name.endswith('/ap_connect_control.c'):
            # Preserve caller data through the HTTP completion and progress callbacks.
            text = '#include <nitro.h>\n' + plan[dest]
            text = re.sub(r'(typedef void \(\*Http(?:Done|Prog)Cb\)\(.*), int\);', r'\1, void *);', text)
            text = text.replace('HttpDoneCb cb, int param)', 'HttpDoneCb cb, void *param)')
            text = text.replace('    int param;', '    void *param;')
            # Platinum owns access-point selection, connectivity and WDS.
            first = text.index('int DWC_AC_Create(InitParam *param) {')
            last = text.index('void DWCi_AC_SetSpecifiedApEx(', first)
            text = text[:first] + text[last:]
            first = text.index('void DWCi_AC_SetUserProfile(int idx, const void *src) {')
            last = text.index('void *DWCi_AC_Alloc(', first)
            plan[dest] = text[:first] + text[last:]
        if name.endswith(('/net_common.c', '/dwc_login.c')):
            # Hand the caller's HTTP storage to the Platinum adapter. Its
            # native auth service owns a separate connection and cancel flag.
            text = plan[dest].replace('DWCi_Auth_Start(', 'DWC_Auth_Create(')
            text = text.replace('DWCi_Svl_Init(', 'DWC_Svl_Init(')
            text = text.replace('extern int DWCi_AC_SetSpecifiedApEx(void *, void *, u32, void *, int);',
                                'extern void DWC_AC_SetSpecifyApEx(const void *, const void *, int, const char *, int);')
            text = text.replace('DWCi_AC_SetSpecifiedApEx(', 'DWC_AC_SetSpecifyApEx(')
            plan[dest] = text.replace('#include "dwc/net_common_internal.h"',
                                      '#include "dwc/net_common_internal.h"\n'
                                      'extern int DWC_Auth_Create(AuthParams *, void *);\n'
                                      'extern int DWC_Svl_Init(NasAllocFunc, NasFreeFunc);')
        if name.endswith(('/net_common.c', '/net_common_internal.h')):
            text = plan[dest]
            for func, types in [('SetAttr', 'char *, char *, char *'), ('GetFileListNumAsync', 'int *'),
                                ('GetFileAsync', 'void *, void *, int'), ('GetProgress', 'u32 *, u32 *')]:
                parameters = ', '.join(kind + ('' if kind.endswith('*') else ' ') + arg
                                       for kind, arg in zip(types.split(', '), 'abc'))
                text = re.sub(r'(DWC_Nd' + func + r')\([^)]*\)', r'\1(' + parameters + ')', text)
                text = re.sub(r'(NdEngine_' + func + r's?)\(int[^)]*\)', r'\1(' + types + ')', text)
            text = text.replace('(int)DWCi_NdCallback', 'DWCi_NdCallback')
            text = text.replace('char *, char *, char *, char *, int);',
                                'char *, char *, char *, char *, void (*)(int, unsigned, int));')
            plan[dest] = text
        return output / dest

    for name in sorted(native._registered.union(native.WINDOWS_SOURCES if coff else ())):
        if name.endswith('.h') and name.startswith(('lib/include/nnsys/', 'lib/include/vct/',
                                                    'lib/include/dwc/', 'lib/NitroDWC/src/')):
            prepare(name)

    # Keep the original character data layout and both games' field names.
    header = 'lib/include/nnsys/g2d/fmt/g2d_Character_data.h'
    plan['shared/' + header] = (root / header).read_text().replace(
        'GXOBJVRamModeChar mapingType;', 'union { GXOBJVRamModeChar mapingType, mappingType; };')
    header = 'lib/include/dwc/dwc_account_internal.h'
    plan['shared/' + header] = (root / header).read_text().replace(
        'u32 gsProfileId;', 'union { u32 gsProfileId, gs_profile_id; };')
    plan['shared/lib/include/to90_login_callback_private.h'] = (
        root / 'include/to90_login_callback_private.h').read_text().replace('#include "global.h"', '#include <nitro.h>')

    header = 'lib/include/dwc/net_common_internal.h'
    plan['shared/' + header] = plan['shared/' + header].replace(
        'int apType;', 'union { int apType, aptype; };')
    header = 'lib/include/dwc/auth_internal.h'
    plan['shared/' + header] = plan['shared/' + header].replace(
        'char servicetoken[303];', 'union { char servicetoken[303], svltoken[303]; };')
    for folder, group in [('lib/NitroSystem/src', None), ('lib/libVCT/src', 'vct'),
                          ('lib/NitroWiFi/src', 'soc'), ('lib/libCPS/src', 'soc'),
                          ('lib/NitroDWC/src', 'dwcbase'), ('src/chat', 'dwcgschat')]:
        for path in sorted((root / folder).glob('*.c')):
            # Backup memory, authentication and download are already provided by
            # Platinum's native wireless targets over the same upstream code.
            if path.stem in ('stubsmd5', 'dwc_nvram', 'dwc_bm', 'dwc_bm_init', 'dwc_auth_wifi_id'):
                continue
            if path.stem.startswith(('auth_', 'http_socket_', 'http_engine_')):
                continue
            key = group or 'nns' + path.stem.split('_')[0]
            if path.stem.startswith('wcm'):
                key = 'wcm'
            groups[key].append(prepare(path.relative_to(root).as_posix()))

    groups['dwcbase'].append(prepare('lib/MSL_C/src/msl_string_extras.c'))

    def generated(group, name, text):
        dest = 'shared/' + name
        plan[dest] = text
        groups[group].append(output / dest)

    for name, group in [('nnsys_g3d_snd_bss', 'nnsg3d'), ('nnsys_snd_arc_strm_bss', 'nnssnd'),
                        ('nnsys_g2d_bss', 'nnsg2d'), ('vct_bss', 'vct'), ('vct_control_bss', 'vct'),
                        ('nnsys_data', 'nnsgfd')]:
        source = root / 'lib/asm' / (name + '.s')
        kind = 'coff-storage' if coff else 'native-storage'
        if name == 'nnsys_data':
            kind = 'g3-coff-tables' if coff else 'g3-probe-tables'
        generated(group, name + '.c', sdk_data(kind, source.read_text(), source))
    for name, group in [('lib/asm/vct_data', 'vct'), ('lib/NitroDWC/asm/dwc_account_data', 'dwcbase')]:
        generated(group, Path(name).name + '.S', data.assembly_data_emit(
            root, name + '.o', 'coff' if coff else 'macho'))

    # Keep GameSpy's chat protocol table. Platinum supplies its own C++ lobby
    # classes and its own download engine, including their callback storage.
    from assembly import emit_data
    fmt = 'coff' if coff else 'macho'
    chat = data.assembly_data_recipe(root, 'lib/NitroDWC/asm/dwc_lobby_chat_data.o')
    generated('dwcgschat', 'chat.S', emit_data(
        [b for b in chat if not b['pointers'] or b['symbol'] == 'ciServerMessageHandlers'], fmt))
    http = data.assembly_data_recipe(root, 'lib/NitroDWC/asm/http_data.o')
    labels = [b['symbol'] for b in http]
    def span(start, stop):
        return http[labels.index(start):labels.index(stop)]
    gamespy = (span('ghiPercentEscape', 'gNdBase64Alphabet') +
               span('sStr_ghiFreeBuffer', 'gNdCaNintendoExponent') + span('ghiProxyPort', 'gNdWork'))
    generated('dwcbase', 'http.S', emit_data(gamespy, fmt))

    plan['shared/abi.c'] = data.dwc_native_data_abi_source(root)
    cmake, inventory = [], {}
    for group, sources in sorted(groups.items()):
        cmake.extend([f'platinum_middleware(lib{group} IMAGES main SOURCES',
                      *(cmake_quote(path) for path in sources), ')',
                      f'platinum_shared_headers(platinum_lib{group})'])
        inventory[f'lib{group}.a'] = dict(images=['main'], compiled_members=len(sources))
    return cmake, inventory


def wireless_data(root, abi_object, output, *, coff):
    from assembly import emit_data
    from source_rules import write_if_changed
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'heartgold/compiler'))
    import native_data_ir as data
    abi = data.dwc_native_data_read_abi(abi_object, coff=coff)
    images, _ = data.dwc_native_data_make(root, abi)
    # Platinum's settings, HTTP and login modules own their service state.
    owned = {'gDwcAuthState', 'ov00_0221A69C', 'ov00_0221A6A0', 'gDwcNetCheckState',
             'ov00_0221A6BC', 'ov00_0221A6D0', 'ov00_0221A6EC', 'gDwcSvcLocWork'}
    blocks = [block for group in images.values() for block in group if block['symbol'] not in owned]
    write_if_changed(output, emit_data(blocks, 'coff' if coff else 'macho', subsections=True))


if __name__ == '__main__':
    wireless_data(*map(Path, sys.argv[1:4]), coff=sys.argv[4] == 'Windows')
