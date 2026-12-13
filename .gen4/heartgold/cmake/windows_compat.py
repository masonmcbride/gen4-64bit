"""Win64 ABI adaptations applied after the checked Silicon source adapter."""
import argparse
from pathlib import Path
import re


WIFI_FORMAT = (
    'src/wifi_setup/wifi_setup_screens.c',
    'src/wifi_setup/wifi_setup_settings.c',
    'src/wifi_setup/wifi_setup_error_screen.c',
)
CASE_COMPARE = (
    'lib/NitroDWC/src/sb_server.c', 'lib/NitroDWC/src/sb_serverlist.c',
    'src/chat/chat_channel.c', 'src/chat/chat_handlers.c', 'src/chat/chat_main.c',
    'lib/include/dwc/chat_internal.h',
    'lib/MSL_C/src/msl_string_extras.c',
)
LOWER = (
    'lib/NitroDWC/src/gp_operation.c', 'lib/NitroDWC/src/gp_connect.c',
    'lib/NitroDWC/src/gp_search.c', 'lib/NitroDWC/src/gs_platform.c',
)
PLACEMENT_NEW = (
    'src/lobby/lobby_event_deque_capacity.cpp', 'src/lobby/lobby_channel_map_insert_node.cpp',
    'src/lobby/lobby_user_id_set_copy_nodes.cpp',
)
AUTH = 'lib/NitroDWC/src/auth_request.c'
AVAILABILITY = 'lib/NitroDWC/src/available_check_poll.c'
DEQUE = 'src/lobby/lobby_event_deque_assign.cpp'
DEQUE_HEADER = 'include/lobby_event_deque.h'
NOTHROW_NEW = 'src/lobby/lobby_event_vector_assign_range.c'
POKEWALKER_ALIASES = 'src/application/pokewalker/pokewalker_ir_requests.c'
DWC_STATUS = 'lib/NitroDWC/asm/dwc_lib_data.s'
LOBBY_ALIASES = tuple(f'src/lobby/lobby_chat_{name}.cpp' for name in (
    'on_enum_channels', 'on_enum_users', 'channel_callbacks', 'channel_queries',
    'get_channel_mode_async', 'enter_channel'))
SINIT = ('src/battle/battle_main.c', 'src/application/ball_capsule_editor.c')
SOURCES = (*WIFI_FORMAT, *CASE_COMPARE, *LOWER, *PLACEMENT_NEW, *LOBBY_ALIASES,
           AUTH, AVAILABILITY, DEQUE, DEQUE_HEADER, NOTHROW_NEW, POKEWALKER_ALIASES,
           DWC_STATUS, *SINIT)


def rewrite(text, pattern, updated, count=None):
    result, changed = re.subn(pattern, updated, text, flags=re.M)
    if not changed or (count is not None and changed != count):
        raise ValueError(f'Win64 adaptation found {changed} instances of {pattern!r}')
    return result


def adapt_windows(relative, text):
    if relative in WIFI_FORMAT:
        return rewrite(text, r'^extern int swprintf\([^\n]+\);$', '#include <wchar.h>', 1)
    if relative == AUTH:
        return rewrite(text, r'^extern u32 wcslen\(const u16 \*s\);$', '#include <wchar.h>', 1)
    if relative in CASE_COMPARE:
        if relative.endswith('msl_string_extras.c'):
            text = rewrite(text, r'\bstricmp\b', 'HG_MslStrICmp')
        return rewrite(text, r'\bstrnicmp\b', 'HG_MslStrNICmp')
    if relative in LOWER:
        text = re.sub(r'extern void _strlwr\(', 'extern char *_strlwr(', text)
        return rewrite(text, r'\b_strlwr\b', 'HG_MslStrLower')
    if relative in PLACEMENT_NEW:
        return rewrite(text, r'operator new\(unsigned long,', 'operator new(__SIZE_TYPE__,', 1)
    if relative in LOBBY_ALIASES:
        return rewrite(text, r'(?<=")_Lobby(?=(?:Chat_Get\w+|RequestMap_Find)")', 'Lobby')
    if relative == POKEWALKER_ALIASES:
        return rewrite(text, r'(?<=[ ,])_gPokewalkerIr', 'gPokewalkerIr', 21)
    if relative == DWC_STATUS:
        text = rewrite(text, r'^\.section __DATA,__data$', '.section .ntrdata,"dw"')
        return rewrite(text, r'(^\.globl |^)_([a-zA-Z_][\w]*(?=:$|$))', r'\1\2')
    if relative in SINIT:
        text = rewrite(text, r'\(\*NitroStaticInit_\[\]\)', '(*const NitroStaticInit_[])', 1)
        return rewrite(text, r'__DATA,__ntr_sinit', '.ntrinit', 1)
    if relative == NOTHROW_NEW:
        return rewrite(text, r'\b_ZnamRKSt9nothrow_t\b', '_ZnayRKSt9nothrow_t', 2)
    if relative == AVAILABILITY:
        text = rewrite(text, r'\\n\.alt_entry _ov00_\w+', '', 5)
        return rewrite(text, r'(?<=[ .,_])_(?=ov00_|HG_NativeAvailableCheckState)', '')
    if relative == DEQUE_HEADER:
        return rewrite(text, r'^(    LobbyEventDequeIterator\(const LobbyEventDequeIterator &other\).*)$',
                       r'    LobbyEventDequeIterator() = default;\n\1', 1)
    if relative == DEQUE:
        start = text.index('// ARM64 ABI bridge only;')
        stop = text.index('#include <nitro/code32.h>', start)
        return text[:start] + '''// Bridge the original C out-parameter ABI with the compiler's Win64 return ABI.
extern "C" void HG_LobbyIteratorAtOut(LobbyEventDequeIterator *, LobbyEventDeque *, u32)
    __asm__("LobbyEventDeque_IteratorAt");

static LobbyEventDequeIterator HG_LobbyIteratorAtNative(LobbyEventDeque *deque, u32 index) {
    LobbyEventDequeIterator result;
    HG_LobbyIteratorAtOut(&result, deque, index);
    return result;
}

''' + text[stop:]
    raise ValueError(f'Unknown Win64 adaptation: {relative}')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--list', action='store_true')
    p.add_argument('--relative')
    p.add_argument('--input', type=Path)
    p.add_argument('--output', type=Path)
    args = p.parse_args()
    if args.list:
        print(';'.join(SOURCES))
        return
    if not all((args.relative, args.input, args.output)):
        p.error('Specify --relative, --input, and --output')
    result = adapt_windows(args.relative, args.input.read_text())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if not args.output.exists() or args.output.read_text() != result:
        args.output.write_text(result)


if __name__ == '__main__':
    main()
