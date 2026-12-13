"""Materialize shared native fixtures once; publish their complete read set."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import time
import subprocess
import re
import tempfile
import shutil

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'cmake'))
from profile_build import test_proofs_measure as measure
SUITES=('test_native_sources','test_shared_provider_native','test_dwc_common_native',
        'test_native_abi','test_dwc_backup_native','test_dwc_ac_contract',
        'test_dwc_native_extents','test_spin_trade_data','test_coordinated_sources',
        'test_vs_recorder_data','test_native_image_graph','test_mb_native',
        'test_semantic_slots','test_guest32_varargs','test_guest32_extra_roots',
        'test_guest32_call_results','test_native_follow_data','test_main_menu_storage',
        'test_system_card_native','test_dwc_socket_storage','test_native_link_evidence',
        'test_native_provider_registry','test_native_dynamic_closure','test_lobby_tree_native',
        'test_sprite_registration','test_native_data_ir','test_guest32_rules',
        'test_guest32_shared','test_guest32_dwc_rules','test_provider_experiments')
PRODUCERS=('test_guest32_admission',)


def publish(path,data):
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as stream:
        temporary=Path(stream.name)
        stream.write(data.encode())
    try:os.replace(temporary,path)
    finally:temporary.unlink(missing_ok=True)


def network_fixtures(build,out):
    source=build/'native-overlays/guest32-admission'
    bundle=dict(plans={},images={})
    for path in source.glob('*/plan.json'):
        plan=json.loads(path.read_text())
        bundle['plans'][path.parent.name]=plan['original_assembly_globals']
    for ident in (39,90,91,92,93):
        directory=source/f'OVY_{ident}'
        coverage=json.loads((directory/'coverage.json').read_text())
        image=json.loads((directory/'image.json').read_text())
        shared=json.loads((directory/'shared.json').read_text())
        target=out/'network-data'/f'OVY_{ident}'
        for row in coverage['members']:
            if row['kind']!='assembly':continue
            destination=target/row['object'];destination.mkdir(parents=True,exist_ok=True)
            for name in ('native.o','data.c'):shutil.copyfile(directory/row['object']/name,destination/name)
        bundle['images'][str(ident)]=dict(directory=str(target),
            coverage=dict(summary=coverage['summary'],members=[
                {k:r[k] for k in ('object','source','kind')} for r in coverage['members']]),
            image=dict(static_end=image['static_end'],codes=[{k:f[k] for k in ('name','address')} for f in image['codes']],
                **{k:image[k] for k in ('original_assembly_globals','assembly_globals','c_globals')}),
            shared_globals=shared['globals'])
    publish(out/'network-fixtures.json',json.dumps(bundle,separators=(',',':'))+'\n')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--build',type=Path,required=True)
    a=p.parse_args();build=a.build.resolve();out=build/'test-state';out.mkdir(exist_ok=True)
    context={k:os.environ.get(k) for k in ('SDKROOT','PATH','MACOSX_DEPLOYMENT_TARGET',
        'CPATH','C_INCLUDE_PATH','CPLUS_INCLUDE_PATH','LIBRARY_PATH')}
    snapshot=out/'inputs.json'
    try:
        previous=json.loads(snapshot.read_text())
        observed={p:measure(Path(p),old) for p,old in previous['inputs'].items()}
        if (previous['context']==context and (out/'ready.json').is_file() and
                all(observed[p]['sha256']==old['sha256'] for p,old in previous['inputs'].items())):
            # CMake republishes compile_commands even when its bytes match.
            # Accept the new metadata without regenerating any test fixtures.
            (out/'ready.json').touch()
            print('Shared test state: current compiled fixtures reused')
            return
    except (FileNotFoundError,ValueError,KeyError):
        pass
    os.environ['HEARTGOLD_TEST_BINARY_DIR']=str(build)
    os.environ['HEARTGOLD_TEST_STATE']='prepare'
    definitions=json.loads(subprocess.check_output(['ctest','--test-dir',str(build),'--show-only=json-v1'],text=True))['tests']
    selected={}
    for test in definitions:
        for name in (*SUITES,*PRODUCERS):
            if any(str(arg).endswith('/'+name+'.py') or arg==name+'.py' for arg in test['command']):selected[name]=test['command']
    if set(selected)!=set(SUITES+PRODUCERS):raise RuntimeError('Missing configured fixture test commands')
    started=time.perf_counter()
    def prepare(name):
        result=subprocess.run(selected[name],cwd=build,capture_output=True,text=True)
        log=result.stdout+result.stderr
        (out/(name+'.log')).write_text(log)
        if result.returncode:raise RuntimeError(name+' preparation failed:\n'+log[-16000:])
        return sum(map(int,re.findall(r'Ran (\d+) tests?',log)))
    for name in PRODUCERS:prepare(name)
    network_fixtures(build,out)
    # Independent suites share a bounded compiler budget during preparation.
    with ThreadPoolExecutor(max_workers=4) as pool:checks=sum(pool.map(prepare,SUITES))
    census=json.loads((build/'provider-experiments/census.json').read_text())
    publish(out/'provider-census.json',json.dumps(dict(
        inventory_sha256=census['inventory_sha256'],counts=census['counts'],
        members=[{k:row.get(k) for k in ('source','sha256','frontend','compiled')} for row in census['members']]),
        separators=(',',':'))+'\n')
    dependencies={build/'compile_commands.json',build/'CMakeCache.txt',ROOT/'CMakeLists.txt'}
    commands=[];outputs={out/'network-fixtures.json',out/'provider-census.json'}
    for receipt in (build/'provider-experiments').rglob('*.receipt.json'):
        record=json.loads(receipt.read_text())
        dependencies.update(Path(p) for p in record['inputs'] if not Path(p).is_relative_to(build/'provider-experiments'))
        outputs.update(Path(p) for p in record['outputs'])
    outputs.update(p for p in (out/'network-data').rglob('*') if p.is_file())
    for manifest in out.glob('*/[0-9]*/commands.json'):
        if not any(manifest.parent.parent.name.startswith(name+'.') for name in SUITES):continue
        rows=json.loads(manifest.read_text());commands.extend(rows)
        for row in rows:
            for receipt in Path(row['artifact']).parent.glob('*.receipt.json'):
                record=json.loads(receipt.read_text())
                dependencies.update(Path(p) for p in record['inputs'] if not Path(p).is_relative_to(out))
                outputs.update(Path(p) for p in record['outputs'])
    dependencies.update((ROOT/'tests').glob('*.py'))
    dependencies.update(p for p in (ROOT/'tests').iterdir() if p.suffix in ('.c','.cpp','.h','.mm'))
    dependencies.update(p for p in (ROOT/'tests/fixtures').rglob('*') if p.is_file())
    dependencies.update((ROOT/'cmake').rglob('*.py'))
    dependencies.update((ROOT/'compiler/guest32').glob('*.py'))
    dependencies.update((ROOT/'cmake/data').glob('*.json'))
    codegen=build/'guest32-compiler/codegen-inputs.json'
    if codegen.exists():
        dependencies.add(codegen)
        dependencies.add(build/'guest32-compiler/guest32-codegen')
        dependencies.update(Path(p) for p in json.loads(codegen.read_text())['libraries'])
    ready=dict(suites=SUITES,checks=checks,
               artifacts=sorted({r['artifact'] for r in commands}))
    publish(out/'ready.json',json.dumps(ready,separators=(',',':'))+'\n')
    def escape(path):
        return str(path).replace('\\','\\\\').replace(' ','\\ ').replace('#','\\#').replace('$','$$')
    (out/'state.d').write_text(escape(out/'ready.json')+': '+' '.join(escape(p) for p in sorted(dependencies))+'\n')
    publish(snapshot,json.dumps(dict(context=context,
        inputs={str(p):measure(p) for p in sorted(dependencies|outputs)}),separators=(',',':'))+'\n')
    print(f'Shared test state: {len(ready["artifacts"])} compiled fixtures; {checks} preparation checks; {time.perf_counter()-started:.2f}s')


if __name__=='__main__':main()
