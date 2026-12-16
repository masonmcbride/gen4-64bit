#!/usr/bin/env -S uv run --managed-python --python 3.12.12 python -B
"""Content-checked command reuse and atomic publication for native and guest jobs."""
from bisect import bisect_left, bisect_right
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import lru_cache
import ctypes
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import threading


def file_identity(path):
    state = Path(path).stat()
    return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_ctime_ns


def file_sha256(path):
    """Hash current bytes without consulting a compiler snapshot or loading a whole image."""
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def replace_if_changed(pending, path):
    """Consume a staged file, keeping the destination when the contents match."""
    if path.is_file() and file_sha256(path) == file_sha256(pending):
        pending.unlink()
    else:
        pending.replace(path)


def write_if_changed(path, data):
    """Atomically publish UTF-8 text or binary data, keeping unchanged timestamps."""
    path = Path(path)
    if isinstance(data, str):
        data = data.encode('utf-8')
    if path.is_file() and path.read_bytes() == data:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = tempfile.NamedTemporaryFile(mode='wb', dir=path.parent,
                                          prefix=path.name + '.', suffix='.pending', delete=False)
    temporary = Path(pending.name)
    try:
        with pending:
            pending.write(data)
        if path.exists():
            temporary.chmod(path.stat().st_mode & 0o777)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def path_parser(description, *required, optional=()):
    """Start a compiler command with its required and optional filesystem paths."""
    import argparse
    parser = argparse.ArgumentParser(description=description)
    for name in (*required, *optional):
        parser.add_argument('--' + name, type=Path, required=name in required)
    return parser


_published_path = None
_published_inputs = {}
_published_lock = threading.Lock()

def digest(path):
    # A prepared test epoch can lend verified file facts to every consumer.
    # Changed filesystem identity always falls back to reading current bytes.
    global _published_path, _published_inputs
    published = os.environ.get('GEN4_INPUT_SNAPSHOT') or os.environ.get('HEARTGOLD_INPUT_SNAPSHOT')
    if published:
        with _published_lock:
            if published!=_published_path:
                try:_published_inputs=json.loads(Path(published).read_text())['inputs']
                except FileNotFoundError:_published_inputs={}
                _published_path=published
        previous=_published_inputs.get(os.path.abspath(path))
        if previous is not None and tuple(previous['identity'])==file_identity(path):
            return previous['sha256']
    return file_sha256(path)


# Standalone clients can issue many commands without a batch tool snapshot.
# Share compiler bytes within this process, re-reading after any filesystem
# identity change. Source/header/output hashes retain their existing checks.
_compiler_digests = {}
_compiler_digest_lock = threading.Lock()

def observe_file(path, read, kind):
    identity = file_identity(path)
    value = read(path)
    if file_identity(path) != identity:
        raise ValueError(f'{kind} changed while reading: {path}')
    return identity, value


def compiler_digest(path):
    key=str(path)
    with _compiler_digest_lock:
        before=file_identity(path)
        previous=_compiler_digests.get(key)
        if previous is not None and previous[0]==before:
            return previous[1]
        sha=digest(path)
        if file_identity(path)!=before:
            raise ValueError('compiler changed while reading: '+key)
        if len(_compiler_digests)>=128:_compiler_digests.clear()
        _compiler_digests[key]=(before,sha)
        return sha

def snapshot_tools(paths, *, epoch=None):
    if epoch is not None:
        result=epoch.fork()
        for path in paths:result.fingerprint(path)
        return result
    return {str(path): observe_file(str(path), digest, 'compiler') for path in paths}


class InputEpoch(dict):
    """Immutable input view for a transactional compiler batch.

    Clients must call verify_tools(epoch) before accepting the batch. Repeated
    readers share hashes and resolutions across consumer scopes. Content is
    verified on first acceptance; subsequent checks reuse that proof only while
    full filesystem identity matches. Symlink destinations are rechecked.
    Ordinary dictionary snapshots retain immediate per-command validation.
    """
    def __init__(self, shared=None):
        super().__init__()
        self.paths = {}
        self._observations = {} if shared is None else shared._observations
        self._resolutions = {} if shared is None else shared._resolutions
        self._verified = {} if shared is None else shared._verified
        self._locks = {} if shared is None else shared._locks
        self._locks_guard = threading.Lock() if shared is None else shared._locks_guard

    def fork(self):
        """A consumer's own read set, backed by this transaction's shared facts."""
        return InputEpoch(shared=self)

    def _lock(self, operation, key):
        with self._locks_guard:
            slot=(operation,key)
            lock=self._locks.get(slot)
            if lock is None:
                lock=self._locks[slot]=threading.Lock()
            return lock

    def _observe(self, path, operation, read, local, shared):
        key = str(path)
        previous = local.get(key)
        if previous is not None:
            return previous[1]
        with self._lock(operation, key):
            observed = shared.get(key) or observe_file(key, read, operation)
            if shared.setdefault(key, observed) != observed or local.setdefault(key, observed) != observed:
                raise ValueError(f'{operation} changed between compiler workers: {key}')
            return observed[1]

    def fingerprint(self, path):
        return self._observe(path, 'hash', digest, self, self._observations)

    def fingerprints(self, paths):
        return {str(path): self.fingerprint(path) for path in paths}

    def resolve(self, path):
        return self._observe(path, 'path', lambda key: Path(key).resolve(), self.paths, self._resolutions)

    def verify_paths(self):
        for path, (identity, resolved) in self.paths.items():
            if file_identity(path) != identity or Path(path).resolve() != resolved:
                raise ValueError('input path changed during image compilation: '+path)

    def verify_fingerprints(self,kind):
        for path,observed in self.items():
            identity,sha=observed
            with self._lock('hash',path):
                if file_identity(path)!=identity:
                    raise ValueError(kind+' changed during image compilation: '+path)
                # First acceptance validates content. Later consumers borrow
                # that proof only while inode/device/size/mtime/ctime all match.
                if self._verified.get(path)!=observed:
                    if digest(path)!=sha or file_identity(path)!=identity:
                        raise ValueError(kind+' changed during image compilation: '+path)
                    self._verified[path]=observed
                if self._observations.setdefault(path,observed)!=observed:
                    raise ValueError(kind+' changed between input scopes: '+path)


def verify_tools(tools, kind='compiler'):
    if isinstance(tools, InputEpoch):
        tools.verify_paths()
        tools.verify_fingerprints(kind)
        return
    for path,(identity,sha) in tools.items():
        if file_identity(path)!=identity or digest(path)!=sha or file_identity(path)!=identity:
            raise ValueError(kind+' changed during image compilation: '+path)


def depfile_escape(path):
    """Quote one literal path for the Make-style depfiles read by CMake and Ninja."""
    return (str(path).replace('\\', '\\\\').replace('$', '$$').replace('#', '\\#')
            .replace(' ', '\\ ').replace('\t', '\\\t').replace(':', '\\:'))


def dependency_rule(target, inputs):
    return depfile_escape(target) + ': ' + ' '.join(map(depfile_escape, inputs)) + '\n'


def dependency_parts(text):
    """Split the raw rule without mistaking an escaped colon or drive for the target."""
    target, separator, body = text.partition(':')
    if not separator:
        raise ValueError('compiler depfile lacks a target separator')
    if target.endswith('\\') or (body and not body[0].isspace()):
        separator = re.search(r'(?<!\\)(?:\\\\)*:(?=[ \t\r\n]|\\\r?\n|$)', text)
        if separator:
            return text[:separator.end()-1], text[separator.end():]
        match = re.match(r'(?:[A-Za-z]:(?=[\\/]))?(?:\\.|[^:\\])*:', text)
        if not match:
            raise ValueError('compiler depfile lacks a target separator')
        return text[:match.end()-1], text[match.end():]
    return target, body


def dependency_paths(text):
    """Read Make prerequisites. Quotes are literal filename characters."""
    _, body = dependency_parts(text)
    if body.isascii() and '\\' not in body and '$' not in body:
        return body.split()
    words = re.findall(r'(?:\\[^\r\n]|[^\\ \t\r\n]|\\\Z)+', body)
    return [re.sub(r'\\([\\#:\t ])|\$(\$)', r'\1\2', word) for word in words]


def read_receipt(path, *mappings):
    """A damaged incremental cache entry is a miss. Never use this for required build inputs."""
    try:
        record = json.loads(path.read_bytes())
    except (FileNotFoundError, ValueError):
        return {}
    if isinstance(record, dict) and all(isinstance(record.get(key), dict) for key in mappings):
        return record
    return {}


class Pending:
    """One validated, declared command awaiting execution or batch submission."""
    def __init__(self, command, finish, directory=None):
        self.directory = directory
        self.command, self.finish = command, finish

    def execute(self, timeout=None):
        started = time.perf_counter()
        result = subprocess.run(self.command, capture_output=True, text=True,
                                cwd=self.directory, timeout=timeout)
        return self.finish(result, time.perf_counter()-started)


def prepare(command, outputs, inputs=(), depfile=None, virtual_files=None, tool_snapshot=None, input_snapshot=None,
            directory=None, frontend=None, prefix_inputs=(), pending_ir=None):
    """Cache only successful commands, validating outputs as well as inputs.

    A failed command never receives a receipt. Existing successful outputs are
    not enough to bypass changed source, headers, compiler or ABI contracts.
    """
    started = time.perf_counter()
    directory = Path.cwd() if directory is None else Path(directory).resolve()
    command = list(map(str, command))
    epoch = input_snapshot if isinstance(input_snapshot, InputEpoch) else None
    def input_digest(path):
        if tool_snapshot is not None and str(path)==command[0]:
            identity,sha=tool_snapshot
            if file_identity(path)!=identity:raise ValueError('compiler changed: '+str(path))
            return sha
        if epoch is not None:
            return epoch.fingerprint(path)
        if input_snapshot is not None:
            key=str(path);identity=file_identity(path)
            previous=input_snapshot.get(key)
            if previous is not None:
                if previous[0]!=identity:raise ValueError('input changed during image compilation: '+key)
                return previous[1]
            observed = observe_file(key, digest, 'input')
            if observed[0] != identity or input_snapshot.setdefault(key, observed) != observed:
                raise ValueError('input changed between compiler workers: ' + key)
            return observed[1]
        if str(path)==command[0]:
            return compiler_digest(path)
        return digest(path)
    environment = {key: os.environ.get(key) for key in (
        'SDKROOT', 'MACOSX_DEPLOYMENT_TARGET', 'CPATH', 'C_INCLUDE_PATH',
        'CPLUS_INCLUDE_PATH', 'LIBRARY_PATH')}
    outputs = list(map(Path, outputs))
    receipt = outputs[0].with_name(outputs[0].name+'.receipt.json')
    dependencies = [Path(command[0]), *map(Path, inputs)]
    resolve = epoch.resolve if epoch is not None else lambda path: Path(path).resolve()
    virtual = {str(resolve(k)): Path(v) for k, v in (virtual_files or {}).items()}

    def effective(paths):
        for path in paths:
            if virtual:
                path = virtual.get(str(resolve(path)), path)
            yield str(path)

    def input_paths():
        paths = dependencies.copy()
        if depfile:
            paths.extend(directory / name for name in dependency_paths(Path(depfile).read_text()))
        return set(effective(paths))

    previous = read_receipt(receipt, 'inputs', 'outputs', 'environment')
    identity = dict(command=command, environment=environment, directory=str(directory), frontend=frontend)

    def miss_reason():
        if not previous:
            return 'missing_receipt_or_ir'
        for name, value in identity.items():
            if previous.get(name) != value:
                return name
        if {str(p): digest(p) for p in outputs} != previous['outputs']:
            return 'ir_content'
        recorded = previous['inputs']
        if not set(prefix_inputs) <= recorded.keys():
            return 'prefix_inputs'
        # Clang keeps virtual names in depfiles. Reconstruct the exact input
        # set so plain ABI discovery cannot inherit a pooled compiler's tools.
        current = input_paths()
        if current != recorded.keys():
            return 'inputs'
        for path in current:
            if recorded[path] != input_digest(path):
                return 'inputs'

    def complete(result, record, seconds, validation, finished, resolution=0.0):
        result.cache_hit = reason is None
        result.miss_reason = reason
        result.dependencies = tuple(record.get('inputs', ()))
        result.environment_changes = {
            key: dict(previous=previous['environment'].get(key), current=value)
            for key, value in environment.items()
            if previous and previous['environment'].get(key) != value
        }
        result.execution_seconds = seconds
        result.validation_seconds = validation
        result.dependency_resolution_seconds = resolution
        result.wall_seconds = validation + seconds + time.perf_counter() - finished
        return result

    try:
        reason = miss_reason()
        if reason is None:
            result = subprocess.CompletedProcess(command, 0, previous['stdout'], previous['stderr'])
            finished = time.perf_counter()
            return complete(result, previous, 0.0, finished - started, finished)
    except (FileNotFoundError, KeyError):
        reason = 'missing_input'
    # A failed action must never authorize a partially overwritten output.
    receipt.unlink(missing_ok=True)
    before = {path: input_digest(path) for path in effective(dependencies)}
    validation = time.perf_counter() - started

    def finish(result, seconds):
        finished = time.perf_counter()
        if result.returncode:
            return complete(result, {}, seconds, validation, finished)
        if any(input_digest(path) != sha for path, sha in before.items()):
            raise ValueError('input changed during declared compilation')
        if pending_ir:
            replace_if_changed(pending_ir, outputs[0])
        paths = input_paths()
        resolution = time.perf_counter() - finished
        record = dict(identity, inputs={path: input_digest(path) for path in paths},
                      outputs={str(p): digest(p) for p in outputs},
                      stdout=result.stdout, stderr=result.stderr)
        write_if_changed(receipt, json.dumps(record, sort_keys=True) + '\n')
        return complete(result, record, seconds, validation, finished, resolution)

    return Pending(command, finish, directory)


def run_incremental(*args, **kwargs):
    result = prepare(*args, **kwargs)
    return result.execute() if isinstance(result, Pending) else result


def publish_dependencies(depfile, stamp, inputs):
    """Publish the complete dynamic read set for Ninja and the output barrier."""
    if depfile is None and stamp is None:
        return
    if depfile is None or stamp is None:
        raise ValueError('stamp and depfile must be supplied together')
    stamp, depfile = Path(stamp), Path(depfile)
    stamp.parent.mkdir(parents=True, exist_ok=True)
    write_if_changed(depfile, dependency_rule(stamp, sorted(map(str, inputs))))
    stamp.touch()


def source_batch(render):
    """Verify every input and output before publishing an SDK or game batch."""
    args = path_parser(__doc__, 'manifest', optional=('depfile', 'stamp')).parse_args()
    epoch = InputEpoch()
    manifest = epoch.resolve(args.manifest)
    depfile, stamp = args.depfile, args.stamp
    started = time.monotonic()
    spec = json.loads(manifest.read_text())
    root, binary = Path(spec['root']).resolve(), Path(spec['binary']).resolve()
    receipt = manifest.parent / 'receipt.json'
    jobs = spec['jobs']

    @lru_cache(maxsize=None)
    def resolve(value):
        return Path(value).resolve()

    checkouts = [root, *map(resolve, spec.get('input_roots', []))]
    destinations = [binary, *map(resolve, spec.get('output_roots', []))]
    sources = [epoch.resolve(job['input']) for job in jobs]
    outputs = [resolve(job['output']) for job in jobs]
    if len(set(outputs)) != len(outputs):
        raise ValueError('Native source outputs must have exactly one owner')
    for source, output in zip(sources, outputs):
        if not any(source.is_relative_to(path) for path in checkouts):
            raise ValueError(f'Source outside declared checkouts: {source}')
        if any(output.is_relative_to(path) for path in checkouts) or not any(
                output.is_relative_to(path) for path in destinations):
            raise ValueError('Native source output must belong to the binary directory')
    declared = {manifest, *map(epoch.resolve, spec['recipes'])}
    for job, source in zip(jobs, sources):
        declared.add(source)
        declared.update(epoch.resolve(p) for p in job.get('dependencies', []))
    previous = read_receipt(receipt, 'inputs', 'outputs')

    def matches(records):
        return all(Path(path).is_file() and file_sha256(epoch.resolve(path)) == sha
                   for path, sha in records.items())

    if (previous and set(previous['outputs']) == set(map(str, outputs))
            and set(map(str, declared)) <= previous['inputs'].keys()
            and matches(previous['inputs']) and matches(previous['outputs'])):
        epoch.verify_paths()
        publish_dependencies(depfile, stamp, previous['inputs'])
        print(f'Native source preparation: {len(jobs)} outputs verified, 0 transformations '
              f'({time.monotonic()-started:.3f}s)')
        return

    # Observe the file identity before each first read. Hashing only after
    # rendering can certify stale output against a newer version of its inputs.
    # Record auxiliary original headers and recipe data actually read by the
    # guarded transformations. These are dependencies, never discovered jobs.
    reads = set(declared)
    active = True
    watch = [*checkouts, Path(__file__).resolve().parents[2]]
    def observe(event, args):
        if active and event == 'open' and isinstance(args[0], (str, bytes)):
            path = resolve(os.fsdecode(args[0]))
            if (path.suffix != '.pyc' and any(path.is_relative_to(p) for p in watch)
                    and not any(path.is_relative_to(p) for p in destinations) and path.is_file()):
                reads.add(epoch.resolve(os.fsdecode(args[0])))
    sys.addaudithook(observe)
    render_started = time.perf_counter()
    rendered = []
    try:
        for job, source in zip(jobs, sources):
            rendered.append(render(root, source, job))
    except (KeyError, ValueError) as error:
        raise ValueError(f"Cannot prepare {source} ({job['kind']}): {error}") from error
    finally:
        active = False
    render_seconds = time.perf_counter() - render_started
    # Validate the whole batch before publishing anything. Unchanged bytes keep
    # their timestamps, so a recipe edit does not recompile unrelated objects.
    hash_started = time.perf_counter()
    inputs = {str(p): file_sha256(p) for p in sorted(reads)}
    epoch.verify_paths()
    hash_seconds = time.perf_counter() - hash_started
    publish_started = time.perf_counter()
    for output, text in zip(outputs, rendered):
        write_if_changed(output, text)
    record = {'inputs': inputs, 'outputs': {str(p): file_sha256(p) for p in outputs}}
    write_if_changed(receipt, json.dumps(record, sort_keys=True) + '\n')
    publish_dependencies(depfile, stamp, inputs)
    profile = dict(render_seconds=render_seconds, input_hash_seconds=hash_seconds,
                   publication_seconds=time.perf_counter() - publish_started,
                   total_seconds=time.monotonic() - started, jobs=len(jobs),
                   unique_canonical_paths=resolve.cache_info().currsize)
    write_if_changed(receipt.parent/'profile.json', json.dumps(profile) + '\n')
    print(f'Native source preparation: {len(jobs)} guarded transformations '
          f'({time.monotonic()-started:.3f}s)')


TRIVIA = re.compile(r'\A(?:\s+|/\*[\s\S]*?\*/|//[^\n]*(?:\n|\Z)|\#[ \t]*line[^\n]*(?:\n|\Z))*')
INCLUDE = re.compile(r'\#[ \t]*include[ \t]+(?:"([^"\n]+)"|<([^>\n]+)>)')
ENVIRONMENT = ('SDKROOT', 'MACOSX_DEPLOYMENT_TARGET', 'CPATH',
               'C_INCLUDE_PATH', 'CPLUS_INCLUDE_PATH', 'LIBRARY_PATH')


def compiler_workers():
    # Full-corpus probes on Apple Silicon show no native benefit beyond eight
    # workers, while the guest frontend and backend both improve from four.
    return min(8, os.cpu_count() or 1)


def guarded_header(contents):
    # A leading guard alone is insufficient: unguarded declarations after its
    # endif would execute a second time when the source includes the header.
    text = re.sub(r'/\*[\s\S]*?\*/|//[^\n]*', '', contents).strip()
    if re.match(r'\#[ \t]*pragma[ \t]+once\b', text):
        return True
    guard = re.match(r'\#[ \t]*ifndef[ \t]+(\w+)[ \t]*\n\s*'
                     r'\#[ \t]*define[ \t]+(\w+)\b', text)
    if not guard or guard[1] != guard[2]:
        return False
    depth = 0
    for directive in re.finditer(r'^[ \t]*\#[ \t]*(\w+)([^\n]*)', text, re.M):
        kind = directive[1]
        if kind in ('if', 'ifdef', 'ifndef'):
            depth += 1
        elif kind == 'endif':
            depth -= 1
            if depth == 0:
                return not text[directive.end():].strip()
        elif (kind in ('else', 'elif') and depth == 1 or
              kind == 'undef' and directive[2].strip() == guard[1]):
            return False
    return False


def without_forced_includes(flags):
    result, includes, index = [], [], 0
    while index < len(flags):
        value = flags[index]
        if value == '-include':
            includes.append(flags[index+1]); index += 2
        elif value.startswith('-include') and not value.startswith('-include-'):
            includes.append(value[len('-include'):]); index += 1
        else:
            result.append(value); index += 1
    return result, includes


@dataclass
class Prefix:
    flags: tuple
    directory: str
    header: str | None
    language: str
    key: str
    lock: object = field(default_factory=threading.Lock)
    result: object = None


class PrefixSession:
    def __init__(self, root, jobs, *, virtual_files=None, minimum_uses=4, input_epoch=None):
        self.root = Path(root).resolve()
        self.virtual = {str(Path(k).resolve()): str(Path(v).resolve())
                        for k, v in (virtual_files or {}).items()}
        self.environment = {key: os.environ.get(key) for key in ENVIRONMENT}
        self.events, self.tools = [], {}
        self.inputs = InputEpoch() if input_epoch is None else input_epoch
        # Depfiles repeat the same header paths across hundreds of clients.
        # Preserve symlink-aware resolution, once per spelling per session.
        self.resolve = lru_cache(maxsize=None)(
            lambda directory, name: (Path(directory)/name).resolve())
        self.requests, candidates, counts = {}, {}, Counter()
        self.io_lock = threading.Lock()
        for job in jobs:
            flags, source, directory = tuple(job.flags), str(job.source), str(job.directory)
            language = 'c++' if Path(source).suffix in ('.cc', '.cpp') else 'c'
            # Explicit language/preamble/module modes need their own contracts.
            if any(v in ('-x', '-imacros', '-include-pch', '-fmodules') for v in flags):
                continue
            _, forced = without_forced_includes(flags)
            header = self.first_header(flags, source, directory)
            choices = []
            for selected in ([header, None] if header else [None]):
                if selected is None and not forced:
                    continue
                data = (flags, directory, selected, language, self.environment)
                key = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
                counts[key] += 1
                candidates.setdefault(key, Prefix(flags, directory, selected, language, key))
                choices.append(key)
            self.requests[(flags, source, directory)] = choices
        self.requests = {job: next((candidates[key] for key in choices
                                    if counts[key] >= minimum_uses), None)
                         for job, choices in self.requests.items()}

    def read(self, path):
        try:
            key = str(self.inputs.resolve(path))
        except FileNotFoundError:
            # A VFS may supply a file absent from the physical source tree.
            key = str(Path(path).resolve())
        effective = self.virtual.get(key, key)
        self.inputs.fingerprint(effective)
        return Path(effective).read_text()

    def first_header(self, flags, source, directory):
        text = self.read(source)
        match = INCLUDE.match(text, TRIVIA.match(text).end())
        if match is None:
            return None
        name = match[1] or match[2]
        directories = [Path(source).parent] if match[1] else []
        quote, ordinary, system = [], [], []
        index = 0
        while index < len(flags):
            value = flags[index]
            if value in ('-I', '-iquote', '-isystem'):
                if value != '-iquote' or match[1]:
                    {'-I': ordinary, '-iquote': quote, '-isystem': system}[value].append(
                        Path(directory)/flags[index+1])
                index += 2
            else:
                if value.startswith('-I') and len(value) > 2:
                    ordinary.append(Path(directory)/value[2:])
                index += 1
        directories += quote + ordinary + system
        for folder in directories:
            path = folder/name
            if str(path) not in self.virtual and not path.is_file():
                continue
            contents = self.read(path)
            if guarded_header(contents):
                return str(path)
            return None
        return None

    def apply(self, flags, source, directory):
        flags = tuple(map(str, flags))
        prefix = self.requests.get((flags, str(source), str(directory)))
        if prefix is None:
            return list(flags), ()
        with prefix.lock:
            if prefix.result is None:
                prefix.result = self.build(prefix)
            return prefix.result

    def build(self, prefix):
        start = time.monotonic_ns()
        work = self.root/prefix.key
        work.mkdir(parents=True, exist_ok=True)
        shim, pending, output, dep = (work/name for name in ('prefix.h', 'pending.pch', 'prefix.pch', 'prefix.d'))
        # This is generated scaffolding, never an input from a prior session.
        shim.write_text('/* Existing command-line and first guarded header prefix. */\n')
        command = list(prefix.flags)
        if prefix.header:
            command += ['-include', prefix.header]
        command += ['-x', prefix.language+'-header', str(shim), '-MD', '-MF', str(dep),
                    '-o', str(pending)]
        # The snapshot is session-local, including compiler and effective VFS
        # contents. Clients never depend on a disposable PCH as a source input.
        with self.io_lock:
            if command[0] not in self.tools:
                self.tools.update(snapshot_tools([command[0]]))
        epoch_start = time.time_ns()
        result = subprocess.run(command, cwd=prefix.directory, capture_output=True, text=True)
        reason, inputs = None, ()
        if result.returncode:
            reason = 'prefix_compilation_failed'
        else:
            paths = [str(self.resolve(prefix.directory, name))
                     for name in dependency_paths(dep.read_text())]
            paths = {self.virtual.get(name, name) for name in paths
                     if not Path(name).is_relative_to(self.root)}
            paths.add(str(Path(__file__).resolve()))
            for index, flag in enumerate(prefix.flags):
                if flag == '-ivfsoverlay':
                    paths.add(str((Path(prefix.directory)/prefix.flags[index+1]).resolve()))
            if any(re.search(r'\b__(?:BASE_FILE|DATE|TIME|TIMESTAMP)__\b', Path(name).read_text())
                   for name in paths if name.endswith(('.h', '.inc'))):
                reason = 'context_dependent_prefix'
            else:
                with self.io_lock:
                    for path, snapshot in snapshot_tools(paths).items():
                        if snapshot[0][-1] > epoch_start:
                            raise ValueError('Header prefix input changed during compilation: '+path)
                        if self.inputs.setdefault(path, snapshot) != snapshot:
                            raise ValueError('Header prefix input changed between workers: '+path)
                pending.replace(output)
                inputs = tuple(sorted(paths))
        (work/'diagnostics.txt').write_text(result.stdout+result.stderr)
        self.events.append(dict(key=prefix.key, header=prefix.header, command=command,
                                start_ns=start, end_ns=time.monotonic_ns(),
                                status=result.returncode, fallback=reason))
        if reason:
            pending.unlink(missing_ok=True)
            return list(prefix.flags), ()
        flags, _ = without_forced_includes(prefix.flags)
        return [*flags, '-include-pch', str(output)], inputs

    def rewrite_dependencies(self, depfile, prefix_inputs, directory):
        """Keep source dependencies, not private generated AST/shim paths."""
        depfile = Path(depfile)
        text = depfile.read_text()
        # Preserve Clang's source path spellings. The receipt owner already
        # performs symlink-aware canonicalization; repeating it here adds work
        # to every header of every TU. Our generated AST/shim arguments always
        # use absolute paths rooted at self.root, so removing them needs no I/O.
        private = str(self.root)+os.sep
        paths = {name for name in dependency_paths(text)
                 if not os.path.join(str(directory), name).startswith(private)}
        paths.update(map(str, prefix_inputs))
        paths=sorted(paths)
        depfile.write_text(dependency_parts(text)[0]+': '+' '.join(map(depfile_escape, paths))+'\n')
        return paths

    def prepare(self, command, outputs, *, inputs, depfile, prefix_inputs, **validation):
        # The fresh prefix may have found a newly available optional header.
        operation = prepare(command, outputs, inputs=[*inputs, Path(__file__).resolve()],
                            depfile=depfile, prefix_inputs=prefix_inputs, **validation)
        if not isinstance(operation, Pending):
            return operation
        directory = validation.get('directory') or Path.cwd()
        def finish(result, seconds):
            if not result.returncode and prefix_inputs:
                self.rewrite_dependencies(depfile, prefix_inputs, directory)
            return operation.finish(result, seconds)
        return Pending(command, finish, directory)

    def verify(self):
        verify_tools(self.tools)
        verify_tools(self.inputs, kind='header prefix input')

    def report(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(dict(
            policy='Fresh, per-session target-specific AST prefixes; no prior build reuse.',
            requested_jobs=len(self.requests), eligible_jobs=sum(p is not None for p in self.requests.values()),
            dependency_path_cache=self.resolve.cache_info()._asdict(),
            prefix_compilations=len(self.events), events=self.events,
            caveat='Prefix intervals overlap and cannot be summed as elapsed time.'), indent=2)+'\n')


def compiler_contract(tool):
    tool=Path(tool).resolve();path=tool.with_name('codegen-inputs.json')
    data=json.loads(path.read_text())
    if data.get('version')!=1 or len(data.get('libraries',[]))!=2:
        raise ValueError('Invalid declared source compiler library inputs')
    return data,[tool,path,*map(Path,data['libraries'])]


def run_batch(workspace, name, command, payload, outputs, directory=None):
    """Run one compiler stage and verify every job before committing any receipt."""
    binary = isinstance(payload, bytes)
    request = workspace / (name + ('-jobs.buffer' if binary else '-jobs.json'))
    report = workspace / (name + '-report.json')
    request.write_bytes(payload if binary else (json.dumps(payload) + '\n').encode())
    report.unlink(missing_ok=True)
    started = time.perf_counter()
    result = subprocess.run([*command, request, report], cwd=directory, capture_output=True, text=True)
    elapsed = time.perf_counter() - started
    log = result.stdout + result.stderr
    (workspace / (name + '-batch.log')).write_text(log)
    if result.returncode:
        raise ValueError(f'{name} batch failed:\n{log}')
    data = json.loads(report.read_text())
    if [row['output'] for row in data['jobs']] != outputs:
        raise ValueError(f'Incomplete {name} batch report')
    return data, elapsed


def finish_job(operation, record, output='stderr'):
    result = subprocess.CompletedProcess(operation.command, record.get('returncode', 0), '', '')
    setattr(result, output, record[output])
    return operation.finish(result, record['seconds'])


def split_source_trace(path, jobs):
    """Keep actual per-TU events; aggregate totals belong to the full trace."""
    data=json.loads(Path(path).read_text());by_thread={};spans={}
    for event in data['traceEvents']:
        if event.get('ph')=='X' and not event.get('name','').startswith('Total '):
            by_thread.setdefault(event.get('tid'),[]).append(event)
        if event.get('name')=='Source frontend':
            spans[event.get('args',{}).get('detail')]=event
    # Compiler events arrive in completion order. Index each thread once,
    # rather than scanning its complete build trace for every source file.
    timelines={}
    for tid,events in by_thread.items():
        events.sort(key=lambda event:event['ts'])
        timelines[tid]=([event['ts'] for event in events],events)
    for job in jobs:
        span=spans.get(job['output']);events=[]
        if span:
            start,end=span['ts'],span['ts']+span['dur']
            timestamps,thread_events=timelines[span['tid']]
            events=[e for e in thread_events[bisect_left(timestamps,start):bisect_right(timestamps,end)]
                    if e['ts']+e.get('dur',0)<=end]
        output=Path(job['trace']);output.parent.mkdir(parents=True,exist_ok=True)
        output.write_text(json.dumps(dict(traceEvents=events,source=job['source'],
            scope='Actual events within this TU; events below 1 ms may be omitted.',
            full_trace=str(path)))+'\n')


def run_frontends(jobs, workspace, tool, *, workers, directory=None, trace=False, report_failures=False):
    workspace = Path(workspace)
    workspace.mkdir(parents=True, exist_ok=True)
    payload = dict(workers=workers, jobs=jobs, report_failures=report_failures)
    trace_path = workspace / 'frontend-time-trace.json'
    if trace:
        payload.update(trace=str(trace_path), trace_granularity=1000)
    command = [tool, '--frontend']
    resources = None
    if os.environ.get('GEN4_RUN_TRACE') or os.environ.get('HEARTGOLD_RUN_TRACE'):
        sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'build'))
        from trace_build import resources_instrument
        command, resources = resources_instrument(command, workspace / 'frontend-resources.txt')
    data, elapsed = run_batch(workspace, 'frontend', command, payload, [job['output'] for job in jobs], directory)
    return data['jobs'], dict(compiler_batch_seconds=elapsed, driver_expansions=data['driver_expansions'],
                              jobs=len(jobs), resources=resources, trace=str(trace_path) if trace else None)


def map_jobs(function, jobs, workers):
    if workers == 1:
        return list(map(function, jobs))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(function, jobs))


@dataclass
class Frontend:
    """A Clang invocation before selection of a precompiled header or batch driver."""
    flags: list
    source: Path
    ir: Path
    depfile: Path
    inputs: tuple = ()
    directory: Path = field(default_factory=Path.cwd)

    def command(self, flags, output):
        mode = '-c' if self.ir.suffix == '.bc' else '-S'
        return [*flags, mode, '-emit-llvm', str(self.source), '-o', str(output), '-MD', '-MF', str(self.depfile)]


def compile_frontends(jobs, workspace, *, inputs, workers, codegen=None, prefixes=None,
                      virtual_files=None, report_failures=False, frontends=None):
    """Compile native bitcode and guest IR with the same verification and cache policy.

    Only the configured Clang can be replaced by its linked library. Other
    compilers run directly, with the same working directory and depfile checks.
    """
    started = time.perf_counter()
    trace = frontends is not None
    linked = None
    if codegen:
        contract, producer = compiler_contract(codegen)
        linked = Path(contract['compiler']).resolve()

    def prepare_member(job):
        compiler = job.flags[0]
        pooled = bool(codegen and Path(compiler).resolve() == linked)
        if codegen and not pooled and not trace:
            raise ValueError('Frontend compiler differs from linked Clang')
        flags = job.flags
        ir = output = job.ir
        deps = [job.source, *job.inputs]
        if pooled:
            deps.extend(producer)
        options = dict(inputs=deps, directory=job.directory, input_snapshot=inputs,
                       virtual_files=virtual_files, depfile=job.depfile)
        action = prepare
        seconds = 0.0
        if prefixes:
            begin = time.perf_counter()
            flags, options['prefix_inputs'] = prefixes.apply(flags, job.source, job.directory)
            seconds = time.perf_counter() - begin
            action = prefixes.prepare
        if trace:
            # The native object launcher must never observe a partial bitcode file.
            output = ir.with_suffix('.pending.bc')
            flags = [*flags, '-Xclang', '-disable-O0-optnone', '-Xclang', '-disable-llvm-passes']
            options.update(frontend=frontends[compiler], pending_ir=output)
        request = dict(flags=flags, source=str(job.source), output=str(output), depfile=str(job.depfile),
                       format='bc' if ir.suffix == '.bc' else 'llvm')
        command = job.command(flags, output)
        if trace:
            request.update(dep_target=str(ir), trace=str(ir.parent / 'frontend-time-trace.json'))
            command.extend(['-ftime-trace=' + request['trace'], '-ftime-trace-granularity=1000', '-MT', str(ir)])
        op = action(command, [ir, job.depfile], **options)
        return request, op, pooled, seconds

    prepared = map_jobs(prepare_member, jobs, workers)
    prepared_at = time.perf_counter()
    pending = [(req, op) for req, op, pooled, _ in prepared if pooled and isinstance(op, Pending)]
    profile = dict(jobs=0, compiler_batch_seconds=0.0, driver_expansions=0)
    trace_seconds = 0.0
    if pending:
        directories = {op.directory for _, op in pending}
        if len(directories) != 1:
            raise ValueError('source cohort requires one compilation directory')
        requests = [req for req, _ in pending]
        rows, profile = run_frontends(requests, workspace, codegen, workers=workers,
                                      directory=directories.pop(), trace=trace, report_failures=report_failures)
        records = {row['output']: row for row in rows}
        if len(records) != len(rows):
            raise ValueError('duplicate frontend output')
        if trace:
            begin = time.perf_counter()
            split_source_trace(profile['trace'], requests)
            trace_seconds = time.perf_counter() - begin

    def publish(job):
        request, op, pooled, seconds = job
        result = op
        if isinstance(op, Pending):
            result = finish_job(op, records[request['output']]) if pooled else op.execute()
        result.prefix_preparation_seconds = seconds
        result.wall_seconds += seconds
        result.pooled = pooled
        return result

    publication = time.perf_counter()
    results = map_jobs(publish, prepared, workers)
    if trace:
        hits = sum(result.cache_hit for result in results)
        profile.update(compiled=len(pending), reused=hits,
                       external_compiler_actions=len(jobs) - hits - len(pending),
                       preparation_seconds=prepared_at - started, trace_publication_seconds=trace_seconds,
                       receipt_publication_seconds=time.perf_counter() - publication)
    return results, profile if pending or trace else None


def compiler_arguments(entry):
    """Read either standard representation of a compile_commands.json entry."""
    import shlex
    return entry.get('arguments') or shlex.split(entry['command'])


def compiler_output(entry):
    if entry.get('output'):
        return entry['output']
    args = compiler_arguments(entry)
    return args[args.index('-o') + 1] if '-o' in args else None


def preprocessor_options(entry):
    return [word for word in compiler_arguments(entry) if word.startswith(('-I', '-D'))]


def frontend_inputs(command):
    """Preserve the exact compiler inputs when replaying a TU for analysis."""
    args = iter(command)
    inputs, output = [], None
    for arg in args:
        if arg == '-o':
            output = next(args)
        elif arg in ('-MF', '-MT', '-MQ'):
            next(args)
        elif arg not in ('-c', '-MD', '-MMD', '-MP'):
            inputs.append(arg)
    return inputs, output


def source_command(command):
    """Separate a CMake C/C++ command into its exact frontend identity and object."""
    inputs, output = frontend_inputs(command)
    sources = [arg for arg in inputs if not arg.startswith('-') and arg.endswith(('.c', '.cpp', '.cc'))]
    if len(sources) != 1 or len(inputs) == 1:
        raise ValueError('Expected one compiler and one C or C++ source')
    inputs.remove(sources[0])
    return inputs, sources[0], output


def source_key(flags, source):
    return hashlib.sha256(json.dumps([flags, source]).encode()).hexdigest()


def member_directory(root, target, source):
    member = hashlib.sha256((target + '|' + os.path.abspath(source)).encode()).hexdigest()
    return root / 'members' / member


def approved_command(registry_path, command, *, fixture_targets=None):
    """Replay code generation only for the exact command and IR the analysis approved."""
    flags, source, output = source_command(command)
    target = re.search(r'CMakeFiles/([^/]+)\.dir/', output or '')
    key = source_key(flags, source)
    if target and (fixture_targets is None or re.fullmatch(fixture_targets, target[1])):
        proof = member_directory(registry_path.parent, target[1], source) / 'codegen.json'
        if not proof.is_file():
            raise RuntimeError('production IR approval missing; run build.sh: ' + str(proof))
        row = json.loads(proof.read_bytes())
        if row.get('native_approval_version') != 1:
            raise RuntimeError('fresh native object approval required')
        if row['command_flags'] != flags or row['command_source'] != source or row['key'] != key:
            raise RuntimeError('changed production command requires a fresh semantic-slot census: ' + source)
    elif fixture_targets is not None:
        # Only the explicit fixture driver can run a command outside production.
        proof = registry_path
        registry = json.loads(proof.read_bytes())
        row = registry.get(key)
        if row is None:
            if any(record['source'] == source for record in registry.values()):
                raise RuntimeError('changed production command requires a fresh semantic-slot census: ' + source)
            return command, None, None
    else:
        raise ValueError('expected a production object target')
    ir = row['native_ir'] if row['transformed'] else row['ir']
    if file_sha256(ir) != row['native_sha256' if row['transformed'] else 'ir_sha256']:
        raise RuntimeError('production IR receipt changed: ' + ir)

    # The bitcode already contains all preprocessing and language decisions.
    arguments = iter(flags)
    action = [next(arguments)]
    for flag in arguments:
        if flag in ('-arch', '-isysroot', '-target'):
            action.extend([flag, next(arguments)])
        elif (flag in ('-fPIC', '-fpic', '-fPIE', '-fpie', '-fno-pic', '-fno-pie')
              or flag.startswith(('-O', '-g', '-fsanitize=', '-fno-sanitize=',
                                  '-mmacosx-version-min=', '-fstack-protector'))):
            action.append(flag)
    return [*action, '-c', ir, '-o', output], row, proof


def launch_object(registry, command, *, check=False, fixture_targets=None):
    action, row, proof = approved_command(registry, command, fixture_targets=fixture_targets)
    if check:
        print(json.dumps(action))
        return 0
    status = subprocess.call(action)
    if status or row is None:
        return status if status >= 0 else 128 - status
    ir, output = action[-3], action[-1]
    if '-MF' in command:
        inputs = ([proof, registry.with_name('plan.json'), *row.get('inputs', [])] if proof == registry
                  else [proof, ir, *row.get('codegen_inputs', {})])
        Path(command[command.index('-MF') + 1]).write_text(dependency_rule(output, inputs))
    if row['transformed']:
        evidence = dict(source=row['source'], native_ir=ir, native_sha256=row['native_sha256'],
                        object_sha256=file_sha256(output))
        evidence['registry_sha256' if proof == registry else 'approval_sha256'] = file_sha256(proof)
        write_if_changed(output + '.semantic-slot.json', json.dumps(evidence, sort_keys=True) + '\n')
    return 0


def fingerprint_files(source, destination):
    """Preserve the streaming and file interfaces to the parallel snapshot tool."""
    started = time.monotonic()
    request = json.load(sys.stdin) if source == Path('/dev/stdin') else json.loads(source.read_bytes())
    paths, workers = request['files'], request.get('workers', 8)
    if type(workers) is not int or not 1 <= workers <= 64:
        raise ValueError('invalid fingerprint worker count')
    if len(set(paths)) != len(paths) or os.path.abspath(destination) in map(os.path.abspath, [source, *paths]):
        raise ValueError('duplicate or overwritten proof input')
    previous = request.get('previous', {})

    def capture(path):
        if not Path(path).is_file():
            raise ValueError('proof input is not a regular file: ' + path)
        old = previous.get(path)
        if (isinstance(old, dict) and isinstance(old.get('sha256'), str)
                and old.get('identity') == list(file_identity(path))):
            return old
        identity, sha = observe_file(path, file_sha256, 'proof input')
        return dict(identity=identity, sha256=sha)

    files = dict(zip(paths, map_jobs(capture, paths, workers)))
    reused = sum(row is previous.get(path) for path, row in files.items())
    report = dict(files=files, count=len(files), reused=reused, seconds=time.monotonic()-started)
    if destination == Path('/dev/stdout'):
        print(json.dumps(report))
    else:
        destination.write_text(json.dumps(report) + '\n')


def approval_text(row):
    """The exact per-object input selected by the mandatory global analysis."""
    fields=('key','source','directory','ir','ir_sha256','transformed','native_ir','native_sha256','codegen_inputs')
    data={k:row[k] for k in fields if k in row}
    if 'command_flags' in row:
        flags,source=row['command_flags'],row['command_source']
    else:
        flags,source,_=source_command(row['command'])
    data.update(native_approval_version=1,command_flags=flags,command_source=source)
    return json.dumps(data,sort_keys=True)+'\n'

def ensure_approval(registry_path,path=None):
    # Make's missing-output rule restores metadata from the current successful
    # census, never from an object or a historical compilation checkpoint.
    registry=json.loads(registry_path.read_text())
    if path is None:
        for row in registry.values():
            write_if_changed(Path(row['ir']).with_name('codegen.json'),approval_text(row))
    else:
        matches=[r for r in registry.values() if Path(r['ir']).parent==path.parent]
        if len(matches)!=1:raise RuntimeError('no unique current IR approval: '+str(path))
        write_if_changed(path,approval_text(matches[0]))

def publish_approvals(out,rows):
    ownership=out/'approval-outputs.json'
    active_approvals={Path(row['ir']).with_name('codegen.json') for row in rows}
    previous=set(map(Path,json.loads(ownership.read_text()))) if ownership.exists() else set()
    registry=out/'registry.json'
    if registry.exists():
        previous.update(Path(row['ir']).with_name('codegen.json')
                        for row in json.loads(registry.read_text()).values())
    if any(path.parent.parent!=out/'members' or path.name!='codegen.json'
           for path in previous|active_approvals):
        raise ValueError('Approval output outside declared members directory')
    # Journal all possible writes before publishing any of them, so a failed
    # attempt can be cleaned on retry without searching the members directory.
    write_if_changed(ownership,json.dumps(sorted(map(str,previous|active_approvals)))+'\n')
    invalidated_objects = 0
    for row in rows:
        output=row['command_output'] if 'command_output' in row else source_command(row['command'])[2]
        obj = Path(row['directory']) / output
        depfile = Path(str(obj) + '.d')
        approval=Path(row['ir']).with_name('codegen.json')
        text=approval_text(row)
        row_changed=not approval.exists() or approval.read_text()!=text
        write_if_changed(approval,text)
        # Ninja imports GCC depfiles into .ninja_deps and may remove the
        # original .d file. Its absence does not invalidate a compiled object.
        # Invalidate only when the approved codegen identity actually changes.
        # The codegen launcher records approval and IR dependencies for Ninja.
        if row_changed:
            if obj.exists():
                invalidated_objects += 1
            obj.unlink(missing_ok=True)
    for stale in previous-active_approvals:
        stale.unlink(missing_ok=True)
    write_if_changed(ownership,json.dumps(sorted(map(str,active_approvals)))+'\n')
    return invalidated_objects


class CompileProfile:
    """Elapsed phases and per-member timings for one native or guest compilation."""
    def __init__(self, *, overlay=False):
        self.start = self.last = time.perf_counter()
        self.overlay = overlay
        self.phases = {}
        self.operations = []

    def checkpoint(self, name):
        now = time.perf_counter()
        self.phases[name] = now - self.last
        self.last = now

    def observe(self, member, stage, result):
        row = dict(member=member, stage=stage, returncode=result.returncode, cache_hit=result.cache_hit,
                   wall_seconds=result.wall_seconds, execution_seconds=result.execution_seconds,
                   validation_seconds=result.validation_seconds)
        if self.overlay:
            row['shared_frontend_hit'] = getattr(result, 'shared_frontend_hit', False)
        else:
            prefix = getattr(result, 'prefix_preparation_seconds', 0.0)
            row['prefix_preparation_seconds'] = prefix
            row['receipt_seconds'] = max(0, result.wall_seconds - result.execution_seconds
                                         - result.validation_seconds - prefix)
        self.operations.append(row)

    def write(self, path, *, rank=True, **details):
        report = dict(total_seconds=time.perf_counter() - self.start, phases=self.phases)
        if rank:
            self.operations.sort(key=lambda row: row['wall_seconds'], reverse=True)
        report.update(operations=self.operations, **details)
        path.write_text(json.dumps(report, indent=2) + '\n')


def native_compilers(selected, input_epoch, source_tool):
    """Identify both Clang and the backend which consumes the approved IR."""
    frontends = {}
    compiler_inputs = {}
    for _, _, _, facts in selected:
        compiler = facts[0][0]
        if compiler in frontends:
            continue
        version = subprocess.check_output([compiler, '--version'], text=True)
        installed = re.search(r'^InstalledDir:\s*(.+)$', version, re.M)
        if not installed:
            raise ValueError('configured compiler lacks an InstalledDir identity')
        binary = str((Path(installed[1]) / 'clang').resolve())
        binary_digest = input_epoch.fingerprint(binary)
        frontends[compiler] = dict(version=version, binary=binary,
                                   sha256=binary_digest)
        compiler_inputs[compiler] = {compiler: file_sha256(compiler), binary: binary_digest}
    launcher_inputs = input_epoch.fingerprints([Path(__file__).resolve(), sys.executable])
    for inputs in compiler_inputs.values():
        inputs.update(launcher_inputs)
    declaration, inputs = compiler_contract(source_tool)
    linked = declaration.get('compiler')
    if linked:
        for compiler, description in frontends.items():
            if Path(compiler).resolve() == Path(linked).resolve():
                description['producer'] = input_epoch.fingerprints(inputs)
    return frontends, compiler_inputs


def native_manifest(manifest, rows, input_epoch, game, build, contracts, native_tables, providers):
    """Bind source-owned lifetime and resource evidence to production modules."""
    boundaries = contracts['semantic_slot_lifetimes']['boundaries']
    by_source = {}
    for row in rows:
        by_source.setdefault(input_epoch.resolve(row['source']), []).append(row['ir'])
    for boundary in boundaries:
        source = game / boundary['owner']
        if boundary['effect'] != 'release' or file_sha256(source) != boundary['source_sha256']:
            raise ValueError('original lifetime boundary requires renewed source proof: ' + str(source))
        if not providers(source, build, game).intersection(by_source):
            raise ValueError('lifetime provider is outside the original production census: ' + str(source))
    resources = contracts['native_resource_contracts']
    for relative, expected in resources.get('evidence_inputs',{}).items():
        if file_sha256(game/relative)!=expected:
            raise ValueError('resource service semantics require renewed original proof: '+relative)
    effects = list(resources['observations'])
    resource_owners = []
    for owner in resources['owners']+resources.get('fusion_owners',[]):
        source = game/owner['source']
        if file_sha256(source) != owner['source_sha256']:
            raise ValueError('resource event owner requires renewed source proof: '+str(source))
        provider_paths = providers(source, build, game)
        selected = [module for path, modules in by_source.items() if path in provider_paths
                    for module in modules]
        if not selected:
            raise ValueError('resource event provider is outside production census: '+str(source))
        resource_owners.append(dict(source=str(source), source_sha256=file_sha256(source),
                                    modules=selected))
        effects.extend(owner.get('events',[]))
    write_if_changed(manifest, json.dumps(dict(modules=[row['ir'] for row in rows], lifetimes=boundaries,
                                   native_tables=native_tables, resource_effects=effects,
                                   resource_fusions=resources.get('fusions',[]),
                                   allocation_contracts=resources.get('allocations',[])), indent=2))
    return resources, resource_owners


def verify_native_resources(plan, resources, resource_owners):
    # A source-owned lifecycle summary must be proved in the selected provider,
    # never by a same-named function in an unrelated image.
    for owner, evidence in zip(resources['owners'], resource_owners):
        for effect in owner['events']:
            if 'cancel_before_destroy' not in effect:
                continue
            proofs = [s for s in plan['resource_sites']
                      if s['function']==effect['function'] and s.get('effect')=='cancel-before-destroy'
                      and s['module'] in evidence['modules'] and s['status']=='validated']
            if len(proofs)!=1:
                raise ValueError('resource summary lacks unique selected provider proof: '+effect['function'])
    getter_modules = {m for o in resource_owners[len(resources['owners']):] for m in o['modules']}
    for fusion in resources.get('fusions',[]):
        providers = [r for r in plan['resource_providers'] if r['function']==fusion['get']
                     and r['module'] in getter_modules]
        loader = plan['signatures'].get(fusion['load'])
        expected = [True if i=='output' else loader['pointer_args'][i]
                    for i in fusion['arguments']] if loader else None
        if (len(providers)!=1 or not providers[0]['pointer_return']
                or providers[0]['pointer_args']!=expected):
            raise ValueError('retained getter lacks source-owned native ABI proof: '+fusion['get'])
    eliminated = {(s['module'],s['function'],s['instruction']) for s in plan['native_sites']
                  if s['rule']=='R6' and s['status']=='transformed'}
    for site in plan['resource_sites']:
        if (site['module'],site['function'],site['instruction']) in eliminated:
            site['status']='eliminated'
            site['reason']='raw unpack replaced by admitted retained-native getter; see native_sites proof'


def compile_native_program(build, lowerer, targets, *, game, contracts, native_tables,
                           table_obligations, providers, contract_paths):
    """Approve the native IR for a complete set of CMake targets.

    The title supplies its lifetime contracts and exact source adaptations.
    Only modules selected by the compile database can satisfy these contracts.
    """
    timing = CompileProfile()
    member_profiles = {}
    build = build.resolve()
    out = build / 'semantic-slots'
    out.mkdir(parents=True, exist_ok=True)
    lowerer_hash = file_sha256(lowerer)
    db = json.loads((build / 'compile_commands.json').read_text())
    target_pattern = re.compile(r'CMakeFiles/(' + targets + r')\.dir/')
    selected = []
    for entry in db:
        command = compiler_arguments(entry)
        match = target_pattern.search(' '.join(command))
        if not match:
            continue
        if Path(entry['file']).suffix not in ('.c', '.cpp', '.cc'):
            continue
        selected.append((match[1], entry, command, source_command(command)))
    if not selected:
        raise ValueError('no participating production translation units')
    input_epoch = InputEpoch()
    source_tool = build / 'guest32-compiler/guest32-codegen'
    frontends, compiler_inputs = native_compilers(selected, input_epoch, source_tool)
    jobs = []
    for target, entry, _, (flags, source, _) in selected:
        directory = member_directory(out, target, entry['file'])
        directory.mkdir(parents=True, exist_ok=True)
        jobs.append(Frontend(flags, Path(source), directory / 'original.bc', directory / 'original.d',
                             (frontends[flags[0]]['binary'],), Path(entry['directory'])))
    prefixes = PrefixSession(build / 'compiler-prefixes/native', jobs, input_epoch=input_epoch)
    timing.checkpoint('setup_seconds')
    results, batch_profile = compile_frontends(jobs, out / 'frontend-batch', inputs=input_epoch,
        codegen=source_tool, workers=compiler_workers(), prefixes=prefixes, frontends=frontends)

    @lru_cache(maxsize=None)
    def resolve_dependency(path):
        return str(input_epoch.resolve(path))

    rows = []
    for (_, entry, command, (flags, source, output)), job, result in zip(selected, jobs, results):
        directory = job.ir.parent
        trace = directory / 'frontend-time-trace.json'
        if not result.cache_hit:
            (directory / 'frontend.log').write_text(result.stdout + result.stderr)
        elif not trace.exists():
            write_if_changed(trace, json.dumps(dict(traceEvents=[], reused=True, source=source)))
        if result.returncode:
            raise RuntimeError('production IR census failed: ' + source + '\n' + result.stderr[-4000:])
        key = source_key(flags, source)
        paths = sorted({resolve_dependency(name) for name in result.dependencies})
        elapsed = result.execution_seconds
        receipt = result.wall_seconds - result.validation_seconds - result.prefix_preparation_seconds - elapsed
        member_profiles[key] = dict(source=source, reused=result.cache_hit,
            prefix_preparation_seconds=result.prefix_preparation_seconds,
            miss_reason=result.miss_reason, environment_changes=result.environment_changes,
            frontend_trace=str(trace), compiler_process_seconds=0.0 if result.pooled else elapsed,
            compiler_action_seconds=elapsed if result.pooled else 0.0,
            execution_kind="persistent_frontend" if result.pooled else "compiler_process",
            dependency_resolution_seconds=result.dependency_resolution_seconds, dependency_count=len(paths),
            fingerprint_and_receipt_seconds=max(0, receipt - result.dependency_resolution_seconds),
            validation_seconds=result.validation_seconds, emission_seconds=elapsed + receipt,
            wall_seconds=result.wall_seconds,
            timing_scope="Per-member active costs; inclusive cohort/driver time is in frontend-batch-profile.json")
        rows.append(dict(key=key, source=source, ir=str(job.ir), command=command,
                         command_flags=flags, command_source=source, command_output=output,
                         directory=entry['directory'], inputs=paths, codegen_inputs=compiler_inputs[flags[0]]))
    verification_started=time.perf_counter()
    prefixes.verify()
    prefixes.report(out/'prefix-profile.json')
    batch_profile.update(
        final_verification_seconds=time.perf_counter()-verification_started,
        timing_scope='Sequential components of the inclusive IR census; preparation includes fresh header prefixes.')
    write_if_changed(out/'frontend-batch-profile.json',json.dumps(batch_profile,indent=2)+'\n')
    timing.checkpoint('ir_census_seconds')
    manifest = out / 'inputs.json'
    resources, resource_owners = native_manifest(manifest, rows, input_epoch, game, build, contracts,
                                                 native_tables, providers)
    pending = out / 'plan.pending.json'
    timing.checkpoint('lifetime_validation_seconds')
    ir_hashes = {row['ir']: file_sha256(row['ir']) for row in rows}
    analysis_inputs = dict(compiler_sha256=lowerer_hash,
        manifest_sha256=file_sha256(manifest), ir_sha256=ir_hashes)
    analysis_receipt = out / 'analysis-receipt.json'
    previous = read_receipt(analysis_receipt)
    analysis_reused = (previous.get('inputs') == analysis_inputs and pending.is_file()
                       and previous.get('output_sha256') == file_sha256(pending))
    if not analysis_reused:
        subprocess.run([str(lowerer), '--semantic-slots', 'analyze', str(manifest), str(pending)], check=True)
        write_if_changed(analysis_receipt, json.dumps(dict(inputs=analysis_inputs,
            output_sha256=file_sha256(pending)), sort_keys=True) + '\n')
    timing.checkpoint('whole_program_analysis_seconds')
    if file_sha256(lowerer) != lowerer_hash:
        raise RuntimeError('compiler changed during semantic-slot census; rebuild required')
    plan = json.loads(pending.read_text())
    plan['input_sha256'] = ir_hashes
    plan['compiler_sha256'] = lowerer_hash
    plan['frontends'] = frontends
    plan['translation_units'] = len(rows)
    plan['native_table_obligations'] = table_obligations
    plan['resource_owners'] = resource_owners
    verify_native_resources(plan, resources, resource_owners)
    write_if_changed(out / 'plan.json', json.dumps(plan, indent=2, sort_keys=True) + '\n')
    affected = set(plan['affected_modules'])
    registry = {}
    for row in rows:
        row['ir_sha256'] = ir_hashes[row['ir']]
        row['transformed'] = row['ir'] in affected
        if row['transformed']:
            native = Path(row['ir']).with_name('promoted.ll')
            pending_native = native.with_name('promoted.pending.ll')
            subprocess.run([str(lowerer), '--semantic-slots', 'apply', str(out / 'plan.json'), row['ir'], str(pending_native)], check=True)
            replace_if_changed(pending_native,native)
            row['native_ir'] = str(native)
            row['native_sha256'] = file_sha256(native)
        registry[row['key']] = row
    if file_sha256(lowerer) != lowerer_hash:
        raise RuntimeError('compiler changed during pointer-slot application; rebuild required')
    registry_text = json.dumps(registry, indent=2, sort_keys=True) + '\n'
    registry_path = out / 'registry.json'
    changed = not registry_path.exists() or registry_path.read_text() != registry_text
    invalidated_objects = publish_approvals(out,rows)
    write_if_changed(registry_path, registry_text)
    table_dependencies = {str(game/p) for t in native_tables for p in t['inputs']}
    table_dependencies.update(str(game/o['source']) for o in resources['owners']+resources.get('fusion_owners',[]))
    table_dependencies.update(str(game/p) for p in resources.get('evidence_inputs',{}))
    dependencies = sorted({p for row in rows for p in row['inputs']} | table_dependencies
                          | set(map(str, contract_paths)))
    write_if_changed(out / 'census.d', dependency_rule(out / 'complete.stamp', dependencies))
    write_if_changed(out / 'complete.stamp', file_sha256(out / 'plan.json') + '\n' + file_sha256(out / 'registry.json') + '\n')
    (out / 'complete.stamp').touch()
    timing.checkpoint('application_and_outputs_seconds')
    misses = Counter(p['miss_reason'] for p in member_profiles.values() if not p['reused'])
    reused = sum(profile['reused'] for profile in member_profiles.values())
    # Timing data must stay outside registry/receipts: changing measurements
    # must never invalidate otherwise identical production objects.
    write_if_changed(out / 'profile.json', json.dumps(dict(phases=timing.phases,
        total_seconds=time.perf_counter()-timing.start,
        translation_units=len(rows), reused=reused, compiled=len(rows)-reused,
        miss_reasons=misses, analysis_reused=analysis_reused,
        dependency_path_cache=dict(resolve_dependency.cache_info()._asdict()),
        analyzer_profile=str(pending) + '.profile.json', registry_changed=changed,
        invalidated_objects=invalidated_objects,
        members=sorted(member_profiles.values(), key=lambda p: p['wall_seconds'], reverse=True)),
        indent=2) + '\n')
    print('ABI profile: IR %.1fs (%d reused / %d compiled); analysis %.1fs (%s); outputs %.1fs; %d objects invalidated' %
          (timing.phases['ir_census_seconds'], reused, len(rows)-reused,
           timing.phases['whole_program_analysis_seconds'], 'reused' if analysis_reused else 'computed',
           timing.phases['application_and_outputs_seconds'], invalidated_objects))
    print('semantic pointer slots: %d production TUs, %d transformed, %d admitted fields' %
          (len(rows), sum(r['transformed'] for r in rows), len(plan['slots'])))


def record_commands(path, status, *, diagnostics=False, directory=None):
    """Keep complete diagnostics up to and including the first failed command."""
    commands = []

    def run(args):
        command = list(map(str, args))
        result = subprocess.run(command, cwd=directory, capture_output=True, text=True)
        commands.append({'command': command, status: result.returncode,
                         'stdout': result.stdout, 'stderr': result.stderr})
        path.write_text(json.dumps(commands, indent=2)+'\n')
        if result.returncode:
            raise RuntimeError(result.stdout+result.stderr)
        return result.stdout + (result.stderr if diagnostics else '')
    return run


def compile_arm7(compiler, sources, out, configure, *, directory=None, workers=8, codegen=None):
    """Compile one ARM7 image with a shared, verified input snapshot.

    The port supplies each member's source, flags and any VFS inputs.
    Returned dependencies exclude the generated files owned by this step.
    """
    directory = directory or Path.cwd()
    epoch = InputEpoch()
    if len({p.stem for p in sources}) != len(sources):
        raise ValueError("ARM7 source names would overwrite one another")

    def arm7_member(source):
        epoch.fingerprint(source)
        adapted, flags, extra = configure(source)
        ir = out / (source.stem + '.ll')
        return Frontend(list(map(str, [compiler, *flags])), adapted, ir, ir.with_suffix('.d'),
                        (source, *extra), directory)

    def evidence(source, job, result):
        ir = job.ir
        log = result.stdout + result.stderr
        ir.with_suffix('.log').write_text(log)
        success = result.returncode == 0
        if success:
            content = ir.read_text()
            success = 'target datalayout' in content and 'target triple' in content
        return dict(member=source.name, success=success, exit=result.returncode,
                    command=job.command(job.flags, ir), sha256=epoch.fingerprint(source),
                    generated_sha256=epoch.fingerprint(job.source),
                    diagnostics=[line for line in log.splitlines() if 'error:' in line][:4])

    jobs = map_jobs(arm7_member, sources, workers)
    prefixes = PrefixSession(out / 'prefixes', jobs, input_epoch=epoch)
    completed, _ = compile_frontends(jobs, out, inputs=epoch, codegen=codegen, workers=workers,
                                     prefixes=prefixes, report_failures=True)
    results = [evidence(source, job, result) for source, job, result in zip(sources, jobs, completed)]
    prefixes.verify()
    dependencies = {Path(name).resolve() for name in epoch}
    return results, {path for path in dependencies if not path.is_relative_to(out)}


_clone = getattr(ctypes.CDLL(None), 'clonefile', None) if sys.platform == 'darwin' else None
_lock = threading.Lock()
_stats = dict(files=0, clones=0, fallback_copies=0, seconds=0.)


def clone_file(source, destination):
    return (_clone is not None and not source.is_symlink()
            and _clone(os.fsencode(source), os.fsencode(destination), 0) == 0)


def copy_artifact(source, destination):
    """Publish without an intermediate copy on APFS or a shared writable inode."""
    source, destination = Path(source), Path(destination)
    started = time.perf_counter()
    cloned = clone_file(source, destination)
    if not cloned:
        temporary = destination.with_name(destination.name + '.artifact-pending')
        temporary.unlink(missing_ok=True)
        try:
            cloned = clone_file(source, temporary)
            if not cloned:
                shutil.copyfile(source, temporary)
            temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
    with _lock:
        _stats['files'] += 1
        _stats['clones'] += cloned
        _stats['fallback_copies'] += not cloned
        _stats['seconds'] += time.perf_counter() - started


def artifact_statistics():
    with _lock:
        return dict(_stats, scope='Cumulative copy actions in this process; summed seconds may overlap')


def copy_generation(source_root, destination_root, names):
    """Copy only the declared inputs of the next generation into an empty stage."""
    names = sorted(map(Path, names))
    if any(p.is_absolute() or '..' in p.parts for p in names):
        raise ValueError('Generation file outside declared root')
    for parent in {name.parent for name in names}:
        (destination_root / parent).mkdir(parents=True, exist_ok=True)

    def copy(name):
        source, target = source_root / name, destination_root / name
        try:
            mode = source.lstat().st_mode
        except FileNotFoundError:
            return
        if stat.S_ISLNK(mode):
            target.symlink_to(os.readlink(source))
        elif not stat.S_ISREG(mode):
            raise ValueError('Unsupported generation file: ' + str(source))
        elif not clone_file(source, target):
            shutil.copy2(source, target)

    map_jobs(copy, names, 4)


def lock_file(handle):
    """Serialize publishers until the open lock handle is closed."""
    if os.name == 'nt':
        import msvcrt
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
    else:
        import fcntl
        fcntl.flock(handle, fcntl.LOCK_EX)


def exchange(left, right):
    """Swap two generations under the publication lock."""
    if os.name == 'nt':
        # Windows cannot atomically exchange directories. Keep a recoverable
        # sibling until the complete new directory is in its final location.
        backup = right.with_name(right.name + '.swapping')
        right.rename(backup)
        try:
            left.rename(right)
        except BaseException:
            backup.rename(right)
            raise
        backup.rename(left)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin':
        fn = libc.renamex_np
        fn.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
        args = (os.fsencode(left), os.fsencode(right), 2)  # RENAME_SWAP
    elif sys.platform.startswith('linux'):
        fn = libc.renameat2
        fn.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                       ctypes.c_char_p, ctypes.c_uint)
        args = (-100, os.fsencode(left), -100, os.fsencode(right), 2)
    else:
        raise RuntimeError('Atomic directory exchange unavailable')
    if fn(*args):
        raise OSError(ctypes.get_errno(), 'Atomic closure publication failed')


def relocate(directory, old, new, files=None):
    """Rebase text paths only. Compiled objects are opaque and receipts must be rebuilt."""
    extensions = {'.json', '.ll', '.c', '.d', '.log', '.txt', '.rsp', '.tbd'}
    old, new = os.fsencode(old), os.fsencode(new)
    if files is None:
        paths = (Path(root) / name for root, _, names in os.walk(directory)
                 for name in names if os.path.splitext(name)[1] in extensions)
    else:
        paths = (directory / name for name in files)
    for path in paths:
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
        except FileNotFoundError:
            continue
        if path.name.endswith('.receipt.json'):
            path.unlink()
        elif path.suffix in extensions:
            data = path.read_bytes()
            if old in data:
                path.write_bytes(data.replace(old, new))


def previous_generations(out):
    journal=out.with_name(out.name+'.publication-garbage.json')
    if journal.exists():return json.loads(journal.read_text())
    # One-time adoption for workspaces created before explicit ownership.
    # An empty journal is retained after cleanup; normal builds never enumerate.
    with os.scandir(out.parent) as entries:
        return [entry.path for entry in entries
                if entry.name.startswith(out.name+'.previous-')
                and entry.is_dir(follow_symlinks=False)]


def discard_previous(out):
    """Called under the publication lock, after a successful commit or reuse."""
    journal=out.with_name(out.name+'.publication-garbage.json')
    for name in previous_generations(out):
        previous=Path(name)
        if previous.parent!=out.parent or not previous.name.startswith(out.name+'.previous-'):
            raise ValueError('Invalid publication cleanup owner: '+str(previous))
        if previous.is_dir() and not previous.is_symlink():
            shutil.rmtree(previous)
    temporary=journal.with_suffix('.pending')
    temporary.write_text('[]\n');temporary.replace(journal)


def artifact_identity(path):
    try:
        s = os.stat(path)
    except FileNotFoundError:
        return None
    return [s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


class TreeInventory:
    """Discover once; re-enumerate only when directory identities change.

    File identities are always refreshed. Directory ctime/inode/mtime changes
    detect additions, removals, renames and symlink target changes, including
    edits that restore mtime. This cache lasts only for the current transaction.
    """
    def __init__(self, root):
        self.root = str(root)
        self.directories = None
        self.paths = ()

    def snapshot(self):
        if self.directories is not None and all(
                artifact_identity(path)==before for path,before in self.directories.items()):
            return {path:artifact_identity(path) for path in self.paths}
        directories = {}
        result = {}
        pending = [self.root]
        if not os.path.exists(self.root):
            directories[self.root] = result[self.root] = None
            pending.clear()
        while pending:
            directory=pending.pop()
            # Capture before enumeration so a concurrent addition cannot be
            # hidden by taking a newer directory identity after listing.
            directories[directory]=artifact_identity(directory)
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.is_dir():
                        if entry.name not in ('.git','__pycache__','build'):
                            pending.append(entry.path)
                    elif not entry.name.endswith('.pyc'):
                        result[entry.path]=artifact_identity(entry.path)
        self.directories = directories
        self.paths = tuple(result)
        return result


class GenerationReceipt:
    """Verify a compiler generation against the current source and output trees."""
    def __init__(self, args, input_paths):
        self.args, self.input_paths = args, input_paths
        self.path = args.out.with_name(args.out.name + '.finish-receipt.json')
        self.started = time.perf_counter()
        self.before = None
        self.validated = False
        self.input_trees = {}

    def inputs(self):
        paths, directories = self.input_paths(self.args)
        result = {str(p): artifact_identity(p) for p in paths}
        for directory in directories:
            inventory=self.input_trees.get(directory)
            if inventory is None:
                inventory=self.input_trees[directory]=TreeInventory(directory)
            result.update(inventory.snapshot())
        return result

    def context(self):
        return dict(arguments={k: str(v) if isinstance(v, Path) else v
                               for k, v in vars(self.args).items()},
                    directory=os.getcwd(), environment={k: os.environ.get(k) for k in (
                        'SDKROOT', 'DEVELOPER_DIR', 'MACOSX_DEPLOYMENT_TARGET',
                        'CPATH', 'C_INCLUDE_PATH', 'CPLUS_INCLUDE_PATH', 'LIBRARY_PATH',
                        'PATH', 'DYLD_LIBRARY_PATH', 'DYLD_FRAMEWORK_PATH')})

    def outputs(self,out):
        owned=out/'publication-files.json'
        if not owned.exists():return TreeInventory(out).snapshot()  # legacy generations / fixtures
        result={str(owned):artifact_identity(owned)}
        for name in json.loads(owned.read_text()):
            path=Path(name)
            if path.is_absolute() or '..' in path.parts:
                raise ValueError('Invalid published output owner: '+name)
            result[str(out/path)]=artifact_identity(out/path)
        return result

    def reuse(self, out):
        self.validated = False
        self.before = self.inputs()
        previous = read_receipt(self.path, 'context', 'inputs', 'outputs')
        # User-supplied search paths can add undeclared external headers/libs.
        external = any(os.environ.get(k) for k in (
            'CPATH', 'C_INCLUDE_PATH', 'CPLUS_INCLUDE_PATH', 'LIBRARY_PATH',
            'DYLD_LIBRARY_PATH', 'DYLD_FRAMEWORK_PATH'))
        if (not external and previous and previous.get('version') == 1 and
                previous['context'] == self.context() and
                previous['inputs'] == self.before and
                (out/'complete.stamp').is_file() and previous['outputs'] == self.outputs(out)):
            print(f'Provider finish: unchanged generation verified in {time.perf_counter()-self.started:.3f}s', flush=True)
            return True
        self.path.unlink(missing_ok=True)
        return False

    def record(self):
        # Called under the same publication lock, after the atomic exchange.
        # Production validated the snapshot immediately before publication.
        # Record that same snapshot: a later edit makes the next reuse check
        # miss. Rewalking every input here cannot improve reuse correctness.
        # Standalone callers without a publication validation still check.
        if not self.validated and self.inputs() != self.before:
            # Publication succeeded, but changing inputs cannot earn reuse.
            return
        record = dict(version=1, context=self.context(), inputs=self.before,
                      outputs=self.outputs(self.args.out))
        temporary = self.path.with_suffix('.tmp')
        temporary.write_text(json.dumps(record, separators=(',', ':'))+'\n')
        temporary.replace(self.path)

    def validate(self):
        """A persistent reader may accept only an unchanged source tree."""
        if self.before is None or self.inputs()!=self.before:
            raise ValueError('Provider inputs changed during compilation; generation not published')
        self.validated = True


def publish(out, worker, reuse=None, committed=None, outputs=None, relocations=None, receipts=None):
    """Run in an independent generation. Exceptions never change the published tree."""
    out = Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    with (out.parent / (out.name + '.publication.lock')).open('a') as lock:
        lock_file(lock)
        if os.name == 'nt':
            backup = out.with_name(out.name + '.swapping')
            if backup.exists():
                if out.exists():
                    shutil.rmtree(backup)
                else:
                    backup.rename(out)
        if reuse is not None and reuse(out):
            discard_previous(out)
            return
        stage = Path(tempfile.mkdtemp(prefix=out.name + '.pending-', dir=out.parent))
        try:
            files=None
            if outputs is not None:
                files=sorted(set(outputs)|{'publication-files.json'})
                if any(Path(name).is_absolute() or '..' in Path(name).parts for name in files):
                    raise ValueError('Publication output outside owned generation')
                # Command receipts are stage-local metadata, never portable
                # compilation evidence. Their possible paths are declared too.
                relocation_files=[*(files if relocations is None else relocations),
                                  *((name+'.receipt.json' for name in files) if receipts is None else receipts)]
            if out.exists():
                # APFS clone-on-write avoids hard links: compiler truncation must
                # never modify the previous generation's inodes.
                if files is not None:
                    previous_index=out/'publication-files.json'
                    previous_files=json.loads(previous_index.read_text()) if previous_index.exists() else files
                    copy_generation(out,stage,set(previous_files)&set(files))
                elif sys.platform == 'darwin':
                    subprocess.run(['cp', '-cR', str(out) + '/.', str(stage)], check=True)
                else:
                    shutil.copytree(out, stage, dirs_exist_ok=True)
                relocate(stage, out, stage,relocation_files if files is not None else None)
            if files is not None:
                (stage/'publication-files.json').write_text(json.dumps(files,separators=(',',':'))+'\n')
            worker(stage)
            relocate(stage, stage, out,relocation_files if files is not None else None)
            if out.exists():
                exchange(stage, out)
                previous = stage.with_name(stage.name.replace('.pending-', '.previous-', 1))
                journal=out.with_name(out.name+'.publication-garbage.json')
                owned=previous_generations(out)
                pending=journal.with_suffix('.pending')
                pending.write_text(json.dumps([*owned,str(previous)])+'\n')
                pending.replace(journal)
                stage.rename(previous)
            else:
                stage.rename(out)
        except BaseException as error:
            # Keep diagnostics and every last valid canonical byte untouched.
            (stage / 'publication-failure.json').write_text(json.dumps({
                'published': False, 'canonical': str(out),
                'error': str(error), 'type': type(error).__name__,
            }, indent=2) + '\n')
            print('Compiler outputs not published; diagnostics: ' + str(stage), file=sys.stderr)
            raise
        if committed is not None:
            committed()
        discard_previous(out)


def publish_sources(out, sources):
    """Install one validated source plan. Preserve timestamps of unchanged inputs."""
    if 'publication-files.json' in sources or any(
            Path(name).is_absolute() or '..' in Path(name).parts for name in sources):
        raise ValueError('Invalid compiler source plan')
    expected = sorted([*sources, 'publication-files.json'])

    def matches(root):
        index = root / 'publication-files.json'
        return (index.is_file() and json.loads(index.read_text()) == expected
                and all((root / name).is_file() and (root / name).read_bytes() == text.encode()
                        for name, text in sources.items()))

    def write(stage):
        for name, text in sources.items():
            write_if_changed(stage / name, text)

    # Plans already use final paths, and contain no compilation receipts.
    publish(out, write, reuse=matches, outputs=sources, relocations=(), receipts=())


if __name__ == '__main__':
    try:
        mode, registry, *arguments = sys.argv[1:]
        if mode == '--fingerprint-files':
            destination, = arguments
            fingerprint_files(Path(registry), Path(destination))
        elif mode in ('--approved-object', '--approved-object-check'):
            sys.exit(launch_object(Path(registry), arguments, check=mode == '--approved-object-check'))
        else:
            raise ValueError('expected approved-object or fingerprint-files mode')
    except (KeyError, OSError, RuntimeError, ValueError, StopIteration) as error:
        sys.exit(f'native-object: {error}')
