#!/usr/bin/env -S uv run --managed-python --script
"""Prepare native compile inputs from Platinum's matching Nintendo DS build."""

import argparse
import configparser
import json
from pathlib import Path
import re
import subprocess
import sys


port = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(port / 'assets'), str(port / 'wireless'), str(port.parent / 'common/compiler')]
from compilation import preprocessor_options, publish_sources
from cartridge import overlay_initializers, trainer_ai_data, verify_cartridge
from wireless import wireless_members
from source_rules import (apply_patch_record, clang_overlay, cmake_overlay_index, cmake_quote, cmake_set, digest,
                          image_manifest, image_owners, load_catalogue, overlay_definitions)


DS_DEFINES = {'SDK_ARM9', 'SDK_CW', 'SDK_CODE_ARM'}
OVERLAY_ID = re.compile(r'^\s*\d+:\s+([0-9a-fA-F]+)\s+.*\sSDK_OVERLAY_(\w+)_ID\s*$', re.M)
SOURCE_LIBRARIES = {
    'libnnsfnd.a', 'libnnsgfd.a', 'libnnsg2d.a', 'libnnsg3d.a', 'libnnssnd.a',
    'libdwcaccount.a', 'libdwcbase.a', 'libdwcgscommon.a', 'libdwcgsgp.a',
    'libdwcgsgstats.a', 'libdwcgsgt2.a', 'libdwcgsnatneg.a', 'libdwcgsqr2.a',
    'libdwcgsserverbrowsing.a', 'libdwcgsghttp.a', 'libdwcgschat.a', 'libdwcenc.a',
    'libdwcilobby.a', 'libdwcppwlobby.a', 'libcrypto_static.a', 'libcrypto_ov97.a',
    'libvct.a', 'libspl.a', 'libgds.a', 'libsoc.a', 'libwcm.a',
}


def git(path, *args):
    return subprocess.check_output(['git', '--no-optional-locks', '-C', str(path), *args], text=True).strip()


def wrap_checkouts(game, checkout):
    roots = {}
    for path in (game / 'subprojects').glob('*.wrap'):
        wrap = configparser.ConfigParser(interpolation=None)
        wrap.read(path)
        if 'wrap-git' not in wrap:
            continue
        info = wrap['wrap-git']
        name = info.get('directory', path.stem)
        root = checkout / 'subprojects' / name
        if root.is_dir():
            if git(root, 'rev-parse', 'HEAD') != info['revision']:
                # Tool-only wraps can pin a release tag rather than a commit.
                if git(root, 'rev-parse', f'{info["revision"]}^{{commit}}') != git(root, 'rev-parse', 'HEAD'):
                    raise ValueError(f'SDK wrap revision drift: {root}')
            dirty = git(root, 'status', '--porcelain', '--untracked-files=all')
            if any(line != '?? .meson-subproject-wrap-hash.txt' for line in dirty.splitlines()):
                raise ValueError(f'SDK wrap contains local changes: {root}')
            roots[name] = root
    return roots


def source_libraries(commands, images, ds_build, checkout, game, wraps):
    owners = {lib: names for lib, names in image_owners(images, 'libraries').items()
              if lib in SOURCE_LIBRARIES}
    if set(owners) != SOURCE_LIBRARIES:
        raise ValueError(f'Native source libraries absent from DS link: {SOURCE_LIBRARIES - set(owners)}')

    def resolve(path):
        if path.is_relative_to(ds_build):
            return path if path == ds_build else None
        relative = path.relative_to(checkout)
        if relative.parts[:1] == ('subprojects',):
            name = relative.parts[1]
            if name.startswith('NitroSDK-'):
                return None
            if name not in wraps:
                raise ValueError(f'Unpinned middleware path: {path}')
            return path
        return game / relative

    libraries = {}
    for row in commands:
        output = Path(row['output'])
        library = output.parent.name.removesuffix('.p')
        if library not in owners or Path(row['file']).suffix not in {'.c', '.cpp'}:
            continue
        if Path(row['directory']).resolve() != ds_build:
            raise ValueError(f'Unexpected compiler directory for {library}')
        source = resolve((ds_build / row['file']).resolve())
        if source is None or not source.is_file():
            raise ValueError(f'Pinned source missing for {output}')
        includes, definitions = [], []
        for option in preprocessor_options(row):
            if option.startswith('-I'):
                include = resolve((ds_build / option[2:]).resolve())
                if include is not None:
                    includes.append(include)
            elif option.startswith('-D') and option[2:] not in DS_DEFINES:
                definitions.append(option[2:])
        record = libraries.setdefault(library, (includes, definitions, []))
        if record[:2] != (includes, definitions) or source in record[2]:
            raise ValueError(f'Inconsistent compilation inputs for {library}')
        record[2].append(source)
    if set(libraries) != set(owners):
        raise ValueError(f'Source archive missing from DS compilation: {set(owners) - set(libraries)}')

    cmake = []
    for library, (includes, definitions, sources) in sorted(libraries.items()):
        cmake.extend([f'platinum_middleware({library.removesuffix(".a")}',
                      '    IMAGES', *(cmake_quote(name) for name in owners[library]),
                      '    INCLUDES', *(cmake_quote(path) for path in includes),
                      '    DEFINITIONS', *(cmake_quote(item) for item in definitions),
                      '    SOURCES', *(cmake_quote(path) for path in sources), ')'])
    return cmake, {name: {'images': owners[name], 'compiled_members': len(record[2])}
                   for name, record in sorted(libraries.items())}


def menu_values(name, text):
    """StringList values can carry either 32-bit choice IDs or native callbacks."""
    if name in ('include/string_list.h', 'src/string_list.c'):
        return re.sub(r'\bu32 index\b', 'uPtr index', text)
    if name in ('include/menu.h', 'src/menu.c', 'include/list_menu.h', 'src/list_menu.c'):
        text = re.sub(r'\bu32 (?=(?:List)?Menu_\w+\(|result\b)', 'uPtr ', text)
        text = text.replace('(u32)menu->template.', '(uPtr)menu->template.')
        return text.replace('choices[menu->cursorPos].callbackFunction', 'choices[menu->cursorPos].index')
    if name in ('src/main_menu/mystery_gift_app.c', 'src/main_menu/wonder_cards_app.c'):
        # A numeric transition must initialize the full union, including the upper word.
        text = text.replace('enum WonderCardsAppState targetState;', 'uPtr targetState;')
        text = text.replace('u32 asU32;', 'uPtr value;').replace('.stateChange.asU32', '.stateChange.value')
        text = text.replace('(u32)entries[i].stateTransitionFuncPtr', '(uPtr)entries[i].stateTransitionFuncPtr')
        text = text.replace('.entryID = NULL,', '.entryID = 0,')
        return text.replace('u32 input = ListMenu_ProcessInput(', 'uPtr input = ListMenu_ProcessInput(')
    if '/applications/party_menu/' in name:
        text = text.replace('u32 PartyMenu_GetAction(', 'uPtr PartyMenu_GetAction(').replace('u32 raw;', 'uPtr raw;')
        return re.sub(r'u32 (\w+ = Menu_ProcessInput\(application->contextMenu\))', r'uPtr \1', text)
    if '/applications/bag/' in name:
        text = text.replace('const u32 BagApplication_GetItemActionFunc', 'uPtr BagApplication_GetItemActionFunc')
        text = text.replace('u32 sItemActionFuncs[]', 'uPtr sItemActionFuncs[]')
        text = text.replace('u32 selectedOption = Menu_ProcessInput(', 'uPtr selectedOption = Menu_ProcessInput(')
        return text.replace('(u32)ItemActionFunc_', '(uPtr)ItemActionFunc_')
    if '/applications/capsule_menu/' in name:
        text = text.replace('u32 result = Menu_ProcessInput(', 'uPtr result = Menu_ProcessInput(')
        return text.replace('gSealListMenuEntries[stringIDs[i]].func', '(uPtr)gSealListMenuEntries[stringIDs[i]].func')
    if name in ('include/underground/menus.h', 'src/underground/menus.c', 'src/underground/player_talk.c'):
        text = text.replace('u32 startMenuInput;', 'uPtr startMenuInput;').replace('u32 callback;', 'uPtr callback;')
        # Only this talk menu returns a callback. Other menus in the file return IDs.
        text = re.sub(r'(static BOOL UndergroundTalk_HandleTalkMenu\([^;]+?{\s+TalkMenu \*menu = data;\s+)u32 input',
                      r'\1uPtr input', text)
        return re.sub(r'\(u32\)(?=Underground(?:Talk|Menu)_)', '(uPtr)', text)
    return text


def callback_types(name, text):
    if name in ('include/item_use_functions.h', 'src/item_use_functions.c'):
        text = text.replace('u32 ItemUseFunction_Get(', 'uPtr ItemUseFunction_Get(')
        return text.replace('(u32)sItemUseFuncs[', '(uPtr)sItemUseFuncs[')
    if name in ('src/comm_manager.c', 'src/underground/comm_manager.c'):
        # Task tables only compare functions for identity. Keep their declared function types.
        text = re.sub(r'\bu32 (task|tasks|connectFunctions|waitFunctions)\b', r'CommTaskFunc \1', text)
        text = re.sub(r'\bu32 ((?:current|main|move)Task\w*|baseTransitionTasks|inputAllowedTasks)\b',
                      r'FieldCommTask \1', text)
        text = re.sub(r'\(u32\)(sCommMan|fieldCommMan)->task', r'\1 ? \1->task : NULL', text)
        return re.sub(r'\(u32\)(?=CommTask_|CommManUnderground_)', '', text)
    if name.endswith('/ov65_02235060.c'):
        return text.replace('(u32)param0->unk_18 == (u32)ov65_02235EF8', 'param0->unk_18 == ov65_02235EF8')
    return text



def integer_arguments(name, text):
    if not (name.startswith('src/') and 'NULL' in text):
        return text
    if name.endswith('/poketch_graphics.c'):
        # The last task field is extraDataSize, even for the sentinel with a null callback.
        text = re.sub(r'(\{ (?:TASK_\w+|POKETCH_EMPTY_TASK),\s+\w+,\s+)NULL( \})', r'\g<1>0\2', text)
    if name.startswith('src/battle/'):
        # A move's battle context may be a null pointer. The move ID and flags are integers.
        text = re.sub(r'(?m)^([ \t]*BattleController_SetMoveAnimation\([^\n;]*\);)$',
                      lambda m: m[0].replace(', 0, NULL,', ', 0, 0,').replace(', NULL);', ', 0);'), text)
        text = re.sub(r'(SOUND_VOLUME_MAX,\s*)NULL(,\s*HEAP_ID_BATTLE)', r'\g<1>0\2', text)
        text = re.sub(r'(\bBattleController_EmitShow(?:Pokemon|YesNoMenu)\([^,]+, [^,]+, )([^;\n]*)',
                      lambda m: m[1] + re.sub(r'\bNULL\b', '0', m[2]), text)
    return re.sub(r'(\b(?:G2_SetWnd\w+Plane|BattleContext_Get|PokemonSprite_InitAnim|SysTask_Start)\([^;\n]*, )NULL\)',
                  r'\g<1>0)', text)


def native_buffers(name, text):
    """Keep host bases at pointer width while preserving DS byte counts and strides."""
    if not name.startswith('src/'):
        return text
    text = re.sub(r'\(void \*\)\(\(\(u32\)(\w+->\w+) \+ 31\) / 32 \* 32\)', r'ALIGN_PTR(\1, 32)', text)
    return re.sub(r'\bu32 (\w+) = \(u32\)(heap|sCommServerClient->unk_14E8|party|param0->unk_24);',
                  r'uPtr \1 = (uPtr)\2;', text)


def platform_source(name, text):
    text = native_buffers(name, text)
    text = callback_types(name, text)
    text = integer_arguments(name, menu_values(name, text))
    if name.startswith('src/') and name.endswith('.c'):
        # A forward declaration must have the same linkage as its local array definition.
        local = set(re.findall(r'^static [^\n;=]*?\b(\w+)\[\]', text, re.M))
        if local:
            def declare(match):
                return ('static ' if match[1] in local else '') + match[0]
            text = re.sub(r'^(?!static )\w[^\n;=]*?\b(\w+)\[\][^\n;=]*;$', declare, text, flags=re.M)
    if name.startswith('sdk/NitroDWC-') and name.endswith(('/nonport.h', '/nonport.c', '/ghttpCommon.c')):
        # Windows hosts still build the Nitro GameSpy implementation.
        text = text.replace('defined(_WIN32)', 'defined(GSI_WIN32)').replace('#ifdef WIN32', '#ifdef GSI_WIN32')
    return text


def guard_legacy_functions(text, ranges):
    """Guard complete SDK function groups that desktop Windows does not link."""
    if not ranges:
        return text

    def body(name):
        function = re.compile(r'^([ \t]*)(?:\w+[ \t*]+)+' + re.escape(name)
                              + r'\s*\([^;{]*\)\s*\{.*?^\1}\n', re.M | re.S)
        matches = list(function.finditer(text))
        if len(matches) != 1:
            raise ValueError(f'Expected one SDK definition of {name}, found {len(matches)}')
        return matches[0]

    cursor, chunks = 0, []
    for first, last in ranges:
        start, end = body(first).start(), body(last).end()
        if not cursor <= start < end:
            raise ValueError('Overlapping SDK function groups: ' + first)
        chunks.extend([text[cursor:start], '/* The Silicon launcher dead-strips this legacy middleware path. */\n',
                       '#if !defined(_WIN32)\n', text[start:end], '#endif\n'])
        cursor = end
    return ''.join([*chunks, text[cursor:]])


def original_images(game):
    tracked = set(git(game, 'ls-files', '-z').rstrip('\0').split('\0'))
    return image_manifest(game / 'platinum.us/main.lsf.in', tracked)


def prepare(game, ntr, ds_build, output, readelf, middleware_root=None):
    middleware_root = middleware_root or port.parents[1] / 'upstream/pokeheartgold'
    rom, actual = verify_cartridge(game, ds_build)
    commands = json.loads((ds_build / 'compile_commands.json').read_text())
    rows = [row for row in commands
            if Path(row['output']).parent == Path('main.nef.p') and row['file'].endswith('.c')]
    if not rows:
        raise ValueError('No original ARM9 C compilation commands')
    first_source = (Path(rows[0]['directory']) / rows[0]['file']).resolve()
    checkout = Path(git(first_source.parent, 'rev-parse', '--show-toplevel'))
    wraps = wrap_checkouts(game, checkout)

    opts = preprocessor_options(rows[0])
    if any(preprocessor_options(row) != opts or Path(row['directory']).resolve() != ds_build for row in rows):
        raise ValueError('Platinum ARM9 C compiler environments differ')

    images = list(original_images(game).values())
    members = [member for image in images for member in image['objects'] if member.endswith('.c')]
    compiled = [str((ds_build / row['file']).resolve().relative_to(checkout)) for row in rows]
    if len(members) != len(set(members)) or sorted(members) != sorted(compiled):
        raise ValueError('Matching DS compile commands and pinned ARM9 image ownership disagree')

    compiled_symbols = subprocess.check_output([readelf, '--symbols', '--wide', ds_build / 'main.nef'], text=True)
    for name in ('qr2_initA', 'qr2_initW', 'qr2_register_keyW'):
        if re.search(rf'\s{name}\s*$', compiled_symbols, re.M):
            raise ValueError(f'Original link now requires unported GameSpy export {name}')
    symbols = OVERLAY_ID.findall(compiled_symbols)
    ids = {name: int(value, 16) for value, name in symbols}
    overlay_ids = {image['name']: image['id'] for image in images if image['kind'] == 'Overlay'}
    if len(ids) != len(symbols) or ids != overlay_ids:
        raise ValueError('Pinned overlay assignments differ from the matching DS link')
    counts = overlay_initializers(rom, game, ds_build, ids, images)
    plan = {'overlay-initializers.json': json.dumps(counts, indent=2) + '\n'}
    ai_owners = image_owners(images).get('trainer_ai_script.o')
    if ai_owners != ['trainer_ai']:
        raise ValueError('Original trainer AI image ownership changed')
    plan['trainer_ai_script.c'], ai_size, ai_digest = trainer_ai_data(game, ds_build, readelf)

    includes, defines = [], []
    for opt in opts:
        if opt.startswith('-D'):
            definition = opt[2:]
            if definition not in DS_DEFINES:
                defines.append(definition)
            continue
        path = (ds_build / opt[2:]).resolve()
        if path == ds_build / 'main.nef.p':
            continue
        if not path.is_relative_to(ds_build):
            relative = path.relative_to(checkout)
            if relative.parts[:1] == ('subprojects',):
                if relative.parts[1] not in wraps:
                    raise ValueError(f'Unpinned native header lookup: {path}')
                if relative.parts[1].startswith('NitroSDK-'):
                    # The only generated NitroSDK header used by the native
                    # build is provided from our fork's fixed-point CSV.
                    continue
            else:
                path = game / relative
        elif path.is_relative_to(ds_build / 'subprojects'):
            continue
        includes.append(path)

    catalogue = Path(__file__).with_name('sources.json')
    files = {}
    adaptations = load_catalogue(catalogue)

    def prepare_source(name, text):
        guarded = guard_legacy_functions(text, adaptations[name].get('exclude_windows', ()))
        return platform_source(name, guarded)

    for name, record in adaptations.items():
        if name.startswith('sdk/'):
            _, wrap, relative = name.split('/', 2)
            source = wraps[wrap] / relative
        elif name.startswith('libntr/'):
            source = ntr / name.removeprefix('libntr/')
        else:
            source = game / name
        adapted = 'adapted/' + name
        plan[adapted] = apply_patch_record(name, source.read_text(), record, prepare_source)
        files[source] = output / adapted
    overlay = clang_overlay(files, global_names=True)
    plan['vfs.json'] = json.dumps(overlay, indent=2) + '\n'

    overlay_header = ['#pragma once', *overlay_definitions(ids, 'PLATINUM')]
    # Let the shared PCH invalidate native objects if any source adaptation changes.
    overlay_header.append(f'/* Native source catalogue SHA-256 {digest(json.dumps(adaptations, sort_keys=True))} */')
    plan['overlay_ids.h'] = '\n'.join(overlay_header) + '\n'

    cmake = [f'set(platinum_ds_nitro_sdk {cmake_quote(wraps["NitroSDK-4.2.30001"])})',
             *cmake_overlay_index('platinum', overlay_ids),
             *cmake_set('platinum_compile_includes', includes),
             *cmake_set('platinum_compile_definitions', defines),
             *wireless_members(game, ds_build, middleware_root, commands)]
    middleware, middleware_inventory = source_libraries(commands, images, ds_build, checkout, game, wraps)
    cmake.extend(middleware)
    built_images = []
    for image in images:
        sources = [game / member for member in image['objects'] if member.endswith('.c')]
        if image['name'] == ai_owners[0]:
            sources.append(output / 'trainer_ai_script.c')
        if sources:
            name = image['name']
            built_images.append(name)
            cmake.extend([f'platinum_image({name}', *(cmake_quote(path) for path in sources), ')'])
    plan['sources.cmake'] = '\n'.join(cmake) + '\n'
    plan['compile-inventory.json'] = json.dumps({
        'revision': git(game, 'rev-parse', 'HEAD'), 'ds_rom_sha1': actual, 'c_members': len(members),
        'trainer_ai_data': {'bytes': ai_size, 'sha256': ai_digest},
        'image_archives': built_images, 'overlays': ids, 'images': images,
        'source_libraries': middleware_inventory,
    }, indent=2) + '\n'
    publish_sources(output, plan)


def report_model(game, build):
    """Keep original DS objects distinct from separately linked SDK libraries."""
    evidence = json.loads((build / 'native-game/plan/compile-inventory.json').read_text())
    images = original_images(game)
    if evidence['revision'] != git(game, 'rev-parse', 'HEAD') or evidence['images'] != list(images.values()):
        raise ValueError('Platinum image membership changed since configuration')
    members = {}
    for image in images.values():
        # overlay_initializers verified the zero-filled DS slots against the cartridge.
        empty = not image['objects'] and not image['libraries'] and image['kind'] == 'Overlay'
        image['original_membership'] = dict(verified_empty=empty,
            classification='verified empty overlay' if empty else 'original objects' if image['objects'] else 'library only')
        for obj in image['objects']:
            if obj == 'trainer_ai_script.o':
                members[obj] = dict(object=obj, kind='assembly', status='available',
                                    native_source=str(build / 'native-game/plan/trainer_ai_script.c'))
            else:
                members[obj] = dict(object=obj, source=obj, kind='C', status='available')
    return dict(source_root=str(game), images=images, members=members)


def image_report():
    sys.path.insert(0, str(port.parent / 'common/overlays'))
    from native_overlay_link import run_image_report
    run_image_report('platinum', 'platinum.us/main.lsf.in', report_model, ('main', 'ITCM', 'DTCM'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('game', 'libntr', 'ds-build', 'output', 'readelf'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--middleware', type=Path)
    args = parser.parse_args()
    prepare(args.game.resolve(), args.libntr.resolve(), args.ds_build.resolve(),
            args.output.resolve(), args.readelf, args.middleware)


if __name__ == '__main__':
    from source_rules import dispatch
    dispatch('prepare', prepare=main, native_graph_report=image_report)
