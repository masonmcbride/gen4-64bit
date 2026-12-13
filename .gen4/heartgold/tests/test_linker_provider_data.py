"""Compile recovered original data providers and independently check their bytes and relocations."""
import argparse
from pathlib import Path
import subprocess
import sys
from provider_software_execution import compile_step
from image import incremental_snapshot_tools as snapshot_tools

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--game', type=Path, required=True)
parser.add_argument('--build', type=Path, required=True)
parser.add_argument('--compiler', required=True)
args = parser.parse_args()
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'cmake'))
import native_data_ir as assembly
from native_data_ir import data_layouts_contracts as contracts

work = args.build / 'linker-provider-data-test'
work.mkdir(parents=True, exist_ok=True)
tools = snapshot_tools([args.compiler])
count = 0
for member, contract in contracts().items():
    if not contract.get('native_output_sha256'):
        continue
    source = work / (Path(member).stem + '.S')
    obj = source.with_suffix('.o')
    text = assembly.assembly_data_emit(args.game, member)
    if not source.exists() or source.read_text() != text:
        source.write_text(text)
    result = compile_step([args.compiler, '-arch', 'arm64', '-c', str(source), '-o', str(obj)], tools)
    if result.returncode:
        raise RuntimeError(result.stderr)
    assembly.assembly_data_validate_object(obj, assembly.assembly_data_recipe(args.game, member))
    count += 1
if not count:
    raise ValueError('No recovered provider contracts were validated')
print(f'Validated {count} native provider objects, including symbol offsets and relocations')
