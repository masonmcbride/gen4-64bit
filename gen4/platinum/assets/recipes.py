"""Export only the commands and dependency order from the pinned Meson data project."""
import json
import pickle
import shlex
import subprocess
import sys
from collections import defaultdict
from pathlib import Path


def export(build, source, meson, destination):
    """Refresh the checked-in recipe list when changing the upstream revision."""
    sys.path.insert(0, str(meson))
    def ninja(*args):
        return subprocess.check_output(['ninja', '-C', build, '-t', *args], text=True)
    wanted = set(ninja('commands', 'resources').splitlines())
    commands = {e['output']: e['command'] for e in json.loads(ninja('compdb', 'CUSTOM_COMMAND', 'CUSTOM_COMMAND_DEP'))
                if e['command'] in wanted}
    owners, deps = {}, {}
    for line in (build / 'build.ninja').read_text().splitlines():
        if not line.startswith('build ') or ': CUSTOM_COMMAND' not in line:
            continue
        outputs, inputs = line[6:].split(': ', 1)
        outputs = outputs.split()
        if outputs[0] in commands:
            for name in outputs:
                owners[name] = outputs[0]
            deps[outputs[0]] = inputs.split()[1:]
    levels = {}
    def level(name):
        if name not in levels:
            levels[name] = 1 + max((level(owners[d]) for d in deps[name] if d in owners), default=-1)
        return levels[name]
    layers = defaultdict(list)
    for name, command in commands.items():
        if name == 'resources':
            continue
        args = shlex.split(command)
        env = {}
        if '--internal' in args:
            if '--unpickle' in args:
                # Meson serializes particularly long argument lists as local build rules.
                rule = (build / 'meson-private' / Path(args[-1]).name)
                job = pickle.loads(rule.read_bytes())
                args = job.cmd_args
                env = job.env.get_env({})
                env.pop('PYTHONPATH', None)
                if set(env) - {'SPECIES', 'TRAINER_CLASSES'}:
                    raise ValueError('Unexpected environment in resource plan')
                # Regenerate these lists from the enum sources at build time.
                env = list(env)
            elif '--capture' in args:
                args = ['mkdir', name]
            elif 'copy' in args:
                args = ['cp', args[-2], name]
            else:
                raise ValueError(command)
        if args[0] == 'env':
            assert args[1].startswith('PYTHONPATH=')
            args = args[2:]
        def local(arg):
            if arg.endswith('/llvm-objcopy'):
                return 'llvm-objcopy'
            return arg.replace(str(source), '../platinum-source').replace('../' + source.name + '/', '../platinum-source/').replace(str(build) + '/', '').replace(str(build), '.')
        args = [local(a) for a in args]
        if args[0].endswith('/compile-data.sh'):
            sdk = args.index('../platinum-source/subprojects/NitroSDK-4.2.30001/include')
            args[sdk:sdk+1] = ['../platinum-source/libntr/include', '-DSDK_DATA_ONLY']
        if Path(args[0]).name in ('cp', 'llvm-objcopy'):
            args[0] = Path(args[0]).name
        layers[level(name)].append([args, env] if env else [args])
    # The generators are normally prerequisites of the tool compilation edges.
    headers = [job for job in layers[0] if job[0][0].endswith('/metang.py')]
    layers[0] = [job for job in layers[0] if not job[0][0].endswith('/metang.py')]
    plan = [headers] + [layers[i] for i in range(max(layers) + 1)]
    directories = {str(Path(path).parent) for path in owners}
    directories.update(str(Path(arg).parent) for layer in plan for job in layer for arg in job[0]
                       if arg.startswith('res/') and '/' in arg)
    data = json.dumps(dict(layers=plan, directories=sorted(directories)), separators=(',', ':')).encode()
    if str(build.parents[3]).encode() in data:
        raise ValueError('Non-relocatable resource command')
    destination.write_bytes(data.replace(b']],[[', b']],\n[[') + b'\n')
    print(len(commands), 'resource commands in', len(plan), 'layers')


if __name__ == '__main__':
    export(*(Path(arg).absolute() for arg in sys.argv[1:]))
