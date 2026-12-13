"""Resolve local game files without replacing an existing save."""
import os
from pathlib import Path

from dependencies import ROOT


RUNTIME_FILES = {
    'CARTRIDGE': 'source-cartridge.nds',
    'SAVE': 'source-cartridge.nds.sav',
    'FIRMWARE': 'firmware.bin',
    'RADIO_STATION': 'distributions/beacons',
    'LOCAL_AUTH_CONFIG': 'casesignal-plaza-auth.json',
}


def game_data(game):
    return ROOT / 'games/.data' / game


def runtime_paths(game, cartridge):
    if directory := os.environ.get('GEN4_RUNTIME_DIR'):
        directories = [Path(directory).resolve()]
    else:
        directories = [game_data(game), ROOT / 'data' / game, ROOT / 'local-runtime' / game]
        if game != 'soulsilver':
            directories.append(ROOT / f'{game}-silicon/local-runtime')
    paths = {}
    for variable, filename in RUNTIME_FILES.items():
        default = directories[0] / filename
        if variable == 'CARTRIDGE' and cartridge is not None and cartridge.is_file():
            default = cartridge
        paths[variable] = next((directory / filename for directory in directories
                               if (directory / filename).exists()), default)
    return paths
