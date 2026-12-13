"""Regression checks for original ARM7 image closure and native menu addresses."""
import argparse
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--build', type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    game = root / 'upstream/pokeheartgold'
    spec = importlib.util.spec_from_file_location('native_sources', root / 'cmake/native_sources.py')
    native = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(native)

    image = args.build / 'wl-arm7-guest32'
    frontend = json.loads((image / 'evidence.json').read_text())
    assert frontend['members'] == frontend['passed'] == 85
    assert not frontend['provider_admitted']
    assert sum(len(r['veneers']) for r in frontend['results']) == 58
    for member in frontend['results']:
        source = game / 'sub/lib/src' / member['member']
        assert hashlib.sha256(source.read_bytes()).hexdigest() == member['sha256']
        if member['veneers']:
            generated = (image / 'generated' / source.name).read_text()
            for veneer in member['veneers']:
                assert '#define ' + veneer['veneer'] not in generated
                assert veneer['signature'] + ';' in generated
    layouts = json.loads((image / 'arm32-layouts.json').read_text())
    assert layouts['OSContext']['size'] == 72
    assert layouts['_OSThread']['size'] == 164
    assert layouts['_OSThread']['fields']['state'] == 72
    assert layouts['_OSThread']['fields']['stackTop'] == 116
    assert layouts['WmspWork']['size'] == 5520
    evidence = json.loads((image / 'image-evidence.json').read_text())
    assert evidence['original_definitions'] == 535
    assert not evidence['missing_data']
    assert not evidence['provider_admitted'] and not evidence['runtime_verified']
    for source, digest in evidence['assembly_sources'].items():
        assert hashlib.sha256((game / source).read_bytes()).hexdigest() == digest
    codes = {f['name']: f for f in json.loads((image / 'catalog.json').read_text())['codes']}
    addresses = {f['address'] for f in codes.values()}
    assert len(addresses) == len(codes) and 0 not in addresses
    for section in evidence['sections']:
        for relocation in section['relocations']:
            target = codes.get(relocation['expression'])
            if target:
                assert target['definition'] and target['address_taken']
                assert relocation['value'] == target['address']
    gate = subprocess.run([sys.executable, '-B', str(root / 'cmake/wl_arm7_guest32.py'), "--task", 'wl_arm7_image',
                           '--check-closure', str(image / 'image-evidence.json')], capture_output=True, text=True)
    assert gate.returncode == 1 and 'closure BLOCKED' in gate.stdout
    # The actual object closure must not be confused with operational readiness.
    assert any('OS_CreateThread' in s for s in evidence['unresolved_imports'])
    assert not any('_address_' in s for s in evidence['unresolved_imports'])
    header = subprocess.check_output(['file', str(image / 'wireless.o')], text=True)
    assert 'arm64' in header

    relative = 'src/application/main_menu/mystery_gift_app.c'
    original = (game / relative).read_text()
    adapted = native.adapt(relative, original, game)
    begin = adapted.index('static const MysteryGiftMenuFunc HG_MysteryGiftActions[]')
    end = adapted.index('static void MysteryGiftApp_CreateListMenu(', begin)
    helpers = adapted[begin:end]
    actions = re.findall(r'^    (MysteryGiftApp_\w+),$', helpers, re.M)
    assert len(actions) == 16
    assert '(int)items[i].func' not in adapted
    assert '(MysteryGiftMenuFunc)input' not in adapted
    fixture = ('#include <stdint.h>\n#include <stddef.h>\n#include <assert.h>\n'
               'typedef uint32_t u32; typedef struct {int result;} OverlayManager;\n'
               'typedef int (*MysteryGiftMenuFunc)(OverlayManager *);\n')
    for i, action in enumerate(actions, 1):
        fixture += f'static int {action}(OverlayManager *p) {{return p->result + {i};}}\n'
    fixture += helpers
    fixture += '''
int main(void) {
    OverlayManager manager = {100};
    assert(HG_MysteryGiftActionId(NULL) == 0);
    assert(HG_MysteryGiftAction(0) == NULL);
    for (u32 i = 1; i < sizeof(HG_MysteryGiftActions)/sizeof(HG_MysteryGiftActions[0]); ++i) {
        MysteryGiftMenuFunc action = HG_MysteryGiftAction(i);
        assert((uintptr_t)action > UINT32_MAX);
        assert(HG_MysteryGiftActionId(action) == i);
        assert(action(&manager) == 100 + (int)i);
    }
}
'''
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / 'menu.c'
        binary = Path(directory) / 'menu'
        source.write_text(fixture)
        subprocess.run(['clang', '-O2', '-Werror', '-fsanitize=address,undefined',
                        str(source), '-o', str(binary)], check=True)
        subprocess.run([str(binary)], check=True)

    relative = 'src/application/main_menu/mystery_gift_beacon.c'
    adapted = native.adapt(relative, (game / relative).read_text(), game)
    assert '((u32)memory + 31)' not in adapted
    assert '((uintptr_t)memory + 31) & ~(uintptr_t)31' in adapted
    assert 'sizeof(MysteryGiftBeaconWork) + (0x16A0 - 0x1180)' in adapted
    # Allocation retains its owning pointer; teardown frees that pointer rather
    # than the adjusted work pointer. No global ListMenu ABI change is needed.
    assert 'sMysteryGiftLinkState.linkWork = linkWork;' in original
    assert 'Heap_Free(sMysteryGiftLinkState.linkWork);' in original
    print('PASS: 85 original ARM32 members, 535 lowered definitions, original data/function tables')
    print('PASS: full-width dispatch for all 16 Mystery Gift menu actions')
    print('ARM7 provider remains unadmitted; original OS service closure is incomplete')


if __name__ == '__main__':
    main()
