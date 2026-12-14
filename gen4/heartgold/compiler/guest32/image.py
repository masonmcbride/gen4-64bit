"""Image planning, guarded frontend batches and compiler transaction state."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import time
import threading

incremental__published_path = None
incremental__published_inputs = {}
incremental__published_lock = threading.Lock()

def incremental_digest(path):
    # A prepared test epoch can lend verified file facts to every consumer.
    # Changed filesystem identity always falls back to reading current bytes.
    global incremental__published_path, incremental__published_inputs
    published=os.environ.get('HEARTGOLD_INPUT_SNAPSHOT')
    if published:
        with incremental__published_lock:
            if published!=incremental__published_path:
                try:incremental__published_inputs=json.loads(Path(published).read_text())['inputs']
                except FileNotFoundError:incremental__published_inputs={}
                incremental__published_path=published
        previous=incremental__published_inputs.get(os.path.abspath(path))
        if previous is not None and tuple(previous['identity'])==incremental_file_identity(path):
            return previous['sha256']
    # LLVM libraries exceed 200 MB together. Stream them instead of allocating
    # a complete copy in each concurrently running Python interpreter.
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):h.update(chunk)
    return h.hexdigest()

def incremental_file_identity(path):
    s=Path(path).stat()
    return s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns

# Standalone clients can issue many commands without a batch tool snapshot.
# Share compiler bytes within this process, re-reading after any filesystem
# identity change. Source/header/output hashes retain their existing checks.
incremental__compiler_digests = {}
incremental__compiler_digest_lock = threading.Lock()

def incremental_compiler_digest(path):
    key=str(path)
    with incremental__compiler_digest_lock:
        before=incremental_file_identity(path)
        previous=incremental__compiler_digests.get(key)
        if previous is not None and previous[0]==before:
            return previous[1]
        sha=incremental_digest(path)
        if incremental_file_identity(path)!=before:
            raise ValueError('compiler changed while reading: '+key)
        if len(incremental__compiler_digests)>=128:incremental__compiler_digests.clear()
        incremental__compiler_digests[key]=(before,sha)
        return sha

def incremental_snapshot_tools(paths, *, epoch=None):
    if epoch is not None:
        result=epoch.fork()
        for path in paths:result.fingerprint(path)
        return result
    result={}
    for path in paths:
        path=str(path);before=incremental_file_identity(path);sha=incremental_digest(path)
        if incremental_file_identity(path)!=before:raise ValueError('compiler changed during snapshot: '+path)
        result[path]=(before,sha)
    return result
snapshot_tools = incremental_snapshot_tools
incremental_source_compiler_snapshot_tools = incremental_snapshot_tools

class incremental_InputEpoch(dict):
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
        return incremental_InputEpoch(shared=self)

    def _lock(self, operation, key):
        with self._locks_guard:
            slot=(operation,key)
            lock=self._locks.get(slot)
            if lock is None:
                lock=self._locks[slot]=threading.Lock()
            return lock

    def fingerprint(self, path):
        key = str(path)
        with self._lock('hash',key):
            previous = self.get(key) or self._observations.get(key)
            if previous is not None:
                self.setdefault(key,previous)
                return previous[1]
            identity = incremental_file_identity(key)
            sha = incremental_digest(key)
            if incremental_file_identity(key) != identity:
                raise ValueError('input changed while reading: '+key)
            observed = (identity, sha)
            if self._observations.setdefault(key,observed)!=observed or self.setdefault(key, observed) != observed:
                raise ValueError('input changed between compiler workers: '+key)
            return sha

    def resolve(self, path):
        key = str(path)
        with self._lock('path',key):
            previous = self.paths.get(key) or self._resolutions.get(key)
            if previous is not None:
                self.paths.setdefault(key,previous)
                return previous[1]
            identity = incremental_file_identity(key)
            resolved = Path(path).resolve()
            if incremental_file_identity(key) != identity:
                raise ValueError('input path changed while resolving: '+key)
            observed = (identity, resolved)
            if self._resolutions.setdefault(key,observed)!=observed or self.paths.setdefault(key, observed) != observed:
                raise ValueError('input path changed between compiler workers: '+key)
            return resolved

    def verify_paths(self):
        for path, (identity, resolved) in self.paths.items():
            if incremental_file_identity(path) != identity or Path(path).resolve() != resolved:
                raise ValueError('input path changed during image compilation: '+path)

    def verify_fingerprints(self,kind):
        for path,observed in self.items():
            identity,sha=observed
            with self._lock('hash',path):
                if incremental_file_identity(path)!=identity:
                    raise ValueError(kind+' changed during image compilation: '+path)
                # First acceptance validates content. Later consumers borrow
                # that proof only while inode/device/size/mtime/ctime all match.
                if self._verified.get(path)!=observed:
                    if incremental_digest(path)!=sha or incremental_file_identity(path)!=identity:
                        raise ValueError(kind+' changed during image compilation: '+path)
                    self._verified[path]=observed
                if self._observations.setdefault(path,observed)!=observed:
                    raise ValueError(kind+' changed between input scopes: '+path)
InputEpoch = incremental_InputEpoch
incremental_source_compiler_InputEpoch = incremental_InputEpoch


def incremental_verify_tools(tools, kind='compiler'):
    if isinstance(tools, incremental_InputEpoch):
        tools.verify_paths()
        tools.verify_fingerprints(kind)
        return
    for path,(identity,sha) in tools.items():
        if incremental_file_identity(path)!=identity or incremental_digest(path)!=sha or incremental_file_identity(path)!=identity:
            raise ValueError(kind+' changed during image compilation: '+path)
verify_tools = incremental_verify_tools
incremental_source_compiler_verify_tools = incremental_verify_tools


def incremental_dependency_paths(text):
    """Keep Make escaping, with a linear native fast path for plain paths."""
    _, separator, body = text.replace('\\\n', '').partition(':')
    if not separator:
        raise ValueError('compiler depfile lacks a target separator')
    # For ASCII without shell quoting or escapes, split and shlex have exactly
    # the same token boundaries. Exotic filenames retain the original parser.
    if body.isascii() and not any(char in body for char in ('\\', "'", '"', '\v', '\f', '\x1c', '\x1d', '\x1e', '\x1f')):
        return body.split()
    return shlex.split(body)
incremental_source_compiler_dependency_paths = incremental_dependency_paths


class incremental_Pending:
    """One validated, declared command awaiting execution or batch submission."""
    def __init__(self, command, finish):
        self.command, self.finish = command, finish

    def execute(self, timeout=None):
        started = time.perf_counter()
        result = subprocess.run(self.command, capture_output=True, text=True,
                                **({'timeout':timeout} if timeout is not None else {}))
        return self.finish(result, time.perf_counter()-started)
incremental_source_compiler_Pending = incremental_Pending


def incremental_prepare(command, outputs, inputs=(), depfile=None, virtual_files=None, tool_snapshot=None, input_snapshot=None, resolved_paths=None):
    """Cache only successful commands, validating outputs as well as inputs.

    A failed command never receives a receipt. Existing successful outputs are
    not enough to bypass changed source, headers, compiler or ABI contracts.
    """
    started = time.perf_counter()
    epoch = input_snapshot if isinstance(input_snapshot, incremental_InputEpoch) else None
    def input_digest(path):
        if tool_snapshot is not None and str(path)==command[0]:
            identity,sha=tool_snapshot
            if incremental_file_identity(path)!=identity:raise ValueError('compiler changed: '+str(path))
            return sha
        if epoch is not None:
            return epoch.fingerprint(path)
        if input_snapshot is not None:
            key=str(path);identity=incremental_file_identity(path)
            previous=input_snapshot.get(key)
            if previous is not None:
                if previous[0]!=identity:raise ValueError('input changed during image compilation: '+key)
                return previous[1]
            sha=incremental_digest(path)
            if incremental_file_identity(path)!=identity:raise ValueError('input changed while reading: '+key)
            if input_snapshot.setdefault(key,(identity,sha))!=(identity,sha):
                raise ValueError('input changed between compiler workers: '+key)
            return sha
        if str(path)==command[0]:
            return incremental_compiler_digest(path)
        return incremental_digest(path)
    environment = {key: os.environ.get(key) for key in (
        'SDKROOT', 'MACOSX_DEPLOYMENT_TARGET', 'CPATH', 'C_INCLUDE_PATH',
        'CPLUS_INCLUDE_PATH', 'LIBRARY_PATH')}
    outputs = list(map(Path, outputs))
    receipt = outputs[0].with_name(outputs[0].name+'.receipt.json')
    dependencies = [Path(command[0]), *map(Path, inputs)]
    def resolved(path):
        if epoch is not None:
            return epoch.resolve(path)
        if resolved_paths is None:
            return Path(path).resolve()
        key=str(path);identity=incremental_file_identity(path)
        previous=resolved_paths.get(key)
        if previous is not None and previous[0]==identity:
            return previous[1]
        value=Path(path).resolve()
        resolved_paths[key]=(identity,value)
        return value
    virtual_files={str(resolved(k)):Path(v) for k,v in (virtual_files or {}).items()}
    def effective(paths):
        if not virtual_files:return list(map(Path,paths))
        return [virtual_files.get(str(resolved(p)),Path(p)) for p in paths]
    def compiler_dependencies():
        return list(map(Path,incremental_dependency_paths(Path(depfile).read_text())))
    previous = json.loads(receipt.read_text()) if receipt.exists() else None
    if (previous and previous['command'] == command and
        previous.get('environment') == environment and previous.get('directory') == str(Path.cwd())):
        try:
            if virtual_files and depfile:
                # Clang's depfile keeps canonical virtual paths when VFS uses
                # use-external-name:false. Hash the effective bytes, not the
                # unchanged upstream header hidden behind those paths. Ignore
                # unrelated files from older coarse VFS receipts.
                dependencies=effective([*dependencies,*compiler_dependencies()])
            else:
                dependencies.extend(map(Path, previous['inputs']))
            current = {str(p): input_digest(p) for p in dependencies}
            matches=(all(previous['inputs'].get(k)==v for k,v in current.items())
                     if virtual_files else current==previous['inputs'])
            if (matches and
                {str(p): incremental_digest(p) for p in outputs} == previous['outputs']):
                result = subprocess.CompletedProcess(command, 0, previous['stdout'], previous['stderr'])
                result.cache_hit = True
                result.execution_seconds = 0.0
                result.validation_seconds = time.perf_counter()-started
                result.wall_seconds = result.validation_seconds
                return result
        except FileNotFoundError:
            pass
    dependencies = [Path(command[0]), *map(Path, inputs)]
    # Invalidate before invoking a command that might partially overwrite output.
    receipt.unlink(missing_ok=True)
    before = {str(p): input_digest(p) for p in effective(dependencies)}
    validation_seconds = time.perf_counter()-started
    def finish(result, execution_seconds):
        receipt_started = time.perf_counter()
        if result.returncode == 0:
            if any(input_digest(p) != sha for p, sha in before.items()):
                raise ValueError('input changed during declared compilation')
            paths = [*dependencies, *(compiler_dependencies() if depfile else [])]
            record = dict(command=command, environment=environment, directory=str(Path.cwd()),
                          inputs={str(p): input_digest(p) for p in effective(paths)},
                          outputs={str(p): incremental_digest(p) for p in outputs},
                          stdout=result.stdout, stderr=result.stderr)
            receipt.write_text(json.dumps(record, sort_keys=True)+'\n')
        result.cache_hit = False
        result.execution_seconds = execution_seconds
        result.validation_seconds = validation_seconds
        result.wall_seconds = validation_seconds+execution_seconds+time.perf_counter()-receipt_started
        return result
    return incremental_Pending(command, finish)
incremental_source_compiler_prepare = incremental_prepare


def incremental_run(*args, **kwargs):
    result = incremental_prepare(*args, **kwargs)
    return result.execute() if isinstance(result, incremental_Pending) else result
run_incremental = incremental_run


import ctypes
import shutil
import stat
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'common/overlays'))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'common/compiler'))
from assembly import integer, parse, raw_layout

incremental__clone=None
if sys.platform=='darwin':
    _libc=ctypes.CDLL(None,use_errno=True)
    incremental__clone=getattr(_libc,'clonefile',None)
    if incremental__clone is not None:
        incremental__clone.argtypes=(ctypes.c_char_p,ctypes.c_char_p,ctypes.c_int)
        incremental__clone.restype=ctypes.c_int
incremental__lock=threading.Lock()
incremental__stats=dict(files=0,clones=0,fallback_copies=0,seconds=0.)


def incremental_copy_artifact(source,destination):
    source,destination=Path(source),Path(destination)
    started=time.perf_counter()
    # A successful clone creates a complete new file atomically. Fresh cold
    # outputs need no temporary name, failed unlinks or subsequent rename.
    if incremental__clone is not None and not source.is_symlink() and incremental__clone(os.fsencode(source),os.fsencode(destination),0)==0:
        with incremental__lock:
            incremental__stats['files']+=1;incremental__stats['clones']+=1;incremental__stats['seconds']+=time.perf_counter()-started
        return
    temporary=destination.with_name(destination.name+'.artifact-pending')
    temporary.unlink(missing_ok=True)
    cloned=False
    try:
        if incremental__clone is not None and not source.is_symlink():
            cloned=incremental__clone(os.fsencode(source),os.fsencode(temporary),0)==0
        if not cloned:
            temporary.unlink(missing_ok=True)
            shutil.copyfile(source,temporary)
        os.replace(temporary,destination)
    finally:
        temporary.unlink(missing_ok=True)
    with incremental__lock:
        incremental__stats['files']+=1;incremental__stats['clones']+=cloned;incremental__stats['fallback_copies']+=not cloned
        incremental__stats['seconds']+=time.perf_counter()-started


def incremental_statistics():
    with incremental__lock:return dict(incremental__stats,scope='Cumulative copy actions in this process; summed seconds may overlap')


def incremental_copy_generation(source_root, destination_root, names):
    """Copy an explicitly owned generation; never enumerate source directories.

    Fresh staging paths need no per-file replacement transaction. A failure
    leaves only unpublished staging bytes. Files remain independent APFS clones
    or portable copies; symlinks retain the previous publisher's semantics.
    """
    from concurrent.futures import ThreadPoolExecutor
    source_root,destination_root=Path(source_root),Path(destination_root)
    names=sorted({Path(name) for name in names})
    if any(name.is_absolute() or '..' in name.parts for name in names):
        raise ValueError('Generation file outside declared root')
    directories={parent for name in names for parent in name.parents if parent!=Path('.')}
    for directory in sorted(directories,key=lambda p:(len(p.parts),str(p))):
        (destination_root/directory).mkdir(exist_ok=True)
    def copy(name):
        source,destination=source_root/name,destination_root/name
        try:mode=source.lstat().st_mode
        except FileNotFoundError:return
        if stat.S_ISLNK(mode):
            destination.symlink_to(os.readlink(source))
        elif stat.S_ISREG(mode):
            if incremental__clone is not None and incremental__clone(os.fsencode(source),os.fsencode(destination),0)==0:
                return
            shutil.copy2(source,destination)
        else:
            raise ValueError('Unsupported generation file: '+str(source))
    if names:
        with ThreadPoolExecutor(max_workers=min(4,len(names))) as pool:
            list(pool.map(copy,names))


import fcntl
import tempfile


def incremental_exchange(left, right):
    """Exchange complete directories atomically; fail closed without OS support."""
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


def incremental_relocate(directory, old, new, files=None):
    """Rebase generated text, never object bytes; invalidate compilation receipts.

    Receipts hash effective source and ABI bytes. Rewriting their paths cannot
    establish those hashes, so the next invocation must validate by rebuilding.
    """
    old_bytes,new_bytes=os.fsencode(old),os.fsencode(new)
    if files is not None:
        text_extensions={'.json','.ll','.c','.d','.log','.txt','.rsp','.tbd'}
        for name in files:
            path=directory/name
            if path.name.endswith('.receipt.json'):
                path.unlink(missing_ok=True)
            elif path.suffix in text_extensions:
                try:mode=path.lstat().st_mode
                except FileNotFoundError:continue
                if not stat.S_ISREG(mode):continue
                data=path.read_bytes()
                if old_bytes in data:path.write_bytes(data.replace(old_bytes,new_bytes))
        return
    pending=[os.fspath(directory)]
    text_extensions={'.json','.ll','.c','.d','.log','.txt','.rsp','.tbd'}
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path);continue
                receipt=entry.name.endswith('.receipt.json')
                if not receipt and os.path.splitext(entry.name)[1] not in text_extensions:continue
                if not entry.is_file(follow_symlinks=False):continue
                if receipt:os.unlink(entry.path);continue
                with open(entry.path,'rb') as stream:data=stream.read()
                if old_bytes in data:
                    with open(entry.path,'wb') as stream:stream.write(data.replace(old_bytes,new_bytes))


def incremental_require_successful_compilations(results):
    failed=[r['member'] for r in results
            if not (r['compiled'] or r.get('hardware_adapted')) and r.get('attempted',True)]
    if failed:
        raise ValueError('Failed compilations cannot be published: '+str(sorted(failed)))


def incremental_previous_generations(out):
    journal=out.with_name(out.name+'.publication-garbage.json')
    if journal.exists():return json.loads(journal.read_text())
    # One-time adoption for workspaces created before explicit ownership.
    # An empty journal is retained after cleanup; normal builds never enumerate.
    with os.scandir(out.parent) as entries:
        return [entry.path for entry in entries
                if entry.name.startswith(out.name+'.previous-')
                and entry.is_dir(follow_symlinks=False)]


def incremental_discard_previous(out):
    """Called under the publication lock, after a successful commit or reuse."""
    journal=out.with_name(out.name+'.publication-garbage.json')
    for name in incremental_previous_generations(out):
        previous=Path(name)
        if previous.parent!=out.parent or not previous.name.startswith(out.name+'.previous-'):
            raise ValueError('Invalid publication cleanup owner: '+str(previous))
        if previous.is_dir() and not previous.is_symlink():
            shutil.rmtree(previous)
    temporary=journal.with_suffix('.pending')
    temporary.write_text('[]\n');temporary.replace(journal)


def incremental_publish(out, worker, reuse=None, committed=None, outputs=None, relocations=None, receipts=None):
    """Run in an independent generation. Exceptions never change the published tree."""
    out = Path(out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    with (out.parent / (out.name + '.publication.lock')).open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if reuse is not None and reuse(out):
            incremental_discard_previous(out)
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
                    incremental_copy_generation(out,stage,set(previous_files)&set(files))
                elif sys.platform == 'darwin':
                    subprocess.run(['cp', '-cR', str(out) + '/.', str(stage)], check=True)
                else:
                    shutil.copytree(out, stage, dirs_exist_ok=True)
                incremental_relocate(stage, out, stage,relocation_files if files is not None else None)
            if files is not None:
                (stage/'publication-files.json').write_text(json.dumps(files,separators=(',',':'))+'\n')
            worker(stage)
            incremental_relocate(stage, stage, out,relocation_files if files is not None else None)
            if out.exists():
                incremental_exchange(stage, out)
                previous = stage.with_name(stage.name.replace('.pending-', '.previous-', 1))
                journal=out.with_name(out.name+'.publication-garbage.json')
                owned=incremental_previous_generations(out)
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
            print('Closure not published; diagnostics: ' + str(stage), file=sys.stderr)
            raise
        if committed is not None:
            committed()
        incremental_discard_previous(out)




def incremental_identity(path):
    try:
        s = os.stat(path)
    except FileNotFoundError:
        return None
    return [s.st_dev, s.st_ino, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def incremental_tree(root):
    result = {}
    if not root.exists():
        return {str(root): None}
    for directory, dirs, files in os.walk(root, followlinks=True):
        dirs[:] = sorted(d for d in dirs if d not in ('.git', '__pycache__', 'build'))
        for name in sorted(files):
            if name.endswith('.pyc'):
                continue
            path = os.path.join(directory, name)
            result[path] = incremental_identity(path)
    return result


class incremental_TreeInventory:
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
                incremental_identity(path)==before for path,before in self.directories.items()):
            return {path:incremental_identity(path) for path in self.paths}
        directories={};result={};pending=[self.root]
        if not os.path.exists(self.root):
            directories[self.root]=None;result[self.root]=None;pending=[]
        while pending:
            directory=pending.pop()
            # Capture before enumeration so a concurrent addition cannot be
            # hidden by taking a newer directory identity after listing.
            directories[directory]=incremental_identity(directory)
            with os.scandir(directory) as entries:
                for entry in entries:
                    if entry.is_dir():
                        if entry.name not in ('.git','__pycache__','build'):
                            pending.append(entry.path)
                    elif not entry.name.endswith('.pyc'):
                        result[entry.path]=incremental_identity(entry.path)
        self.directories=directories;self.paths=tuple(result)
        return result


class incremental_FinishCache:
    def __init__(self, args, root):
        self.args, self.root = args, root
        self.path = args.out.with_name(args.out.name + '.finish-receipt.json')
        self.started = time.perf_counter()
        self.before = None
        self.validated = False
        self.input_trees = {}

    def inputs(self):
        a = self.args
        paths = [self.root/'CMakeLists.txt', provider_plan_LOCK, a.provider_plan, a.lowerer,
                 a.codegen, Path(a.compiler), Path(sys.executable),
                 Path('/usr/bin/otool'), Path('/usr/bin/xcrun')]
        paths += [a.llvm_bin/name for name in ('clang', 'llvm-ar', 'llvm-nm')]
        contract = a.build/'guest32-compiler/codegen-inputs.json'
        paths.append(contract)
        if contract.exists():
            paths.extend(map(Path, json.loads(contract.read_text())['libraries']))
        runtime_inputs=a.build/'guest32-runtime-inputs.txt'
        paths.append(runtime_inputs)
        paths.append(a.build/'guest32-publication-outputs.txt')
        paths.append(a.build/'native-graph/source-records.json')
        if runtime_inputs.exists():
            paths.extend(map(Path,runtime_inputs.read_text().splitlines()))
        registry = a.build/'native-overlays/provider-registry.json'
        paths.append(registry)
        if registry.exists():
            paths.extend(Path(d['artifact']) for d in json.loads(registry.read_text())['definitions']
                         if d['image_owner'] == 'main' and d['abi_representation'] == 'native-arm64')
        result = {str(p): incremental_identity(p) for p in paths}
        # Full source/recipe trees are conservative, including new headers and
        # source-selection contracts; stable backend caches are not inputs.
        for directory in (a.game, self.root, self.root.parent/'common', a.build/'include',
                          a.build/'generated/files', a.image_root,
                          *(a.build/('guest32-'+n) for n in ('account', 'crc', 'std', 'mi'))):
            inventory=self.input_trees.get(directory)
            if inventory is None:
                inventory=self.input_trees[directory]=incremental_TreeInventory(directory)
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
        if not owned.exists():return incremental_tree(out)  # legacy generations / fixtures
        result={str(owned):incremental_identity(owned)}
        for name in json.loads(owned.read_text()):
            path=Path(name)
            if path.is_absolute() or '..' in path.parts:
                raise ValueError('Invalid published output owner: '+name)
            result[str(out/path)]=incremental_identity(out/path)
        return result

    def reuse(self, out):
        self.validated = False
        self.before = self.inputs()
        try:
            previous = json.loads(self.path.read_text())
        except (OSError, ValueError):
            previous = None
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

from bisect import bisect_left, bisect_right


def incremental_source_compiler_contract(tool):
    tool=Path(tool).resolve();path=tool.with_name('codegen-inputs.json')
    data=json.loads(path.read_text())
    if data.get('version')!=1 or len(data.get('libraries',[]))!=2:
        raise ValueError('Invalid declared source compiler library inputs')
    return data,[tool,path,*map(Path,data['libraries'])]


def incremental_source_compiler_run(jobs, workspace, tool, *, workers, directory=None, trace=False):
    """No input/output reuse here: every requested action really compiles."""
    workspace=Path(workspace);workspace.mkdir(parents=True,exist_ok=True)
    request,report=workspace/'frontend-jobs.json',workspace/'frontend-report.json'
    payload=dict(workers=workers,jobs=jobs)
    trace_path=workspace/'frontend-time-trace.json'
    if trace:payload.update(trace=str(trace_path),trace_granularity=1000)
    request.write_text(json.dumps(payload)+'\n');report.unlink(missing_ok=True)
    started=time.perf_counter()
    command=[str(tool),'--frontend',str(request),str(report)]
    resources=workspace/'frontend-resources.txt'
    if os.environ.get('HEARTGOLD_RUN_TRACE'):
        command=['/usr/bin/time','-l','-o',str(resources),*command]
    result=subprocess.run(command,
                          cwd=directory,capture_output=True,text=True)
    elapsed=time.perf_counter()-started
    (workspace/'frontend-batch.log').write_text(result.stdout+result.stderr)
    if result.returncode:
        raise ValueError('Source frontend batch failed:\n'+result.stdout+result.stderr)
    data=json.loads(report.read_text());rows=data['jobs']
    if len(rows)!=len(jobs) or any(r['output']!=j['output'] for r,j in zip(rows,jobs)):
        raise ValueError('Incomplete source frontend batch report')
    return rows,dict(compiler_batch_seconds=elapsed,
        driver_expansions=data['driver_expansions'],jobs=len(jobs),
        resources=str(resources) if os.environ.get('HEARTGOLD_RUN_TRACE') else None,
        trace=str(trace_path) if trace else None)


def incremental_source_compiler_split_trace(path, jobs):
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


def incremental_source_compiler_compile_shared(command, output, build, *, inputs, depfile, virtual_files, **validation):
    """Emit identical guest frontends once, retaining each image's own receipt.

    Only output locations and equivalent private VFS locations are normalized.
    Target/language flags, working directory, environment, tools and transitive
    dependency contents still participate in the ordinary receipt validation.
    """
    import fcntl
    import hashlib
    import subprocess
    import time
    Pending = globals()['incremental_Pending']
    prepare = globals()['incremental_prepare']
    run = globals()['incremental_run']
    started = time.perf_counter()
    operation = prepare(command, [output], inputs=[*inputs,*virtual_files.values()], depfile=depfile,
                        virtual_files=virtual_files, **validation)
    if not isinstance(operation, Pending):
        operation.shared_frontend_hit = False
        return operation
    normalized = list(command)
    for flag in ('-o', '-MF'):
        normalized[normalized.index(flag)+1] = flag + ':output'
    overlay = None
    if '-ivfsoverlay' in normalized:
        index = normalized.index('-ivfsoverlay')+1
        overlay = json.loads(Path(command[index]).read_text())
        expected = dict(version=0, roots=[dict(type='file', name=name,
            **{'external-contents':str(path), 'use-external-name':False})
            for name,path in virtual_files.items()])
        if overlay != expected:
            # Unknown VFS semantics keep the original compile path.
            return operation.execute()
        normalized[index] = '-ivfsoverlay:private'
    virtual = [(name, Path(path).read_bytes()) for name,path in virtual_files.items()]
    key = hashlib.sha256(json.dumps([normalized, str(Path.cwd()),
        [(name, hashlib.sha256(data).hexdigest()) for name,data in virtual]],
        sort_keys=True).encode()).hexdigest()
    directory = Path(build)/'guest32-frontend'/key
    directory.mkdir(parents=True, exist_ok=True)
    def write_bytes(path, data):
        if not path.exists() or path.read_bytes() != data:
            pending = path.with_name(path.name+'.pending')
            pending.write_bytes(data)
            pending.replace(path)
    with (directory/'compile.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        shared_command = list(command)
        shared_ir, shared_dep = directory/'guest.bc', directory/'guest.d'
        shared_command[shared_command.index('-o')+1] = str(shared_ir)
        shared_command[shared_command.index('-MF')+1] = str(shared_dep)
        shared_virtual = {}
        shared_inputs = list(inputs)
        if overlay is not None:
            for i, (name, data) in enumerate(virtual):
                path = directory/f'virtual-{i}'
                write_bytes(path, data)
                shared_virtual[name] = path
                overlay['roots'][i]['external-contents'] = str(path)
            overlay_path = directory/'frontend.json'
            write_bytes(overlay_path, json.dumps(overlay).encode())
            shared_command[shared_command.index('-ivfsoverlay')+1] = str(overlay_path)
            shared_inputs.append(overlay_path)
        result = run(shared_command, [shared_ir], inputs=shared_inputs,
                     depfile=shared_dep, virtual_files=shared_virtual, **validation)
        if result.returncode == 0:
            write_bytes(Path(output), shared_ir.read_bytes())
            # Compiler prerequisites retain original virtual names. Each image
            # owns its depfile target and its normal content-validated receipt.
            _, separator, prerequisites = shared_dep.read_text().partition(':')
            if not separator:
                raise ValueError('shared frontend depfile lacks a target')
            target = str(output).replace('\\','\\\\').replace(' ','\\ ').replace('#','\\#').replace('$','$$')
            write_bytes(Path(depfile), (target+':'+prerequisites).encode())
        reused = result.cache_hit
        result = operation.finish(subprocess.CompletedProcess(command, result.returncode,
            result.stdout, result.stderr), result.execution_seconds)
        result.shared_frontend_hit = reused
        result.wall_seconds = time.perf_counter()-started
        return result


from collections import Counter
from dataclasses import dataclass, field
import functools
import re


incremental_source_compiler_TRIVIA = re.compile(r'\A(?:\s+|/\*[\s\S]*?\*/|//[^\n]*(?:\n|\Z)|\#[ \t]*line[^\n]*(?:\n|\Z))*')
incremental_source_compiler_INCLUDE = re.compile(r'\#[ \t]*include[ \t]+(?:"([^"\n]+)"|<([^>\n]+)>)')
incremental_source_compiler_ENVIRONMENT = ('SDKROOT', 'MACOSX_DEPLOYMENT_TARGET', 'CPATH',
               'C_INCLUDE_PATH', 'CPLUS_INCLUDE_PATH', 'LIBRARY_PATH')


def incremental_source_compiler_compiler_workers():
    # Full-corpus probes on Apple Silicon show no native benefit beyond eight
    # workers, while the guest frontend and backend both improve from four.
    return min(8, os.cpu_count() or 1)


def incremental_source_compiler_guarded_header(contents):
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


def incremental_source_compiler_without_forced_includes(flags):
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
class incremental_source_compiler_Prefix:
    flags: tuple
    directory: str
    header: str | None
    language: str
    key: str
    lock: object = field(default_factory=threading.Lock)
    result: object = None


class incremental_source_compiler_PrefixSession:
    def __init__(self, root, jobs, *, virtual_files=None, minimum_uses=4, input_epoch=None):
        self.root = Path(root).resolve()
        self.virtual = {str(Path(k).resolve()): str(Path(v).resolve())
                        for k, v in (virtual_files or {}).items()}
        self.environment = {key: os.environ.get(key) for key in incremental_source_compiler_ENVIRONMENT}
        self.events, self.tools = [], {}
        self.inputs = incremental_source_compiler_InputEpoch() if input_epoch is None else input_epoch
        # Depfiles repeat the same header paths across hundreds of clients.
        # Preserve symlink-aware resolution, once per spelling per session.
        self.resolve = functools.lru_cache(maxsize=None)(
            lambda directory, name: (Path(directory)/name).resolve())
        self.requests, candidates, counts = {}, {}, Counter()
        self.io_lock = threading.Lock()
        for flags, source, directory in jobs:
            flags, source, directory = tuple(map(str, flags)), str(source), str(directory)
            language = 'c++' if Path(source).suffix in ('.cc', '.cpp') else 'c'
            # Explicit language/preamble/module modes need their own contracts.
            if any(v in ('-x', '-imacros', '-include-pch', '-fmodules') for v in flags):
                continue
            _, forced = incremental_source_compiler_without_forced_includes(flags)
            header = self.first_header(flags, source, directory)
            choices = []
            for selected in ([header, None] if header else [None]):
                if selected is None and not forced:
                    continue
                data = (flags, directory, selected, language, self.environment)
                key = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
                counts[key] += 1
                candidates.setdefault(key, incremental_source_compiler_Prefix(flags, directory, selected, language, key))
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
        match = incremental_source_compiler_INCLUDE.match(text, incremental_source_compiler_TRIVIA.match(text).end())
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
            if incremental_source_compiler_guarded_header(contents):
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
                self.tools.update(incremental_source_compiler_snapshot_tools([command[0]]))
        epoch_start = time.time_ns()
        result = subprocess.run(command, cwd=prefix.directory, capture_output=True, text=True)
        reason, inputs = None, ()
        if result.returncode:
            reason = 'prefix_compilation_failed'
        else:
            paths = [str(self.resolve(prefix.directory, name))
                     for name in incremental_source_compiler_dependency_paths(dep.read_text())]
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
                    for path, snapshot in incremental_source_compiler_snapshot_tools(paths).items():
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
        flags, _ = incremental_source_compiler_without_forced_includes(prefix.flags)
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
        paths = {name for name in incremental_source_compiler_dependency_paths(text)
                 if not os.path.join(str(directory), name).startswith(private)}
        paths.update(map(str, prefix_inputs))
        def escape(value):
            return value.replace('\\', '\\\\').replace(' ', '\\ ').replace('#', '\\#').replace('$', '$$')
        paths=sorted(paths)
        depfile.write_text(text.partition(':')[0]+': '+' '.join(map(escape, paths))+'\n')
        return paths

    def prepare(self, command, outputs, *, inputs, depfile, prefix_inputs, **validation):
        # A freshly rebuilt prefix can discover a new dependency (for example
        # an optional header that now exists). Validate that current set on a
        # cache hit, without listing every header twice in cold receipts. The
        # session's verify() guards prefix inputs across the whole transaction.
        first = Path(outputs[0])
        cached = first.with_name(first.name+'.receipt.json').exists()
        current_prefix_inputs = prefix_inputs if cached else ()
        operation = incremental_source_compiler_prepare(command, outputs,
                            inputs=[*inputs, *current_prefix_inputs, str(Path(__file__).resolve())],
                            depfile=depfile, **validation)
        if not isinstance(operation, incremental_source_compiler_Pending):
            return operation
        directory = Path.cwd()
        def finish(result, seconds):
            if not result.returncode and prefix_inputs:
                self.rewrite_dependencies(depfile, prefix_inputs, directory)
            return operation.finish(result, seconds)
        return incremental_source_compiler_Pending(command, finish)

    def run(self, command, outputs, **validation):
        operation = self.prepare(command, outputs, **validation)
        return operation.execute() if isinstance(operation, incremental_source_compiler_Pending) else operation

    def verify(self):
        incremental_source_compiler_verify_tools(self.tools)
        incremental_source_compiler_verify_tools(self.inputs, kind='header prefix input')

    def report(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(dict(
            policy='Fresh, per-session target-specific AST prefixes; no prior build reuse.',
            requested_jobs=len(self.requests), eligible_jobs=sum(p is not None for p in self.requests.values()),
            dependency_path_cache=self.resolve.cache_info()._asdict(),
            prefix_compilations=len(self.events), events=self.events,
            caveat='Prefix intervals overlap and cannot be summed as elapsed time.'), indent=2)+'\n')

import fnmatch


def incremental_frontend_cxx_flags(game, member):
    """Honor the original build's exception policy, including per-member rules."""
    common=(game/'common.mk').read_text()
    if not re.search(r'(?m)^EXCCFLAGS\s*:=\s*-Cpp_exceptions off\s*$',common):
        raise ValueError('unproved original default C++ exception policy')
    enabled=False;matches=[]
    for line in (game/'Makefile').read_text().splitlines():
        line=line.split('#',1)[0].strip()
        if not re.search(r'EXCCFLAGS\s*[:+?]?=',line):continue
        rule=re.fullmatch(r'(.+?):\s*(?:private\s+)?EXCCFLAGS\s*:?=\s*-Cpp_exceptions\s+(on|off)',line)
        if not rule:raise ValueError('unsupported original per-member exception rule: '+line)
        for pattern in rule[1].split():
            if not pattern.startswith('$(BUILD_DIR)/'):raise ValueError('unknown original target pattern')
            if fnmatch.fnmatchcase(member,pattern.removeprefix('$(BUILD_DIR)/')):matches.append(rule[2])
    if len(set(matches))>1:raise ValueError('conflicting original C++ exception policies')
    if matches:enabled=matches[-1]=='on'
    return ['-std=gnu++98','-fexceptions' if enabled else '-fno-exceptions']


def incremental_frontend_private_overlay(game, out, records):
    """Reuse approved declaration-only adaptations without native layouts."""
    from native_sources import PRIVATE_FUNCTIONS,guest32_frontend,write_if_changed,GUEST32_PRISTINE_COMPAT
    paths=set()
    for record in records:
        if record['source'] in PRIVATE_FUNCTIONS:
            paths.update((record['source'],PRIVATE_FUNCTIONS[record['source']][0]))
    approved={
        'lib/NitroSDK/src/mic.c',
        'lib/NitroSDK/src/rtc/rtc_api.c',
        'lib/src/nitrocrypto_rc4_fast.c',
        'src/comm_state.c',
        'lib/include/nitro/os/thread.h',
        *GUEST32_PRISTINE_COMPAT,
    }
    selected={r['source'] for r in records}
    paths.update(selected & approved)
    if 'lib/NitroSDK/src/os/os_thread.c' in selected:
        paths.add('lib/include/nitro/os/thread.h')
    roots=[]
    for relative in sorted(paths):
        source=game/relative;target=out/'frontend'/relative
        write_if_changed(target,guest32_frontend(relative,source.read_text(),game))
        roots.append({'type':'file','name':str(source),'external-contents':str(target),'use-external-name':False})
    if not roots:return [],{}
    overlay=out/'frontend.json';write_if_changed(overlay,json.dumps(dict(version=0,roots=roots)))
    return ['-ivfsoverlay',str(overlay)],{r['name']:r['external-contents'] for r in roots}


def incremental_frontend_flags(game, build):
    # The original sources use block-scoped for declarations. GNU89 accepts the
    # syntax but puts repeated loop variables in one scope. Preserve the existing
    # header inline definition convention independently of C99 loop scoping.
    return ['-target','armv5-apple-darwin','-ffreestanding','-fno-builtin',
            '-fsigned-char','-fno-short-enums','-std=gnu99','-fgnu89-inline',
            '-Wno-error=implicit-function-declaration','-Wno-error=implicit-int',
            '-Wno-error=incompatible-pointer-types','-DSDK_ARM9','-DSDK_CODE_ARM',
            '-DSDK_FINALROM','-DHEARTGOLD','-DENGLISH',
            *['-I'+str(d) for d in (build/'include',game/'include',game/'include/library',
                                  game/'lib/include',game/'lib/NitroSDK/include',game/'files',build/'generated/files')],
            '-fmacro-prefix-map='+str(game)+'=.',
            '-O0','-g','-Xclang','-disable-O0-optnone','-Xclang','-disable-llvm-passes']


"""Manifest-complete original guest compilation; never drops failed members."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from collections import Counter, defaultdict, deque

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'compiler'))
from native_image_graph import parse_manifest, source_record, source_records

def compiler_catalog(catalog, *, direct_calls_only=False):
    """Serialize Image::read's inputs without discovery-only proof metadata.

    Keep every code identity and registration edge: this is a representation
    change, not a reachability filter. The complete catalog remains authoritative
    for planning, diagnostics, overlays and publication checks.
    """
    fields = ('address key name source native params return varargs local '
        'sign_return address_taken definition coalesce returns_twice noreturn '
        'executable overlay_owner return_hook return_arguments used_flat'.split())
    if direct_calls_only:
        # Only indirectDispatcher consumes this field. Its compiler guard
        # rejects this view if an indirect call ever reaches lowering.
        fields.remove('executable')
    # Field names are shared by all rows. The presence mask distinguishes an
    # absent optional field from an explicit null (which the reader may reject).
    rows = [[sum(1 << i for i, key in enumerate(fields) if key in code),
             *[code.get(key) for key in fields]] for code in catalog['codes']]
    return json.dumps(dict(code_fields=fields, codes=rows,
        direct_calls_only=direct_calls_only,
        dispatch_owners=catalog.get('dispatch_owners',{}),dispatcher_image=catalog.get('dispatcher_image',''),
        register_edges=catalog.get('register_edges', [])),
        separators=(',', ':')) + '\n'

def dispatch_type(t):
    if t=='ptr':return 'i32'
    if isinstance(t,str):return t
    if 'array' in t:return '['+str(t['array'])+':'+dispatch_type(t['element'])+']'
    if 'struct' in t:return '{'+','.join(map(dispatch_type,t['struct']))+'}'
    raise ValueError('unsupported indirect dispatch type: '+repr(t))

def dispatch_owners(members):
    def flatten(t):
        if isinstance(t,dict) and 'array' in t:
            return [v for _ in range(t['array']) for v in flatten(t['element'])]
        return [dispatch_type(t)]
    owners={}
    for member in members:
        for call in member.get('description',{}).get('calls',[]):
            if call['target'] or not shared_dispatch_call(call):continue
            key='|'.join([dispatch_type(call['return']),'ptr',
                          *[v for t in call['args'] for v in flatten(t)]])
            owners.setdefault(key,call['source'])
    return owners

def shared_dispatch_call(call):
    def scalar(t):
        return isinstance(t,str) or ('array' in t and scalar(t['element']))
    return isinstance(call['return'],str) and all(scalar(t) for t in call['args'])


def build_overlays(game, build, out, llvm_bin, lowerer, catalog, snapshot=None):
    """Compile the two independently owned images within one CPU budget."""
    jobs=min(12,os.cpu_count() or 1)
    large=max(1,min(8,jobs-1))
    small=max(1,jobs-large)
    # One immutable semantic snapshot for both original image consumers.
    manifest=snapshot['manifest'] if snapshot is not None else parse_manifest(Path(game)/'main.lsf')
    shared=snapshot['catalog'] if snapshot is not None else json.loads(Path(catalog).read_text())
    source_model=snapshot.get('source_model') if snapshot is not None else None
    if source_model is None:
        source_model_path=Path(build)/'native-graph/source-records.json'
        if source_model_path.is_file():source_model=json.loads(source_model_path.read_text())
    input_epoch=snapshot['input_epoch'] if snapshot is not None and 'input_epoch' in snapshot else InputEpoch()
    prepared=dict(images=manifest,shared=shared,source_model=source_model,input_epoch=input_epoch,
        backend_root=Path(build)/'provider-compilation/overlay-backends',
        tools=snapshot_tools([Path(lowerer).resolve(),Path(llvm_bin).resolve()/'clang',Path(llvm_bin).resolve()/'clang++'],epoch=input_epoch))
    def compile_image(ident):
        directory=Path(out)/f'OVY_{ident}'
        result=main(list(map(str,[
            '--game',game,'--build',build,'--out',directory,'--llvm-bin',llvm_bin,
            '--lowerer',lowerer,'--shared-catalog',catalog,'--image',f'OVY_{ident}',
            '--jobs',large if ident==0 else small])),prepared=prepared)
        from closure import member_archive_main as archive_image
        archive_image(list(map(str,[
            '--coverage',directory/'coverage.json','--image-dir',directory,
            '--archive',directory/f'libheartgold_overlay_{ident}.a',
            '--ar',Path(llvm_bin)/'llvm-ar','--image-name',f'OVY_{ident}'])),coverage=result['coverage'])
        return ident,result
    with ThreadPoolExecutor(max_workers=min(2,jobs)) as pool:
        return dict(pool.map(compile_image,(0,38)))

def argument_liveness(functions):
    """Shared catalog argument observability, flattened into guest ABI slots."""
    used={key:[bool(u['observed']) for u in f['argument_uses']] for key,f in functions.items() if f['definition']}
    # Reverse edges allow each argument to become live once. Cycles without
    # an observed/unknown seed remain dead, as in the least fixed point.
    dependents=defaultdict(list)
    for key,f in functions.items():
        if not f['definition']:continue
        for j,u in enumerate(f['argument_uses']):
            for dependency in u['dependencies']:
                target=used.get(dependency['function'])
                if target is None:
                    used[key][j]=True
                elif dependency['argument']<len(target):
                    dependents[(dependency['function'],dependency['argument'])].append((key,j))
    pending=deque((key,j) for key,args in used.items() for j,live in enumerate(args) if live)
    while pending:
        for key,j in dependents.get(pending.popleft(),()):
            if not used[key][j]:
                used[key][j]=True
                pending.append((key,j))
    def flat_used(t,live):
        if isinstance(t,dict) and 'array' in t:
            return flat_used(t['element'],live)*t['array']
        return [live]
    result={}
    for key,f in functions.items():
        slots=[]
        for t,live in zip(f['params'],used.get(key,[True]*len(f['params']))):
            slots.extend(flat_used(t,live))
        result[key]=slots
    return result

def private_inline_plan(members):
    names={f['name'] for r in members for f in r.get('description',{}).get('functions',[])
           if f.get('private_inline_eligible')}
    unsafe={f['name'] for r in members for f in r.get('description',{}).get('functions',[])
            if f['name'] in names and not f.get('private_inline_eligible') and
               ((not f['definition'] and f.get('referenced',True)) or
                (f['definition'] and (not f.get('inline_definition') or f['address_taken'])))}
    # Inline callers from headers must follow their TU-private callees. Select
    # the complete closed inline region, then propagate rejection backwards to
    # every callee reachable from a caller that cannot receive a private body.
    dependents=defaultdict(list)
    for r in members:
        functions={f['name']:f for f in r.get('description',{}).get('functions',[])}
        for call in r.get('description',{}).get('calls',[]):
            target=call['target']
            if target not in names:continue
            caller=functions.get(call['function'],{})
            callee=functions.get(target,{})
            if caller.get('origin')!=callee.get('source'):
                dependents[call['function']].append(target)
                if not caller.get('private_inline_eligible'):unsafe.add(target)
        for ref in r.get('relocations',[]):
            symbol=re.match(r'[A-Za-z_.$][\w.$]*',ref['expression'])
            if symbol and symbol[0] in names:unsafe.add(symbol[0])
    # Each identity is rejected once; visit only its outgoing dependencies.
    # A reverse-ordered chain must not rescan the entire graph per identity.
    pending=deque(unsafe)
    while pending:
        for callee in dependents.get(pending.popleft(),()):
            if callee not in unsafe:
                unsafe.add(callee)
                pending.append(callee)
    return {r['object']:[x for name in sorted(f['name'] for f in r.get('description',{}).get('functions',[])
        if f.get('private_inline_eligible') and f['name'] not in unsafe) for x in ('--private-inline',name)]
        for r in members},unsafe

def main(argv=None, *, prepared=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--game',type=Path,default=ROOT.parents[1]/'upstream/pokeheartgold')
    p.add_argument('--build',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--llvm-bin',type=Path,required=True)
    p.add_argument('--lowerer',type=Path,required=True)
    p.add_argument('--report-only',action='store_true')
    p.add_argument('--plan-only',action='store_true',help='Describe original members and placements without emitting objects')
    catalog_options=p.add_mutually_exclusive_group()
    catalog_options.add_argument('--shared-catalog',type=Path,help='Use a jointly planned storage and code identity catalog')
    catalog_options.add_argument('--base-catalog',type=Path,help='Extend a base catalog from this image census, then compile it once')
    p.add_argument('--image',default='OVY_0',help='Original overlay name from main.lsf')
    p.add_argument('--jobs',type=int,default=min(8,os.cpu_count() or 1))
    a=p.parse_args(argv);a.game=a.game.resolve();a.build=a.build.resolve();a.out=a.out.resolve();a.out.mkdir(parents=True,exist_ok=True)
    if a.base_catalog:
        if a.plan_only:p.error('--base-catalog already includes planning')
        for name in ('plan.json','shared.json'):(a.out/name).unlink(missing_ok=True)
    if a.jobs<1:p.error('--jobs must be positive')
    started=time.perf_counter();phase_started=started;phases={};operations=[]
    def checkpoint(name):
        nonlocal phase_started
        phases[name]=time.perf_counter()-phase_started;phase_started=time.perf_counter()
    def observe(member,stage,result):
        operations.append(dict(member=member,stage=stage,returncode=result.returncode,
            cache_hit=result.cache_hit,wall_seconds=result.wall_seconds,
            execution_seconds=result.execution_seconds,
            validation_seconds=result.validation_seconds,
            shared_frontend_hit=getattr(result,'shared_frontend_hit',False)))
    a.lowerer=a.lowerer.resolve();a.llvm_bin=a.llvm_bin.resolve()
    tools=prepared['tools'] if prepared is not None else snapshot_tools([a.lowerer,a.llvm_bin/'clang',a.llvm_bin/'clang++'])
    input_snapshot=prepared['input_epoch'].fork() if prepared is not None else InputEpoch()
    # All members of this original image share canonical virtual-header paths.
    # The receipt validator rechecks file identities before reusing resolutions.
    resolved_paths={}
    def cached_run(command,*args,**kwargs):
        return run_incremental(command,*args,tool_snapshot=tools[str(command[0])],
            input_snapshot=input_snapshot,resolved_paths=resolved_paths,**kwargs)
    images=prepared['images'] if prepared is not None else parse_manifest(a.game/'main.lsf')
    image=images[a.image]
    constants=overlay_id_constants(a.game,images)
    if image['kind']!='Overlay':p.error('--image must name an original overlay')
    source_model=a.build/'native-graph/source-records.json'
    records=source_records(a.game,image['objects'],source_model,model=prepared['source_model'] if prepared is not None else None)
    private_overlay = globals()['incremental_frontend_private_overlay']
    cxx_flags = globals()['incremental_frontend_cxx_flags']
    virtual_flags,virtual_files=private_overlay(a.game,a.out,records)
    def member(record):
        r=dict(record);source=a.game/r['source'];r['sha256']=hashlib.sha256(source.read_bytes()).hexdigest()
        work=a.out/r['object'];work.mkdir(parents=True,exist_ok=True)
        if r['kind'] not in ('C','C++'):
            try:
                blocks=parse(source,constants=constants);sections,labels,refs=raw_layout(blocks)
                r.update(parsed=True,labels={k:list(v) for k,v in labels.items()},bytes={k:len(v) for k,v in sections.items()},
                         relocations=[dict(section=k[0],offset=k[1],expression=v[0],width=v[1]) for k,v in refs.items()],
                         represented=False,issues=[dict(kind='guest-data',source=str(source),line=0,llvm='',reason='shared guest image bytes, labels and relocation lowering required')])
            except ValueError as e:r.update(parsed=False,represented=False,issues=[dict(kind='guest-data',reason=str(e),source=str(source),line=0,llvm='')])
            return r
        ir=work/'guest.bc'
        frontend_flags = globals()['incremental_frontend_flags']
        flags=frontend_flags(a.game,a.build)+virtual_flags
        if r['kind']=='C++':
            # Compile the original C++ ABI, including its real mangled names,
            # vtables and exception operations. Unsupported IR remains fatal.
            flags=[f for f in flags if f not in ('-std=gnu99','-fgnu89-inline')]
            flags+=cxx_flags(a.game,r['object'])
        args=[str(a.llvm_bin/('clang++' if r['kind']=='C++' else 'clang')),*flags,'-c','-emit-llvm','-fno-discard-value-names',str(source),'-o',str(ir),'-MD','-MF',str(work/'guest.ll.d')]
        compile_shared = globals()['incremental_source_compiler_compile_shared']
        run=compile_shared(args,ir,a.build,inputs=[source,a.game/'Makefile',a.game/'common.mk'],
            depfile=str(work/'guest.ll.d'),virtual_files=virtual_files,
            tool_snapshot=tools[args[0]],input_snapshot=input_snapshot,resolved_paths=resolved_paths)
        observe(r['object'],'frontend',run)
        (work/'frontend.log').write_text(run.stdout+run.stderr);r.update(frontend=run.returncode==0,command=args)
        if run.returncode:
            r.update(compiled=False,issues=[dict(kind='frontend',source=str(source),line=0,llvm='',reason=run.stderr)]);return r
        diag=work/'operations.json'
        run=cached_run([str(a.lowerer),str(ir),str(work/'native.ll'),'--diagnose',str(diag),'--source-ir',str(work/'guest.ll')], [diag,work/'guest.ll'], inputs=[ir])
        observe(r['object'],'describe',run)
        if run.returncode:raise RuntimeError(run.stderr)
        r['description']=json.loads(diag.read_text())
        r['issues']=r['description']['issues'];r['compiled']=False
        return r
    with ThreadPoolExecutor(max_workers=a.jobs) as pool:members=list(pool.map(member,records))
    # Closed-image identity proof: source-file inlines with only local direct
    # uses may keep their own bodies. Any outside declaration use or nonprivate
    # definition preserves the ownership rejection instead of guessing an ODR.
    identity_args,unsafe=private_inline_plan(members)
    for r in members:
        r['identity_args']=identity_args[r['object']]
        if not r['identity_args']:continue
        work=a.out/r['object'];diag=work/'operations.json'
        run=cached_run([str(a.lowerer),str(work/'guest.bc'),str(work/'native.ll'),'--diagnose',str(diag),*r['identity_args']],
                       [diag],inputs=[work/'guest.bc',a.game/r['source']])
        observe(r['object'],'inline_identity',run)
        if run.returncode:raise RuntimeError(run.stderr)
        r['description']=json.loads(diag.read_text());r['issues']=r['description']['issues']
    (a.out/'inline-identities.json').write_text(json.dumps(dict(unsafe_external_uses=sorted(unsafe),
        members={r['object']:r['identity_args'] for r in members if r['identity_args']}),indent=2)+'\n')
    verify_tools(input_snapshot,kind='input')
    checkpoint('frontend_and_descriptions')
    # Retain a complete original-member census even if code ownership or data
    # placement prevents creating a shared catalog later in this batch.
    (a.out/'frontend-coverage.json').write_text(json.dumps(dict(image=image,
        members=[{k:v for k,v in r.items() if k not in ('description','relocations','labels')} for r in members],
        cpp_total=sum(r['kind']=='C++' for r in members)),indent=2)+'\n')
    position=4096;placements={};original_placements={};sections=[];section_plans=[];functions={};data_names=set()
    historical_layouts=json.loads(Path(__file__).with_name('catalogue.json').read_text())['original_data_layouts']
    for r in members:
        if r['kind']!='assembly' or not r.get('parsed'):continue
        raw,labels,refs=raw_layout(parse(a.game/r['source'],constants=constants))
        original_sections=anchored_sections(raw,labels,image['id'])
        if r['source'] in historical_layouts:
            proof=historical_layouts[r['source']]
            assert r['sha256']==proof['source_sha256'],('original data source changed',r['source'])
            if 'image_id' in proof and proof['image_id']!=image['id']:raise ValueError('historical data image owner mismatch')
            verify_recovery(a.game,a.game/r['source'],(raw,labels,refs),proof,constants)
            original_sections.update(verified_sections(raw,labels,refs,proof))
        for section,data in raw.items():
            position=(position+15)&~15;base=position;position+=len(data)
            for name,(s,off) in labels.items():
                if s==section:
                    if name in placements:raise ValueError('duplicate original data definition: '+name)
                    placements[name]=dict(offset=base+off,size=len(data)-off);data_names.add(name)
                    if section in original_sections:
                        original_placements[name]=dict(offset=original_sections[section]['address']+off,size=len(data)-off)
            section_labels={name:off for name,(s,off) in labels.items() if s==section}
            section_refs=[dict(offset=off,expression=expr,width=width)
                          for (s,off),(expr,width) in refs.items() if s==section]
            section_plans.append(dict(
                object=r['object'],
                source=r['source'],
                source_sha256=r['sha256'],
                section=section,
                offset=base,
                size=len(data),
                labels=section_labels,
                relocation_count=len(section_refs),
                relocations=section_refs,
                bytes_sha256=hashlib.sha256(data).hexdigest(),
                original_placement=original_sections.get(section)))
            sections.append(dict(
                object=r['object'],
                section=section,
                offset=base,
                data=data,
                original_placement=original_sections.get(section),
                references=section_refs))
        r['public_labels']=[b.symbol for b in parse(a.game/r['source'],constants=constants) if b.public]
    definitions={}
    for r in members:
        for f in r.get('description',{}).get('functions',[]):
            if f['definition'] and not f['local']:definitions.setdefault(f['key'],[]).append(f)
            old=functions.get(f['key'])
            if not old or f['definition']:
                functions[f['key']]=dict(f,address_taken=f['address_taken'] or bool(old and old['address_taken']))
            else:old['address_taken'] |= f['address_taken']
    ownership_conflicts=[]
    for key,duplicates in sorted(definitions.items()):
        if len(duplicates)<2:continue
        origins={(f['origin'],f['origin_line'],f['body_hash'],json.dumps(f['params']),json.dumps(f['return'])) for f in duplicates}
        if len(origins)>1:
            ownership_conflicts.append(dict(identity=key,cause='nonidentical-original-definitions',
                definitions=[{k:f[k] for k in ('source','origin','origin_line','body_hash','params','return')} for f in duplicates]))
    (a.out/'ownership-conflicts.json').write_text(json.dumps(ownership_conflicts,indent=2)+'\n')
    if ownership_conflicts:
        raise ValueError('original code ownership conflicts: '+', '.join(r['identity'] for r in ownership_conflicts))
    liveness=argument_liveness(functions)
    codes=[]
    for i,key in enumerate(sorted(functions)):
        f=dict(functions[key],address=0x10000000+i*4)
        duplicates=definitions.get(key,[])
        f['coalesce']=False
        if len(duplicates)>1:
            origins={(str(Path(x['origin']).resolve()),x['origin_line'],x['body_hash'],json.dumps(x['params']),json.dumps(x['return'])) for x in duplicates}
            assert len(origins)==1,('conflicting original function definitions',key,origins)
            origin,line,_,_,_=next(iter(origins))
            if not Path(origin).is_file() or not line:raise ValueError('unproved compiler-generated ODR/ABI helper: '+key)
            text=Path(origin).read_text().splitlines()[line-1]
            assert Path(origin).suffix in ('.h','.hpp') and (re.search(r'\binline\b',text) or
                all(x.get('inline_definition') for x in duplicates)),('unreviewed duplicate definition',key,origin,line)
            f['coalesce']=True
        if f['local']:
            identity=str(Path(f['source']).relative_to(a.game))+'|'+f['name']
            f['native']='guest32_local_'+hashlib.sha256(identity.encode()).hexdigest()[:16]+'_'+f['name']
        else:f['native']='guest32_'+f['name']
        if any(ref['expression']==f['name'] for s in sections for ref in s['references']):f['address_taken']=True
        f['used_flat']=liveness[key]
        codes.append(f)
    def flat_types(t):
        if isinstance(t,dict) and 'array' in t:return flat_types(t['element'])*t['array']
        return ['i32' if t=='ptr' else t]
    def compatible(x,y):
        return x==y or (isinstance(x,str) and isinstance(y,str) and x.startswith('i') and y.startswith('i') and int(x[1:])<=32 and int(y[1:])<=32)
    # Original ARM register contracts are data, not function-name rules in the compiler.
    register_path=Path(__file__).with_name('catalogue.json')
    register_spec=json.loads(register_path.read_text()).get('ovy'+str(image['id'])+'_registers',
                   dict(source_hashes={},original_functions={},implicit_r0=[],edges=[]))
    if 'owner' in register_spec and register_spec['owner']!=image['name']:
        raise ValueError('original register contract owner mismatch')
    for relative,digest in register_spec['source_hashes'].items():
        assert hashlib.sha256((a.game/relative).read_bytes()).hexdigest()==digest,('register contract source changed',relative)
    scoped_spec = globals()['original_layout_scoped_spec']
    validate_machine_edges = globals()['original_layout_validate_machine_edges']
    register_spec=scoped_spec(image['name'], register_spec)
    validate_machine_edges(a.game,register_spec)
    register_edges=[]
    for edge in register_spec['edges']:
        edge=dict(edge)
        proof=register_spec['original_functions'][edge['function']]
        if edge['mode']=='preserved-argument':
            proof=register_spec['original_functions']['gti2Listen']
            instructions=[x.strip() for x in proof.splitlines() if x.startswith('\t') and not x.startswith('\tarm_func_')]
            assert instructions==['str r1, [r0, #0x20]','bx lr'],instructions
        if edge['mode']=='branch-value':
            assert '\tldr r1, [sb, #0xc]\n\tldr r5, [sb, #4]\n\tstr r1, [sp, #4]' in proof
            wrapper=register_spec['original_functions'][edge['target']]
            assert '\tmov r1, #0\n\tmov r2, r1\n\tbx ip' in wrapper
            assert 'ldr r0,' not in wrapper
        assert edge['evidence'] in proof,('register evidence mismatch',edge)
        edge['source']=str(a.game/edge['source']);register_edges.append(edge)
    for f in codes:
        if f['key'] in register_spec['implicit_r0']:
            assert not f['params'],('implicit register conflicts with explicit formal',f['key'])
            f['params']=['i32'];f['used_flat']=[True];f['implicit_registers']=['r0']
    code_by_key={c['key']:c for c in codes};constraints=[];external_calls=[]
    for r in members:
        r['observed_operations']=r['issues']
        if r['kind'] in ('C','C++'):
            r['issues']=[i for i in r['issues'] if i['kind']=='frontend']
        for call in r.get('description',{}).get('calls',[]):
            target=code_by_key.get(call['target'])
            if not target or not target['definition']:
                if target:external_calls.append(dict(call,kind='external-guest-provider',requirement='guest ABI provider or explicit typed native bridge'))
                continue
            actual=sum((flat_types(t) for t in call['args']),[])
            expected=sum((flat_types(t) for t in target['params']),[])
            reasons=[]
            for i in range(len(actual),len(expected)):
                if target['used_flat'][i]:reasons.append('observable argument '+str(i)+' is absent at callsite')
            for i,(x,y) in enumerate(zip(actual,expected)):
                if not compatible(x,y):reasons.append('argument '+str(i)+' has incompatible ABI classes '+str(x)+' / '+str(y))
            if call['result_used'] and target['return']=='void' and call['return']!='void':reasons.append('caller observes a result from a void implementation')
            contract=next((e for e in register_edges if all(e[k]==call[k] for k in ('source','function','target','line'))),None)
            if contract:reasons=[] # The lowerer must independently validate SSA producer / argument identity.
            for reason in reasons:
                issue=dict(call,kind='call-register-state',reason=reason,requirement='original argument/return register semantics; no invented values',
                    provider_source=target['source'],provider_params=target['params'],provider_return=target['return'])
                constraints.append(issue);r['issues'].append(issue)
    (a.out/'cross-unit-abi.json').write_text(json.dumps(dict(unsupported=constraints,external_providers=external_calls),indent=2)+'\n')
    code_values={f['name']:f['address'] for f in codes if not f['local']}
    own_globals={}
    for r in members:
        for g in r.get('description',{}).get('globals',[]):
            if not g['definition']:continue
            if g['key'] in own_globals:
                if own_globals[g['key']]['size']!=g['size']:raise ValueError('inconsistent global definition: '+g['key'])
                continue
            if g['name'] in data_names:raise ValueError('C/assembly duplicate global: '+g['name'])
            position=(position+g['alignment']-1)&~(g['alignment']-1)
            own_globals[g['key']]=dict(offset=position,size=g['size']);position+=g['size']
    contract=json.loads((ROOT/'compiler/guest32/catalogue.json').read_text())['ovy0_layout']
    for relative,expected in contract['inputs'].items():
        assert hashlib.sha256((a.game/relative).read_bytes()).hexdigest()==expected,relative
    for group in contract['groups'] if image['name']=='OVY_0' else []:
        keys=[str(a.game/m['unit'])+'|'+m['name'] if 'unit' in m else m['name'] for m in group['members']]
        base=min(own_globals[k]['offset'] for k in keys)
        assert sum(own_globals[k]['size'] for k in keys)==group['extent']
        assert max(own_globals[k]['offset']+own_globals[k]['size'] for k in keys)==base+group['extent']
        for k,m in zip(keys,group['members']):own_globals[k]=dict(offset=base+m['offset'],size=m['view_size'])
        for name,off in group['aliases'].items():placements[name]=dict(offset=base+off,size=group['extent']-off)
    record=dict(codes=codes,register_edges=register_edges,static_end=position,
                assembly_globals=placements,c_globals=own_globals,
                original_assembly_globals=original_placements,
                assembly_sections=section_plans)
    record.update(dispatch_owners=dispatch_owners(members),dispatcher_image=image['name'])
    paused_at=time.perf_counter();resumed=False
    def compile_prepared(shared_override=None,shared_path=None):
        nonlocal placements, own_globals, codes, position, code_values, register_edges, started, phase_started, resumed
        if resumed:raise ValueError('Prepared image plan already compiled')
        resumed=True
        waited=time.perf_counter()-paused_at
        started+=waited;phase_started+=waited
        shared=shared_override
        if shared is not None:
            if shared_path is not None:a.shared_catalog=Path(shared_path)
        elif a.base_catalog:
            if image['name']=='OVY_0':
                ac_contract = globals()['original_layout_contract']
                record['ac_socket_config']=ac_contract(a.game,placements)
            (a.out/'plan.json').write_text(json.dumps(record,separators=(',',':'))+'\n')
            extend = globals()['shared_extend']
            shared=extend(json.loads(a.base_catalog.read_text()),image['name'],record,borrow_base=True)
            a.shared_catalog=a.out/'shared.json'
            a.shared_catalog.write_text(json.dumps(shared,separators=(',',':'))+'\n')
        elif a.shared_catalog:
            shared=prepared['shared'] if prepared is not None else json.loads(a.shared_catalog.read_text())
        if shared is not None:
            plan=shared['images'][image['name']]
            placements=plan['assembly_globals'];own_globals=plan['c_globals']
            codes=shared['codes'];position=shared['static_end']
            # Relocations and every translation unit use the same coordinates,
            # including declarations whose defining member belongs to a peer image.
            code_values={f['name']:f['address'] for f in codes if not f['local']}
            register_edges=shared['register_edges']
            record.update(codes=codes,register_edges=register_edges,static_end=position,
                          assembly_globals=placements,c_globals=own_globals)
        if image['name']=='OVY_0':
            ac_contract = globals()['original_layout_contract']
            record['ac_socket_config']=ac_contract(a.game,placements)
        catalog=a.out/'image.json';catalog.write_text(json.dumps(record,separators=(',',':'))+'\n')
        compiler_image=a.out/'compiler-catalog.hgc';compiler_bytes=image_buffer(record);compiler_image.write_bytes(compiler_bytes)
        checkpoint('identity_and_storage_planning')
        native=a.out/'native-abi.ll';native.write_text('target datalayout = "e-p:64:64"\n')
        overlay_id_symbols = globals()['original_layout_overlay_id_symbols']
        absolute_symbols=overlay_id_symbols(a.game,images)
        shared_placements=dict(placements)
        if a.shared_catalog:shared_placements.update(shared['globals'])
        ABIBuffers = globals()['original_layout_ABIBuffers']
        # Preserve the original key-then-public-name fallback for each TU's globals.
        global_views={}
        for r in members:
            for g in r.get('description',{}).get('globals',[]):
                placement=own_globals.get(g['key'],own_globals.get(g['name']))
                if placement is not None:global_views[g['key']]=placement
        abi_buffers=ABIBuffers(shared_placements,absolute_symbols,global_views)
        from closure import discovery_compile_backends as compile_backends, discovery_backend_workspace as backend_workspace
        backend_root=prepared.get('backend_root') if prepared is not None else None
        with (backend_workspace(backend_root/a.image) if backend_root is not None else nullcontext(a.out)) as cache_root:
            def stable_bytes(path,data):
                if not path.is_file() or path.read_bytes()!=data:path.write_bytes(data)
            cache_image=cache_root/'compiler-catalog.hgc';cache_native=cache_root/'native-abi.ll'
            if cache_root!=a.out:
                stable_bytes(cache_image,compiler_bytes)
                stable_bytes(cache_native,b'target datalayout = "e-p:64:64"\n')
            jobs=[]
            for r in members:
                if not r.get('frontend'):continue
                work=a.out/r['object'];cache=cache_root/r['object'];cache.mkdir(parents=True,exist_ok=True)
                abi=cache/'abi.json';abi_text=abi_buffers.render(r['description']['globals'])
                stable_bytes(abi,abi_text.encode())
                if cache!=work:stable_bytes(cache/'guest.bc',(work/'guest.bc').read_bytes())
                jobs.append(dict(member=r['object'],source_ir=cache/'guest.bc',cache=cache,destination=work,
                                 abi=abi,abi_text=abi_text,image=cache_image,native=cache_native,
                                 extra_args=r.get('identity_args',())))
            if jobs:
                results=compile_backends(jobs,a.out,a.lowerer,a.llvm_bin/'clang',tools,input_snapshot,observe,
                                         codegen=a.build/'guest32-compiler/guest32-codegen',workers=a.jobs)
                members_by_name={r['object']:r for r in members}
                for result in results:
                    r=members_by_name[result['member']];r['compiled']=result['compiled'];r['blocking_diagnostic']=result['reason'] if not result['compiled'] else ''
            else:
                subprocess.run([str(a.lowerer),'--check-image',str(compiler_image)],check=True)
        checkpoint('lowering_verification_and_codegen')
        known={n:v['offset'] for n,v in placements.items()};known.update(code_values);known.update({n:v['offset'] for n,v in own_globals.items() if '|' not in n})
        if a.shared_catalog:known.update({n:v['offset'] for n,v in shared['globals'].items()})

        # Resolve original numeric macros separately from guest address identities.
        # Only constants required by parsed original assembly are admitted.
        import_tokens = set()
        for section in sections:
            for ref in section['references']:
                if ref['width']<4:
                    import_tokens.update(
                        re.findall(r'\b[A-Za-z_]\w*\b',ref['expression'])
                    )

        definitions={}
        header_inventory=a.build/'guest32-header-inputs.txt'
        headers=(Path(path) for path in header_inventory.read_text().splitlines()
                 if Path(path).is_relative_to(a.game/'include')) if import_tokens-set(known) else ()
        for header in headers:
            for number,line in enumerate(header.read_text(errors='replace').splitlines(),1):
                match=re.match(r'^\s*#define\s+([A-Za-z_]\w*)\s+(.+)$',line)
                if not match:
                    continue
                name,expression=match.groups()
                expression=expression.split('//',1)[0].strip()
                if name in definitions:
                    definitions[name].append((expression,str(header),number))
                else:
                    definitions[name]=[(expression,str(header),number)]

        original_constants={}
        visiting=set()

        def resolve_original_constant(name):
            if name in original_constants:
                return original_constants[name]
            if name in visiting:
                raise ValueError('cyclic original constant: '+name)
            if name not in definitions:
                raise ValueError('missing original constant: '+name)
            visiting.add(name)
            try:
                candidates=[]
                for expression,header,number in definitions[name]:
                    dependencies=set(re.findall(r'\\b[A-Za-z_]\\w*\\b',expression))
                    environment=dict(constants)
                    for dependency in sorted(dependencies):
                        if dependency!=name and dependency in definitions:
                            environment[dependency]=resolve_original_constant(dependency)
                    try:
                        value=integer(expression,environment)
                    except ValueError:
                        continue
                    candidates.append((value,header,number))
                if not candidates:
                    raise ValueError('no evaluable definition for '+name)
                values={item[0] for item in candidates}
                if len(values)!=1:
                    raise ValueError('conflicting original definitions for '+name+
                                     ': '+repr(candidates[:8]))
                value=candidates[0][0]
                original_constants[name]=value
                return value
            finally:
                visiting.remove(name)

        for name in sorted(import_tokens):
            if name in known:
                continue
            value=resolve_original_constant(name)
            if name in known and known[name]!=value:
                raise ValueError('constant/address collision: '+name)
            known[name]=value
        data_sources={r['object']:[] for r in members if r['kind']=='assembly'}
        for r in members:
            for name in r.get('public_labels',[]):
                data_sources[r['object']].append('const uint32_t guest32_address_'+name+'='+str(placements[name]['offset'])+';')
        unresolved=set()
        for idx,s in enumerate(sections):
            lines=data_sources[s['object']]
            name=('guest32_data_' if image['id']==0 else 'guest32_image_'+str(image['id'])+'_data_')+str(idx)
            (a.out/s['object']/(s['section'].lstrip('.')+'.bin')).write_bytes(s['data'])
            lines.append('static const unsigned char '+name+'[]={'+','.join(map(str,s['data']))+'};')
            base=s['offset']
            if a.shared_catalog:
                identity=s['object']+'|'+s['section']
                shared_section=plan.get('assembly_sections',{}).get(identity)
                if shared_section is None:
                    raise ValueError('missing shared assembly section: '+identity)
                if shared_section['size']!=len(s['data']):
                    raise ValueError('shared assembly section extent mismatch: '+identity)
                base=shared_section['offset']
                if s['original_placement'] is not None:
                    if base!=s['original_placement']['address']:
                        raise ValueError('original assembly section moved: '+identity)
                else:
                    if not (0x02000000<=base and
                            base+len(s['data'])<=0x02400000):
                        raise ValueError('relocatable assembly outside DS RAM: '+identity)
                labels=shared_section['labels']
                if not labels:
                    raise ValueError('shared assembly section has no labels: '+identity)
                for label,off in labels.items():
                    expected=dict(offset=base+off,size=len(s['data'])-off)
                    if placements.get(label)!=expected:
                        raise ValueError('shared assembly label mismatch: '+label)
                s['offset']=base
            body=['void '+name+'_load(void *ram){unsigned char *p=g32_resolve(ram,'+str(base)+','+str(len(s['data']))+',0);memcpy(p,'+name+','+str(len(s['data']))+');']
            for ref in s['references']:
                width=ref['width']
                if width not in (1,2,4):
                    raise ValueError('unsupported assembly relocation width: '+repr(ref))
                expr=ref['expression']
                try:
                    resolved=integer(expr,known)
                except ValueError as error:
                    if not expr.isidentifier():
                        raise ValueError('unresolved assembly expression: '+expr) from error
                    if width!=4:
                        raise ValueError('unresolved narrow assembly relocation: '+expr) from error
                    symbol='guest32_address_'+expr
                    unresolved.add(expr)
                    lines.append('extern const uint32_t '+symbol+';')
                    value=symbol
                else:
                    minimum=-(1<<(8*width-1))
                    maximum=(1<<(8*width))-1
                    if not minimum<=resolved<=maximum:
                        raise ValueError('assembly relocation overflows '+str(width)+
                                         ' bytes: '+expr+' = '+str(resolved))
                    value=str(resolved&maximum)
                ctype={1:'uint8_t',2:'uint16_t',4:'uint32_t'}[width]
                body.append('{'+ctype+' v='+value+';memcpy(p+'+
                            str(ref['offset'])+',&v,'+str(width)+');}')
            lines.append(''.join(body)+'}')
        def emit_data(r):
            if r['kind']!='assembly' or not r.get('parsed'):return
            work=a.out/r['object'];source=work/'data.c'
            source.write_text('#include <stdint.h>\n#include <string.h>\nextern void *g32_resolve(void*,uint32_t,uint32_t,uint32_t);\n'+'\n'.join(data_sources[r['object']])+'\n')
            run=cached_run([str(a.llvm_bin/'clang'),'-arch','arm64','-O2','-c',str(source),'-o',str(work/'native.o'),'-MD','-MF',str(work/'data.d')],[work/'native.o'],inputs=[source],depfile=work/'data.d')
            observe(r['object'],'data_codegen',run)
            (work/'object.log').write_text(run.stdout+run.stderr);r['represented']=run.returncode==0
            r['issues']=[] if r['represented'] else r['issues']
        with ThreadPoolExecutor(max_workers=min(a.jobs,4)) as pool:list(pool.map(emit_data,members))
        (a.out/'data-relocations.json').write_text(json.dumps(dict(external_guest_coordinates=sorted(unresolved),sections=[{k:v for k,v in s.items() if k!='data'} for s in sections]),indent=2)+'\n')
        summary=dict(c_total=sum(r['kind'] in ('C','C++') for r in members),cpp_total=sum(r['kind']=='C++' for r in members),frontend=sum(r.get('frontend',False) for r in members),
                     compiled=sum(r.get('compiled',False) for r in members),data_total=sum(r['kind']=='assembly' for r in members),
                     data_represented=sum(r.get('represented',False) for r in members),
                     issues=dict(Counter(i['kind'] for r in members for i in r['issues'])))
        summary['complete_compilation']=summary['compiled']==summary['c_total'] and summary['data_represented']==summary['data_total'] and not constraints
        verify_tools(input_snapshot,kind='input')
        coverage=dict(image=image,summary=summary,members=members)
        (a.out/'coverage.json').write_text(json.dumps(coverage,separators=(',',':'))+'\n')
        # Root CMake must observe transitive frontend headers too; receipts only
        # help once this driver has actually been scheduled.
        dependencies = {Path(__file__).resolve(), Path(__file__).with_name('image.py').resolve()}
        dependencies.add(Path(__file__).with_name('image.py').resolve())
        if image['name']=='OVY_0':
            ac_inputs = globals()['original_layout_INPUTS']
            dependencies.add(Path(__file__).with_name('image.py').resolve())
            dependencies.update(a.game/source for source in ac_inputs)
        dependencies.add(a.game/'lib/include/nitro/fs/overlay.h')
        dependencies.add(header_inventory)
        if source_model.is_file():dependencies.add(source_model)
        dependencies.add(Path(__file__).with_name('image.py').resolve())
        dependencies.update((a.game/'Makefile',a.game/'common.mk',ROOT/'compiler/native_sources.py'))
        dependencies.update(Path(s) for s in virtual_files)
        dependencies.add(Path(__file__).with_name('image.py').resolve())
        dependencies.add(Path(__file__).with_name('image.py').resolve())
        dependencies.add(Path(__file__).with_name('catalogue.json').resolve())
        if register_path.is_file():dependencies.add(register_path.resolve())
        if a.shared_catalog:dependencies.add(a.shared_catalog.resolve())
        if a.base_catalog:dependencies.add(a.base_catalog.resolve())
        # The compiler already recorded its complete observed input set. Do not
        # rediscover receipt files and deserialize that same information again.
        dependencies.update(Path(p) for p in input_snapshot if not Path(p).is_relative_to(a.out))
        dependencies.update(Path(p) for p in tools if not Path(p).is_relative_to(a.out))
        def dep_escape(path):
            return str(path).replace('\\', '\\\\').replace(' ', '\\ ').replace('#', '\\#').replace('$', '$$')
        (a.out/'image.d').write_text(dep_escape(a.out/'complete.stamp')+': '+
                                   ' '.join(dep_escape(p) for p in sorted(dependencies))+'\n')
        print(json.dumps(summary))
        checkpoint('data_relocations_and_coverage')
        (a.out/'compile-profile.json').write_text(json.dumps(dict(total_seconds=time.perf_counter()-started,
            phases=phases,operations=sorted(operations,key=lambda row:row['wall_seconds'],reverse=True)),indent=2)+'\n')
        if summary['complete_compilation']:
            verify_tools(tools)
            (a.out/'complete.stamp').write_text('manifest-complete guest compilation\n')
        if not summary['complete_compilation'] and not a.report_only:raise SystemExit(1)
        return dict(coverage=coverage,catalog=record)

    if a.plan_only:
        if image['name']=='OVY_0':
            ac_contract = globals()['original_layout_contract']
            record['ac_socket_config']=ac_contract(a.game,placements)
        (a.out/'plan.json').write_text(json.dumps(record,separators=(',',':'))+'\n')
        verify_tools(tools);verify_tools(input_snapshot,kind='input')
        paused_at=time.perf_counter()
        return dict(catalog=record,compile=compile_prepared)
    return compile_prepared()

def cli_image():
    main()



original_layout_MAIN_BASE = 0x02000000
shared_MAIN_BASE = original_layout_MAIN_BASE
original_layout_MAIN_SIZE = 0x00400000
shared_MAIN_SIZE = original_layout_MAIN_SIZE


def original_layout_overlay_id_constants(game, images):
    """Resolve the authoritative assembly SDK macro using original image IDs."""
    header = (game/'lib/include/nitro/fs/overlay.h').read_text()
    if not re.search(r'(?m)^#define\s+FS_OVERLAY_ID\(name\)\s+SDK_OVERLAY_##name##_ID\s*$', header):
        raise ValueError('original assembly overlay-ID macro changed')
    return {'FS_OVERLAY_ID('+name+')':image['id'] for name,image in images.items()
            if image['kind']=='Overlay'}
overlay_id_constants = original_layout_overlay_id_constants


def original_layout_overlay_id_symbols(game, images):
    """C's address expression denotes the original linker's absolute ID value."""
    header = (game/'lib/include/nitro/fs/overlay.h').read_text()
    if not re.search(r'#define\s+FS_OVERLAY_ID\(name\)\s+\(\(u32\)&\(SDK_OVERLAY_\s*##\s*name\s*##\s*_ID\)\)', header):
        raise ValueError('original C overlay-ID macro changed')
    constants = original_layout_overlay_id_constants(game, images)
    return {'SDK_OVERLAY_'+name+'_ID': constants['FS_OVERLAY_ID('+name+')']
            for name,image in images.items() if image['kind']=='Overlay'}


def original_layout_annotated_sections(text, raw, labels):
    """Recover main-image placement only from agreeing original numeric labels.

    Named labels retain address comments after source naming. Every available
    anchor in a section must agree; adjacency is never placement evidence.
    """
    anchors = {}
    for name, address in re.findall(r'^([A-Za-z_][A-Za-z_0-9]*):\s*;\s*0x([0-9A-Fa-f]{8})', text, re.M):
        if name in labels:
            section, offset = labels[name]
            anchors.setdefault(section, []).append((name, int(address, 16)-offset))
    for name, (section, offset) in labels.items():
        if re.fullmatch(r'_[0-9A-Fa-f]{8}', name):
            anchors.setdefault(section, []).append((name, int(name[1:], 16)-offset))
    result = {}
    for section, entries in anchors.items():
        bases = {base for _, base in entries}
        if len(bases) != 1:
            raise ValueError('inconsistent original address annotations: '+repr(entries))
        base = bases.pop()
        if base < original_layout_MAIN_BASE or len(raw[section]) > original_layout_MAIN_BASE+original_layout_MAIN_SIZE-base:
            raise ValueError('original section outside DS main RAM: '+section)
        result[section] = dict(address=base, size=len(raw[section]), anchors=[n for n, _ in entries])
    return result


def original_layout_anchored_sections(raw, labels, image_id):
    result = {}
    for section, data in raw.items():
        anchors = []
        for name, (owner, offset) in labels.items():
            match = re.fullmatch(r'ov(\d+)_([0-9A-Fa-f]{8})', name)
            if owner == section and match and int(match[1]) == image_id:
                anchors.append((name, int(match[2], 16) - offset))
        if not anchors:
            continue
        bases = {base for _, base in anchors}
        if len(bases) != 1:
            raise ValueError('inconsistent original address anchors: ' + repr(anchors))
        base = bases.pop()
        if base < original_layout_MAIN_BASE or len(data) > original_layout_MAIN_BASE + original_layout_MAIN_SIZE - base:
            raise ValueError('original section outside DS main RAM: ' + section)
        result[section] = dict(address=base, size=len(data), anchors=[name for name, _ in anchors])
    return result
anchored_sections = original_layout_anchored_sections


def original_layout_verified_sections(raw, labels, references, proof):
    """Validate historical numeric placement against every byte and relocation."""
    result = {}
    for section, record in proof['sections'].items():
        data = raw[section]; base = record['address']
        if (len(data) != record['size'] or hashlib.sha256(data).hexdigest() != record['bytes_sha256'] or
                base < original_layout_MAIN_BASE or len(data) > original_layout_MAIN_BASE+original_layout_MAIN_SIZE-base):
            raise ValueError('historical original section bytes/extent changed: '+section)
        known = {name:base+off for name,(owner,off) in labels.items() if owner==section}
        actual = {}
        for (owner,off),(expr,width) in references.items():
            if owner!=section:continue
            try:value=integer(expr,known)
            except ValueError:value=expr
            actual[off]=(value,width)
        expected = {r['offset']:(r.get('address',r.get('expression')),r['width']) for r in record['relocations']}
        if actual != expected:raise ValueError('historical original section relocations changed: '+section)
        result[section] = dict(address=base,size=len(data),provenance=proof['provenance'])
    return result
verified_sections = original_layout_verified_sections


def original_layout_recover_sections(current, historical, historical_text, image_id):
    """Prove retained sections against an anchored original source snapshot.

    Whole identical sections may retain renamed labels. A smaller retained range
    requires agreeing common labels; content similarity alone never places it.
    Every relocation must preserve its target, including interior aliases.
    """
    raw,labels,refs=current
    old,old_labels,old_refs=historical
    anchors=original_layout_anchored_sections(old,old_labels,image_id)
    for section,proof in original_layout_annotated_sections(historical_text,old,old_labels).items():
        if section in anchors and anchors[section]['address']!=proof['address']:
            raise ValueError('historical anchor disagreement: '+section)
        anchors[section]=proof
    result={}
    for section,data in raw.items():
        if section not in anchors:continue
        candidates={old_labels[n][1]-offset for n,(s,offset) in labels.items()
                    if s==section and n in old_labels and old_labels[n][0]==section}
        if not candidates and data==old[section]:candidates={0}
        if len(candidates)!=1:continue
        delta=candidates.pop()
        if delta<0 or delta+len(data)>len(old[section]):continue
        if data!=old[section][delta:delta+len(data)]:continue
        base=anchors[section]['address']+delta
        known={n:base+o for n,(s,o) in labels.items() if s==section}
        old_known={n:anchors[section]['address']+o for n,(s,o) in old_labels.items() if s==section}
        def target(expr,names):
            try:return integer(expr,names)
            except ValueError:return expr
        before={off-delta:(target(expr,old_known),width) for (s,off),(expr,width) in old_refs.items()
                if s==section and delta<=off<delta+len(data)}
        after={off:(target(expr,known),width) for (s,off),(expr,width) in refs.items() if s==section}
        if before!=after:continue
        if any(off<0 or off+width>len(data) for off,(_,width) in after.items()):
            raise ValueError('relocation straddles retained source range')
        result[section]=dict(address=base,size=len(data),historical_offset=delta,
            bytes_sha256=hashlib.sha256(data).hexdigest(),relocations=[
                dict(offset=off,width=width,**({'address':value} if isinstance(value,int) else {'expression':value}))
                for off,(value,width) in sorted(after.items())])
    spans=sorted((r['address'],r['address']+r['size']) for r in result.values())
    if any(end>next_start for (_,end),(next_start,_) in zip(spans,spans[1:])):
        raise ValueError('overlapping recovered original sections')
    return result


def original_layout_verify_recovery(game, source, current, proof, constants):
    """Reproduce new historical proofs; a catalog number is not evidence."""
    provenance=proof['provenance']
    if provenance.get('rule')!='anchored-retained-range-v1':return
    from native_image_graph import parse_manifest, source_record, ownership
    images=parse_manifest(game/'main.lsf')
    image=next((v for v in images.values() if v['kind']=='Overlay' and v['id']==proof['image_id']),None)
    relative=str(source.resolve().relative_to(game.resolve()))
    original=str(Path(relative).with_suffix('.o'))
    members=[] if image is None else [m for m in image['objects'] if m==original]
    if (len(members)!=1 or source_record(game,members[0]).get('source')!=relative
            or ownership(images)[members[0]]!=[image['name']]):
        raise ValueError('historical placement has no unique original image owner: '+relative)
    result=subprocess.run(['git','-C',str(game),'show',provenance['commit']+':'+provenance['path']],
                          capture_output=True)
    if result.returncode or hashlib.sha256(result.stdout).hexdigest()!=provenance['sha256']:
        raise ValueError('missing or changed historical placement evidence: '+str(source))
    text=result.stdout.decode()
    recovered=original_layout_recover_sections(current,raw_layout(parse(source,text=text,constants=constants)),text,proof['image_id'])
    if recovered!=proof['sections']:
        raise ValueError('historical placement proof does not reproduce: '+str(source))
verify_recovery = original_layout_verify_recovery



original_layout_START = 0x20000000
original_layout_END = 0x80000000
original_layout_SLOTS = (original_layout_END - original_layout_START) // 4


def original_layout_candidate(key):
    if not isinstance(key, str) or not key:
        raise ValueError('empty guest code key')
    key = key.split('/upstream/pokeheartgold/', 1)[-1]
    n = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big') % original_layout_SLOTS
    return original_layout_START + 4 * n


def original_layout_allocate(functions, previous=()):
    """Pin past addresses; deterministically probe new handles on hash collision."""
    prior, occupied = {}, {}
    for f in previous:
        k, addr = f['key'], f['address']
        if k in prior or not isinstance(addr, int) or not (0 < addr < original_layout_END) or addr % 4:
            raise ValueError('invalid previous guest identity: ' + k)
        if addr in occupied and occupied[addr] != k:
            raise ValueError('previous code identity collision: ' + k)
        prior[k], occupied[addr] = f, k

    result = {}
    for k in sorted(functions):
        f = functions[k]
        if k in prior:
            old = prior[k]
            if any(old.get(field) != f.get(field)
                   for field in ('params', 'return', 'local', 'varargs')):
                # A declaration has no implementation ABI to preserve.
                # An original definition may refine its provisional signature,
                # but its existing guest code handle must remain pinned.
                # Never permit definition drift, declaration-only drift,
                # or a change in linkage identity.
                promotion = (
                    not old.get('definition')
                    and bool(f.get('definition'))
                    and old.get('local') == f.get('local')
                )
                if not promotion:
                    raise ValueError('changed guest code ABI for pinned identity: ' + k)
            addr = old['address']
        else:
            addr = original_layout_candidate(k)
            # Only unpublished identities may move. Reserve every prior handle,
            # including identities absent from this generation, before probing.
            initial = addr
            while addr in occupied and occupied[addr] != k:
                addr = original_layout_START + (addr - original_layout_START + 4) % (original_layout_END - original_layout_START)
                if addr == initial:
                    raise ValueError('guest code address space exhausted')

        if addr in occupied and occupied[addr] != k:
            raise ValueError(
                f'guest code address collision 0x{addr:08x}: '
                f'{k} / {occupied[addr]}'
            )
        occupied[addr] = k
        result[k] = addr
    return result
shared_allocate_code_addresses = original_layout_allocate




class original_layout_ABIBuffers:
    def __init__(self, placements, absolute_symbols, c_globals):
        self.placements = placements
        self.absolute_symbols = absolute_symbols
        self.c_globals = c_globals
        self.buffers = {}

    def render(self, globals_):
        # Last declaration wins, exactly as in the previous per-member dict.
        overrides = {g['name']: self.c_globals[g['key']] for g in globals_
                     if g['key'] in self.c_globals}
        key = tuple(sorted((name, value['offset'], value['size'])
                           for name, value in overrides.items()))
        if key not in self.buffers:
            placements = dict(self.placements)
            placements.update(overrides)
            self.buffers[key] = json.dumps(dict(version=1, calls={}, exports={},
                globals=placements, absolute_symbols=self.absolute_symbols),
                separators=(',', ':'))
        return self.buffers[key]


def original_layout_pack_request(header, buffers):
    """Length-delimited UTF-8 buffers; no escaping or outer payload parsing."""
    buffers = [text.encode('utf-8') for text in buffers]
    header = json.dumps(dict(header, abi_lengths=list(map(len, buffers))),
                        separators=(',', ':')).encode('utf-8')
    return b''.join([b'HGABI1\n', str(len(header)).encode('ascii'), b'\n', header, *buffers])


def original_layout_lower_request(workers, pending):
    """Embed existing buffers once; jobs reference the table through ABI paths."""
    buffers = []
    indices = {}
    paths = {}
    for job, _ in pending:
        text = job.get('abi_text')
        if text is None:
            text = job['abi'].read_text()
        if text not in indices:
            indices[text] = len(buffers)
            buffers.append(text)
        path = str(job['abi'])
        index = indices[text]
        if path in paths and paths[path] != index:
            raise ValueError('Conflicting ABI buffers for '+path)
        paths[path] = index
    return original_layout_pack_request(dict(workers=workers, jobs=[op.command for _, op in pending],
                             abi_paths=paths), buffers)


def original_layout_image_buffer(catalog, *, direct_calls_only=False):
    """Typed HGCAT1 tables: shared strings/types/signatures and fixed code rows."""
    import struct
    strings=[];string_ids={};lists=[];list_ids={};types=[];type_ids={};signatures=[];signature_ids={}
    def string(value):
        if not isinstance(value,str):raise ValueError('Image string required')
        if value not in string_ids:string_ids[value]=len(strings);strings.append(value.encode('utf-8'))
        return string_ids[value]
    def sequence(values):
        values=tuple(values)
        if values not in list_ids:list_ids[values]=len(lists);lists.append(values)
        return list_ids[values]
    def type_id(value):
        if isinstance(value,str):
            if value in ('void','ptr','float','double'):row=(('void','ptr','float','double').index(value),0,sequence(()))
            elif value.startswith('i') and value[1:].isdigit() and 0<int(value[1:])<=8388608:row=(4,int(value[1:]),sequence(()))
            else:raise ValueError('Unsupported image type: '+value)
        elif 'array' in value:
            if value['array']<0:raise ValueError('Negative image array extent')
            row=(5,value['array'],sequence([type_id(value['element'])]))
        else:row=(6,0,sequence(type_id(t) for t in value['struct']))
        if row not in type_ids:type_ids[row]=len(types);types.append(row)
        return type_ids[row]
    def boolean(code,key,default=False):
        value=code.get(key)
        return value if isinstance(value,bool) else default
    rows=[]
    flag_names='local sign_return address_taken definition coalesce returns_twice noreturn executable'.split()
    for code in catalog['codes']:
        if type(code['address']) is not int or not 0<=code['address']<=0xffffffff:raise ValueError('Invalid guest code address')
        returns=code.get('return_arguments',[])
        returns=returns if isinstance(returns,list) else []
        if any(type(i) is not int or i<0 for i in returns):raise ValueError('Invalid return argument index')
        uses=code.get('used_flat',[])
        uses=uses if isinstance(uses,list) else []
        sig=(type_id(code['return']),sequence(type_id(t) for t in code['params']),int(boolean(code,'varargs')))
        if sig not in signature_ids:signature_ids[sig]=len(signatures);signatures.append(sig)
        flags=sum(int(boolean(code,k,k=='executable')) << i for i,k in enumerate(flag_names))
        if direct_calls_only:flags |= 1<<7
        owner=code.get('overlay_owner',-1)
        if 'overlay_owner' in code and (not isinstance(owner,int) or isinstance(owner,bool) or not 0<=owner<=0xffffffff):raise ValueError('Invalid overlay owner')
        rows.append((code['address'],*[string(code[k]) for k in ('key','name','source','native')],signature_ids[sig],flags,
                     string(code.get('return_hook') if isinstance(code.get('return_hook'),str) else ''),
                     sequence([1,*[int(v) if isinstance(v,bool) else 1 for v in uses]]),
                     sequence(returns),owner))
    edges=[]
    for e in catalog.get('register_edges',[]):
        edges.append(tuple(string(e.get(k,'') or '') for k in ('source','function','target','previous','mode','global'))+
                     tuple(e.get(k,0) for k in ('line','argument','offset','result_bytes')))
    dispatcher=string(catalog.get('dispatcher_image',''))
    owners=[(string(k),string(v)) for k,v in catalog.get('dispatch_owners',{}).items()]
    parts=[b'HGCAT1\n',struct.pack('<III',int(direct_calls_only),dispatcher,len(strings))]
    for s in strings:parts.extend((struct.pack('<I',len(s)),s))
    parts.append(struct.pack('<I',len(lists)))
    for seq in lists:parts.append(struct.pack('<I',len(seq)));parts.append(struct.pack('<'+'I'*len(seq),*seq))
    for table,fmt in ((types,'<IQI'),(signatures,'<III'),(rows,'<10Iq'),(edges,'<10I'),(owners,'<II')):
        parts.append(struct.pack('<I',len(table)))
        parts.extend(struct.pack(fmt,*row) for row in table)
    return b''.join(parts)
image_buffer = original_layout_image_buffer




def original_layout_geometry(symbol, policy):
    if 'kind' in policy:
        from native_data_ir import schema_layout, resolve_policy
        count = policy.get('expected_entries', 1)
        if policy['kind'] == 'native_pointer_array':
            stride, native_stride, fields = 4, 8, [('', 'pointer', 0, 0, 8)]
        elif policy['kind'] == 'native_struct':
            stride, native_stride, fields = schema_layout(policy['type'])
        else:
            raise ValueError('unsupported storage policy')
        return original_layout_geometry(symbol, resolve_policy(policy, bytes(count*stride), {}))
    if 'source_size' not in policy:
        raise ValueError('no explicit original storage extent')
    if policy.get('member_pointers') or policy.get('native_size'):
        raise ValueError('member-pointer or resized zero-storage ABI requires a separate view proof')
    edits = policy.get('edits', [])
    if any(e['expected'] or any(e['replacement']) for e in edits):
        raise ValueError('non-padding edits require a field correspondence proof')
    pointers = sorted(policy.get('pointers', []))
    padding = {int(o): n for o, n in policy.get('padding', {}).items()}
    def target(offset):
        return (offset + 4*sum(o < offset for o in pointers)
                + sum(n for o, n in padding.items() if o <= offset)
                + sum(len(e['replacement']) for e in edits if e['offset'] <= offset))
    return dict(symbol=symbol, source_size=policy['source_size'],
                native_size=target(policy['source_size']), source_pointers=pointers,
                native_pointers=[target(o) for o in pointers],
                insertions=sorted([dict(offset=o, bytes=n) for o,n in padding.items()]
                    + [dict(offset=e['offset'],bytes=len(e['replacement'])) for e in edits],
                    key=lambda e:e['offset']))


def original_layout_registered_tables(game, digest):
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root/'compiler'))
    from native_data_ir import data_layouts_METADATA as METADATA, data_layouts_validate_inputs as validate_inputs
    from native_image_graph import read_catalogue
    tables, obligations = [], []
    metadata = read_catalogue(METADATA)["native_data_layouts"]
    for owner, contract in sorted(metadata.items()):
        policies = contract.get('layouts', {})
        if not policies:
            continue
        try:
            validate_inputs(game, contract, digest)
            if contract.get('blocker'):
                raise ValueError(contract['blocker'])
        except ValueError as error:
            obligations.append(dict(owner=owner, reason=str(error)))
            continue
        for symbol, policy in sorted(policies.items()):
            if not (policy.get('pointers') or policy.get('member_pointers') or policy.get('kind')):
                continue
            try:
                row = original_layout_geometry(symbol, policy)
                row.update(owner=owner, inputs=contract['inputs'],
                           registry_sha256=digest(METADATA))
                tables.append(row)
            except ValueError as error:
                obligations.append(dict(owner=owner, symbol=symbol, reason=str(error)))
    return tables, obligations



def original_layout_apply(codes, game):
    source=Path(game)/'lib/NitroSDK/src/os/os_thread.c'
    expected='eb91f80067f2aa05ef0e17d31c3c5c77aec256e7ce1e4e3e2211da1572723ed5'
    for f in codes:
        if f['name']!='OS_CreateThread' or not f['definition']:continue
        if hashlib.sha256(source.read_bytes()).hexdigest()!=expected:raise ValueError('OS_CreateThread original source changed')
        if Path(f['origin']).resolve()!=source.resolve() or f['return']!='void' or f['params']!=['ptr','ptr','ptr','ptr','i32','i32']:raise ValueError('OS_CreateThread lifecycle ABI changed')
        for relative,digest in {'lib/include/nitro/os/common/thread_shared.h':'c5912e365f7a55ab466f1c4db082a5fa9ca1222d69b1709b16bac256369123e2','lib/include/nitro/os/context.h':'15cb1600a66fecc17c1a0501539e778eb4a58a5fa5e224dd28c072367904a337'}.items():
            if hashlib.sha256((Path(game)/relative).read_bytes()).hexdigest()!=digest:raise ValueError('original context/thread layout changed: '+relative)
        f.update(return_hook='g32_bind_thread_context',return_arguments=[0,3,4])


def original_layout_dispatcher(codes, admitted):
    """Only resident main definitions are callable from bootstrap.

    Overlay entries deliberately fail closed: this project has no production
    guest overlay residency loader yet. Source-local identities stay distinct.
    """
    entries=[f for f in codes if f['key'] in admitted and f['definition'] and f.get('executable',True) and f['address_taken'] and f['return']=='void' and f['params'] in ([],['ptr'],['i32']) and not f.get('varargs')]
    text=['#include "guest32/guest32.h"']
    for f in entries:text.append('extern void '+f['native']+'(void*'+(',unsigned' if f['params'] else '')+');')
    text.append('void guest32_thread_entry(void *ram,unsigned code,unsigned arg){switch(code){')
    for f in sorted(entries,key=lambda f:f['address']):text.append('case '+str(f['address'])+':'+f['native']+'(ram'+(',arg' if f['params'] else '')+');return;')
    text.append('default:g32_bad_code(ram,code);}}')
    return '\n'.join(text)+'\n',entries



original_layout_REVIEWED = frozenset(("OVY_0", "OVY_38"))


def original_layout_validate_machine_edges(game, spec):
    """Validate adjacent ARM call evidence before LLVM register recovery."""
    import hashlib,re,subprocess
    p=spec.get('provenance',{})
    rule=spec.get('machine_rule')
    if rule not in ('adjacent-call-result-v1','arm-call-contracts-v1'):return
    blob=subprocess.check_output(['git','-C',str(game),'show',p['commit']+':'+p['path']])
    if hashlib.sha256(blob).hexdigest()!=p['sha256']:raise ValueError('changed ARM register evidence')
    text=blob.decode()
    for rename in spec.get('renames',[]):
        diff=subprocess.check_output(['git','-C',str(game),'show',rename['commit'],'--',rename['path'],*([rename['previous_path']] if rename.get('previous_path') else [])],text=True)
        if not all(s in diff for s in rename['evidence']):raise ValueError('unproved historical callee rename')
    for e in spec['edges']:
        proof=spec['original_functions'][e['function']]
        if proof not in text or e['evidence'] not in proof:raise ValueError('unproved ARM function or call edge')
        target=e.get('arm_target',e['target'])
        if rule=='arm-call-contracts-v1':
            if e['mode']=='indirect-result':
                offset=e['arm_result_offset']
                pattern=(r"\tadd r0, sp, #"+re.escape(offset)+r"\n"
                    r"(?:\tstr r[0-9]+, \[sp(?:, #[^\]]+)?\]\n)*"
                    r"\tbl "+re.escape(target)+r"\n\tldr r[0-9]+, \[sp, #"+re.escape(offset)+r"\]")
                if e.get('result_bytes')!=4 or not re.fullmatch(pattern,e['evidence']):
                    raise ValueError('unproved ARM indirect result home')
                provider=spec['original_functions'][e['target']]
                if provider not in text or not re.search(r'\tstr r[0-9]+, \[r0\]',provider):
                    raise ValueError('unproved ARM indirect result store')
            elif e['mode']=='dominating-global':
                label=e['arm_continuation'];literal=e['arm_literal']
                required='\tldr r0, '+literal+' @ ='+e['arm_global_address']+'\n\tldr r0, [r0]\n\tcmp r0, #0\n\tbne '+label
                if e['evidence']!=required or label+':\n\tbl '+target not in proof:
                    raise ValueError('unproved ARM tested global continuation')
            else:raise ValueError('unsupported ARM call contract mode')
            if target!=e['target'] and not any(r['old']==target and r['new']==e['target'] for r in spec.get('renames',[])):
                raise ValueError('unknown ARM call identity')
            continue
        previous=e.get('arm_previous',e['previous'])
        if e['mode']!='previous-result' or e.get('argument',0)!=0:
            raise ValueError('unsupported ARM register evidence shape')
        if e['evidence']!='\tbl '+previous+'\n\tbl '+target:
            raise ValueError('ARM result is not preserved by adjacent direct calls')
        for old,new in ((target,e['target']),(previous,e['previous'])):
            if old!=new and not any(r['old']==old and r['new']==new for r in spec.get('renames',[])):
                raise ValueError('unknown ARM call identity')


def original_layout_scoped_spec(owner, spec):
    if (spec.get('owner')==owner or (owner in original_layout_REVIEWED and 'owner' not in spec)):
        return spec

    def empty(value):
        if isinstance(value, dict):
            return {key: empty(item) for key, item in value.items()}
        if isinstance(value, list):
            return []
        return value

    return empty(spec)



def original_layout_adapt(relative, text):
    if str(relative) != "src/scrcmd_battle.c":
        return text
    for fragment in (
        "SysTask **approachTask;",
        "if (TrainerApproach_IsDone(*approachTask) == TRUE) {",
        "if (*approachTask == NULL) {",
        "TrainerApproach_Delete(*approachTask);",
    ):
        expected = 2 if fragment == "SysTask **approachTask;" else 1
        if text.count(fragment) != expected:
            raise ValueError("Original task lifecycle drift: " + fragment)
    return text


def original_layout_adapt_public_header(text):
    before = "BOOL TrainerApproach_IsDone(SysTask *task);"
    if text.count(before) != 1:
        raise ValueError("Original trainer public prototype drift")
    return text



sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'compiler'))
from native_image_graph import parse_manifest as original_layout_parse_manifest, ownership as original_layout_ownership


def original_layout_original_owners(game):
    """Project original static/autoload sections into the resident root domain."""
    images = original_layout_parse_manifest(Path(game) / "main.lsf")
    owners = {}
    for obj, names in original_layout_ownership(images).items():
        domains = {name if images[name]['kind'] == 'Overlay' else 'main' for name in names}
        if len(domains) != 1:
            raise ValueError("Conflicting original owner: " + obj)
        owners[obj] = domains.pop()
    return owners


def original_layout_original_script_names(game):
    game = Path(game)
    decl = (game / "include/script.h").read_text()
    if not re.search(
        r"typedef\s+BOOL\s*\(\s*\*\s*ScrCmdFunc\s*\)"
        r"\s*\(\s*ScriptContext\s*\*\s*ctx\s*\)\s*;",
        decl,
    ):
        raise ValueError("Original script callback signature drift")

    source = (game / "src/data/fieldmap/script_cmd_table.h").read_text()
    match = re.search(
        r"const\s+ScrCmdFunc\s+gScriptCmdTable\s*\[\s*\]"
        r"\s*=\s*\{(.*?)\};", source, re.S,
    )
    if not match:
        raise ValueError("Original callback initializer unavailable")
    clean = re.sub(r"/\*.*?\*/|//[^\n]*", "", match.group(1), flags=re.S)
    names = [v.strip() for v in clean.split(",") if v.strip()]
    if not names or any(
        not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", n) for n in names
    ):
        raise ValueError("Original callback initializer requires review")
    return names





original_layout_INPUTS = {'lib/NitroDWC/src/ap_connect.c': 'c18173889587609b14cc993dc51c4982b4abf0a8a4693b0b068f29112e9d4601', 'lib/NitroDWC/src/ap_connect_control.c': '232d1850ab8e956a77926dd4ebe4214ad1e236766156ba8712431b8c2d096ff5', 'lib/NitroDWC/asm/dwc_lib_rodata.s': '005b06c27607825c74e17a436136ed908881b3de9f96142503f92ed2662fd75c'}


def original_layout_contract(game, placements):
    for source,digest in original_layout_INPUTS.items():
        if hashlib.sha256((game/source).read_bytes()).hexdigest()!=digest:
            raise ValueError('AC socket configuration source drift: '+source)
    source=(game/'lib/NitroDWC/src/ap_connect.c').read_text()
    control=(game/'lib/NitroDWC/src/ap_connect_control.c').read_text()
    copy=re.search(r'MI_CpuCopy8\(DWCi_AC_SocketConfigTemplate, cfg, (0x[0-9a-f]+)\)',source)
    size=int(copy[1],16)
    allocation=re.search(r'DWCi_AC_Globals\.p4 = DWCi_AC_Alloc\(4, (0x[0-9a-f]+)\)',control)
    if not allocation or int(allocation[1],16)!=size:
        raise ValueError('AC command allocation/copy extent mismatch')
    if 'return DWCi_AC_Globals.p4;' not in control:
        raise ValueError('AC destination ownership changed')
    raw,labels,refs=raw_layout(parse(game/'lib/NitroDWC/asm/dwc_lib_rodata.s'))
    section,start=labels['DWCi_AC_SocketConfigTemplate']
    next_label=min(p for s,p in labels.values() if s==section and p>start)
    adjacent=labels['ov00_022160F0']
    if next_label-start!=72 or adjacent!=(section,next_label) or size!=88:
        raise ValueError('AC original template/adjacent record extent changed')
    if refs.get((section,next_label))!=('sStr_NINTENDO_DS',4):
        raise ValueError('AC adjacent original guest pointer target changed')
    if placements['ov00_022160F0']['offset']-placements['DWCi_AC_SocketConfigTemplate']['offset']!=72:
        raise ValueError('AC guest source records are no longer contiguous')
    if start+size>len(raw[section]):raise ValueError('AC copy source is incomplete')
    prefix=re.search(r'typedef struct SocCfg \{(.*?)\} SocCfg;',source,re.S)[1]
    fields=re.findall(r'u32\s+(\w+)\s*;',prefix)
    if len(fields)!=9:raise ValueError('AC scalar prefix requires a new layout proof')
    return dict(representation='original guest32; no native pointer widening',
                template_size=72,allocation_size=size,copy_size=size,
                declared_scalar_prefix_size=4*len(fields),
                adjacent_record='ov00_022160F0',adjacent_bytes_copied=16,
                adjacent_pointer='sStr_NINTENDO_DS',pointer_width=4,
                unrelocated_span_sha256=hashlib.sha256(raw[section][start:start+size]).hexdigest(),
                native_SOC_Startup_admitted=False,source_hashes=original_layout_INPUTS)

import copy

sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'compiler'))
from native_data_ir import data_layouts_contracts as shared_contracts, data_layouts_validate_inputs as shared_validate_inputs
from native_image_graph import parse_manifest as shared_parse_manifest


def shared_plan(catalogs, previous=None):
    result = dict(images={}, globals={}, codes=[], register_edges=[])
    previous = previous or {}
    occupied = []
    pending = []
    pending_aliases = []
    pending_sections = []
    functions = {}
    seen_register_edges = set()
    for owner, original in sorted(catalogs.items()):
        c = copy.deepcopy(original)
        # Repeated identical original registration metadata is one edge.
        # Distinct records remain visible to the lowerer's conflict checks.
        for edge in c['register_edges']:
            fingerprint = json.dumps(
                edge, sort_keys=True, separators=(',', ':')
            )
            if fingerprint in seen_register_edges:
                continue
            seen_register_edges.add(fingerprint)
            result['register_edges'].append(edge)
        assembly = c['original_assembly_globals']
        # C aliases are grouped by overlapping ORIGINAL-plan extents, never by
        # spelling or adjacency. Existing source-validated groups provide these.
        groups = []
        for key, view in sorted(c['c_globals'].items(), key=lambda item:item[1]['offset']):
            start, end = view['offset'], view['offset']+view['size']
            if groups and start < groups[-1]['end']:
                groups[-1]['end'] = max(end, groups[-1]['end'])
                groups[-1]['views'][key] = view
            else:
                groups.append(dict(start=start, end=end, views={key:view}))
        projected = {}
        prior_views = previous.get('images', {}).get(owner, {}).get('c_globals', {})
        for group in groups:
            anchors = set()
            pinned = set()
            for key, view in group['views'].items():
                m = re.fullmatch(r'ov\d+_([0-9A-Fa-f]{8})', key)
                if m:anchors.add(int(m[1],16) - (view['offset']-group['start']))
                old = prior_views.get(key)
                if old is not None:
                    if old['size'] != view['size']:
                        raise ValueError('changed guest C object extent: '+owner+' / '+key)
                    pinned.add(old['offset'] - (view['offset']-group['start']))
            if len(anchors)>1:raise ValueError('inconsistent C address anchors: '+owner)
            if len(pinned)>1:raise ValueError('inconsistent pinned C coordinates: '+owner)
            if anchors and pinned and anchors != pinned:
                raise ValueError('original anchor conflicts with pinned C storage: '+owner)
            if anchors or pinned:
                base=next(iter(anchors or pinned))
                for key, view in group['views'].items():
                    projected[key]=dict(offset=base+view['offset']-group['start'],size=view['size'])
                occupied.append((base,base+group['end']-group['start'],owner))
            else:pending.append((owner,group))
        # An original section is one allocation, not one allocation per label.
        # Missing historical coordinates do not imply permission to relocate.
        section_plans = {}
        for section in c.get('assembly_sections', []):
            identity = (section['object'], section['section'])
            if identity in section_plans:
                raise ValueError('duplicate assembly section: '+repr(identity))
            section_plans[identity] = section

        section_coordinates = {}
        for identity, section in sorted(section_plans.items()):
            labels = section['labels']
            size = section['size']
            provisional = section['offset']
            if size < 0:
                raise ValueError('negative assembly section extent: '+repr(identity))
            for name, off in labels.items():
                view = c['assembly_globals'].get(name)
                if view != dict(offset=provisional+off, size=size-off):
                    raise ValueError('inconsistent assembly section view: '+name)
            historical = section['original_placement']
            if historical is not None:
                base = historical['address']
                if historical['size'] != size:
                    raise ValueError('historical section extent mismatch: '+repr(identity))
                for name, off in labels.items():
                    if assembly.get(name) != dict(offset=base+off,size=size-off):
                        raise ValueError('historical section coordinate mismatch: '+name)
                section_coordinates[identity] = base
                continue

            # A section already represented by C storage is not allocated twice.
            # Such aliases are resolved after all C groups have been assigned.
            if labels and all(any(
                    v['offset'] <= provisional+off and
                    provisional+size <= v['offset']+v['size']
                    for v in c['c_globals'].values())
                    for off in labels.values()):
                continue

            # Admit sections described by the original assembly parser.
            # Historical address verification remains mandatory above.
            # New sections receive relocatable Guest32 coordinates below.
            if not re.fullmatch(r"[0-9a-f]{64}", section.get("source_sha256", "")):
                raise ValueError("invalid original assembly source hash: "+repr(identity))
            if not re.fullmatch(r"[0-9a-f]{64}", section.get("bytes_sha256", "")):
                raise ValueError("missing original assembly bytes certificate: "+repr(identity))
            if section["size"] <= 0 or not labels:
                raise ValueError("invalid original assembly section extent or labels: "+repr(identity))
            if any(not isinstance(off,int) or not 0 <= off < size for off in labels.values()):
                raise ValueError("assembly label outside section: "+repr(identity))
            relocations = section.get("relocations")
            if not isinstance(relocations,list) or len(relocations) != section["relocation_count"]:
                raise ValueError("missing original assembly relocation records: "+repr(identity))
            spans = []
            for ref in relocations:
                off, width = ref["offset"], ref["width"]
                if not isinstance(off,int) or width not in (1,2,4) or not 0 <= off <= size-width:
                    raise ValueError("invalid assembly relocation span: "+repr(identity))
                if not isinstance(ref.get("expression"),str) or not ref["expression"]:
                    raise ValueError("invalid assembly relocation expression: "+repr(identity))
                spans.append((off,off+width))
            spans.sort()
            if any(a[1] > b[0] for a,b in zip(spans,spans[1:])):
                raise ValueError("overlapping assembly relocations: "+repr(identity))
            prior_sections = previous.get('images',{}).get(owner,{}).get('assembly_sections',{})
            stable_key = identity[0]+'|'+identity[1]
            prior = prior_sections.get(stable_key)
            if prior is not None:
                if (prior['size'] != size or
                        prior['source_sha256'] != section['source_sha256'] or
                        prior['labels'] != labels):
                    raise ValueError('changed pinned assembly section: '+stable_key)
                base = prior['offset']
                occupied.append((base,base+size,owner))
                section_coordinates[identity] = base
                for name,off in labels.items():
                    assembly[name] = dict(offset=base+off,size=size-off)
            else:
                pending_sections.append((owner,identity,section))
        # Legacy C-owned aliases are resolved after pending C allocations.
        pending_aliases.append((owner,c['assembly_globals'],c['c_globals'],
                                assembly,projected))
        # Assembly view sizes extend to section end; collapse overlapping views
        # within one owner before checking peer ownership.
        spans=[]
        for view in sorted(assembly.values(),key=lambda v:v['offset']):
            start,end=view['offset'],view['offset']+view['size']
            if spans and start<spans[-1][1]:spans[-1]=(spans[-1][0],max(spans[-1][1],end))
            else:spans.append((start,end))
        occupied.extend((start,end,owner) for start,end in spans if end>start)
        result['images'][owner]=dict(assembly_globals=assembly,c_globals=projected,
                                     assembly_sections={
                                         obj+'|'+sec:dict(offset=base,
                                             size=section_plans[(obj,sec)]['size'],
                                             source_sha256=section_plans[(obj,sec)]['source_sha256'],
                                             labels=section_plans[(obj,sec)]['labels'])
                                         for (obj,sec),base in section_coordinates.items()})
        for f in c['codes']:
            old=functions.get(f['key'])
            if old and old['definition'] and f['definition']:
                signature=('origin','origin_line','body_hash','params',
                           'return','local','native','varargs')
                identical=all(old.get(k)==f.get(k) for k in signature)
                shared_header=(
                    old.get('origin') and
                    Path(old['origin']).suffix=='.h' and
                    not old.get('local') and not f.get('local')
                )
                explicit=bool(old.get('coalesce') and f.get('coalesce'))
                if not (identical and (explicit or shared_header)):
                    raise ValueError('multiple guest code owners: '+f['key'])
                # Preserve canonical provenance; subsequent identical header
                # definitions reuse the same synthetic guest code identity.
                chosen=dict(old)
                chosen['coalesce']=True
            else:
                chosen=dict(f if not old or f['definition'] else old)
            chosen['address_taken']=f['address_taken'] or bool(old and old['address_taken'])
            functions[f['key']]=chosen
    for start,end,owner in occupied:
        if start<shared_MAIN_BASE or end>shared_MAIN_BASE+shared_MAIN_SIZE:raise ValueError('storage outside DS RAM')
        for other_start,other_end,peer in occupied:
            if peer!=owner and start<other_end and other_start<end:
                raise ValueError('overlapping image storage: '+owner+' / '+peer)
    cursor=(max([shared_MAIN_BASE, *[end for _,end,_ in occupied],
                 previous.get('static_end', shared_MAIN_BASE)])+15)&~15
    for owner,group in pending:
        for key,view in group['views'].items():
            result['images'][owner]['c_globals'][key]=dict(
                offset=cursor+view['offset']-group['start'],size=view['size'])
        cursor=(cursor+group['end']-group['start']+15)&~15

    # Allocate complete admitted assembly sections after existing C allocations.
    for owner,identity,section in pending_sections:
        cursor=(cursor+15)&~15
        base=cursor
        cursor+=section['size']
        key=identity[0]+'|'+identity[1]
        result['images'][owner]['assembly_sections'][key]=dict(
            offset=base,size=section['size'],
            source_sha256=section['source_sha256'],
            labels=section['labels'])
        for name,off in section['labels'].items():
            result['images'][owner]['assembly_globals'][name]=dict(
                offset=base+off,size=section['size']-off)

    # Resolve original C aliases only after every C group is placed.
    for owner,original_assembly,original_c,assembly,projected in pending_aliases:
        final_c=result['images'][owner]['c_globals']
        for name,view in original_assembly.items():
            if name in assembly:
                continue
            matches=[(key,v) for key,v in original_c.items()
                     if v['offset']<=view['offset'] and
                     view['offset']+view['size']<=v['offset']+v['size']
                     and key in final_c]
            if not matches:
                raise ValueError('unplaced original alias: '+name)
            values={final_c[key]['offset']+view['offset']-v['offset']
                    for key,v in matches}
            if len(values)!=1:
                raise ValueError('inconsistent alias coordinates: '+name)
            assembly[name]=dict(offset=values.pop(),size=view['size'])

    # Check final relocatable allocations against all pinned/original intervals.
    allocated=[]
    for owner,group in pending:
        views=result['images'][owner]['c_globals']
        first=next(iter(group['views']))
        base=views[first]['offset']-(group['views'][first]['offset']-group['start'])
        allocated.append((base,base+group['end']-group['start'],owner))
    for owner,identity,section in pending_sections:
        base=result['images'][owner]['assembly_sections'][identity[0]+'|'+identity[1]]['offset']
        allocated.append((base,base+section['size'],owner))
    for start,end,owner in allocated:
        if start<shared_MAIN_BASE or end>shared_MAIN_BASE+shared_MAIN_SIZE:
            raise ValueError('relocatable storage outside DS RAM: '+owner)
        for other_start,other_end,peer in occupied+allocated:
            if (start,end,owner)==(other_start,other_end,peer):
                continue
            if start<other_end and other_start<end:
                raise ValueError('overlapping allocated storage: '+owner+' / '+peer)
    if cursor>=shared_MAIN_BASE+shared_MAIN_SIZE:raise ValueError('guest static storage exhausted')
    for owner,c in result['images'].items():
        for name,view in [*c['assembly_globals'].items(),*c['c_globals'].items()]:
            if '|' in name:continue
            if name in result['globals']:raise ValueError('multiple storage owners: '+name)
            result['globals'][name]=view
    code_addresses=shared_allocate_code_addresses(functions, previous.get('codes', []))
    for key in sorted(functions):
        f=functions[key];f['address']=code_addresses[key]
        result['codes'].append(f)
    result['static_end']=cursor
    result['scope']='joint original data coordinates and relocatable C constants; separate explicit initializers; residency and native boundaries require admission'
    return result


def shared_extend(base, owner, original, *, borrow_base=False):
    """Retain existing DS storage/identities; never guess assembly placement.

    Image compilation only reads inherited rows. With borrow_base=True those
    rows share the input catalog; all containers edited here remain private.
    Other clients retain the independent deep-copy result by default.
    """
    # A caller's old-style declaration is not a new provider signature. Keep
    # the existing actual definition; lower.cpp checks the actual call operands
    # against it, including missing observable arguments. Never repin an ABI to
    # the declaration seen in this newly participating caller.
    from closure import merge_main_overlay_pins
    request = copy.deepcopy(original)
    known = {f['key']:f for f in base['codes']}
    private={f['name'] for f in request['codes'] if f.get('private_inline')}
    for f in base['codes']:
        if f['name'] in private and not f['local'] and (f['definition'] or f.get('referenced',True)):
            raise ValueError('unproved cross-image use of TU-private inline: '+f['name'])
    request['codes'] = [f for f in request['codes'] if f['definition'] or f['key'] not in known]
    for f in request['codes']:
        old = known.get(f['key'])
        if old and old.get('coalesce') and f['definition']:
            origin = Path(f.get('origin',''))
            if (origin.suffix == '.h' and
                    all(old.get(k) == f.get(k) for k in ('origin','origin_line','body_hash','params','return')) and
                    re.search(r'\binline\b', origin.read_text().splitlines()[f['origin_line']-1])):
                f['coalesce'] = True
    # Reuse the closure's definition-over-declaration rule. An unresolved old
    # declaration never established a callable ABI; retain its handle while
    # taking the actual original provider's signature. Actual call operands
    # must still pass lowering. Established definitions cannot be refined.
    refinements=[dict(f,address=known[f['key']]['address']) for f in request['codes']
                 if f['definition'] and f['key'] in known and not known[f['key']]['definition']]
    pins=dict(base,codes=list(merge_main_overlay_pins(base['codes'],refinements).values()))
    extra = shared_plan({owner: request}, pins)
    result = (dict(base, globals=dict(base['globals']), images=dict(base['images']),
                   register_edges=list(base['register_edges']))
              if borrow_base else copy.deepcopy(base))
    codes = {f['key']:f for f in result['codes']}
    for f in extra['codes']:
        old = codes.get(f['key'])
        if old and old['definition'] and f['definition']:
            if not (old.get('coalesce') and f.get('coalesce') and
                    all(old.get(k) == f.get(k) for k in ('origin','origin_line','body_hash','params','return'))):
                raise ValueError('competing original code owners: '+f['key'])
        if old:
            if old['definition'] and any(old.get(k) != f.get(k) for k in ('params','return','varargs')):
                raise ValueError('changed original call ABI: '+f['key'])
            assert old['address'] == f['address']
        if not old or f['definition']:
            codes[f['key']] = f
    for name, view in extra['globals'].items():
        if name in result['globals']:
            raise ValueError('competing original storage owners: '+name)
        result['globals'][name] = view
    result['codes'] = list(codes.values())
    result['images'].update(extra['images'])
    result['static_end'] = extra['static_end']
    result['register_edges'] += [e for e in extra['register_edges'] if e not in result['register_edges']]
    return result


def shared_main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('game','build','out','llvm-bin','lowerer'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--images',nargs='+',default=['OVY_0','OVY_38'])
    p.add_argument('--prior-catalog',type=Path)
    a=p.parse_args()
    for name in ('game','build','out','llvm_bin','lowerer'):
        setattr(a,name,getattr(a,name).resolve())
    a.out.mkdir(parents=True,exist_ok=True)
    (a.out/'complete.stamp').unlink(missing_ok=True)
    driver=Path(__file__).with_name('image.py');archive=driver.with_name('closure.py')
    common=['--game',str(a.game),'--build',str(a.build),'--llvm-bin',str(a.llvm_bin),'--lowerer',str(a.lowerer)]
    prepare_image = globals()['main']
    from closure import member_archive_main as archive_image
    catalogs={};prepared_images={};manifest=shared_parse_manifest(a.game/'main.lsf')
    InputEpoch = globals()['incremental_InputEpoch']
    snapshot_tools = globals()['incremental_snapshot_tools']
    epoch=InputEpoch()
    model_path=a.build/'native-graph/source-records.json'
    source_model=json.loads(model_path.read_text()) if model_path.is_file() else None
    initial=dict(images=manifest,source_model=source_model,input_epoch=epoch,
                 tools=snapshot_tools([a.lowerer,a.llvm_bin/'clang',a.llvm_bin/'clang++'],epoch=epoch))
    for owner in a.images:
        directory=a.out/owner
        prepared_images[owner]=prepare_image([*common,'--image',owner,'--out',str(directory),'--plan-only'],prepared=initial)
        catalogs[owner]=prepared_images[owner]['catalog']
    catalog=a.out/'shared.json'
    prior_path=a.prior_catalog or catalog
    if a.prior_catalog and not prior_path.is_file():
        raise ValueError('prior shared catalog missing: '+str(prior_path))
    previous=json.loads(prior_path.read_text()) if prior_path.is_file() else None
    merged=shared_plan(catalogs, previous)
    # These are native-layout blockers, not permission to widen guest memory.
    # Reuse their source guards while leaving native recipe admission blocked.
    guarded={};storage_contracts=shared_contracts()
    for owner in a.images:
        for member in manifest[owner]['objects']:
            if member not in storage_contracts:continue
            contract=storage_contracts[member];shared_validate_inputs(a.game,contract)
            guarded.update(contract['inputs'])
    merged['source_guards']=guarded
    catalog.write_text(json.dumps(merged,indent=2)+'\n')
    for owner in a.images:
        directory=a.out/owner
        result=prepared_images[owner]['compile'](merged,catalog)
        archive_image(['--coverage',str(directory/'coverage.json'),
                        '--image-dir',str(directory),'--archive',str(directory/f'libheartgold_overlay_{manifest[owner]["id"]}.a'),
                        '--ar',str(a.llvm_bin/'llvm-ar'),'--image-name',owner],coverage=result['coverage'])
    dependencies={Path(__file__).resolve(),Path(__file__).with_name('image.py').resolve(),driver,archive,a.game/'main.lsf'}
    if a.prior_catalog and prior_path.resolve()!=catalog.resolve():
        dependencies.add(prior_path.resolve())
    dependencies.update(a.game/path for path in guarded)
    dependency_paths = globals()['incremental_dependency_paths']
    for owner in a.images:
        dependencies.update(Path(path) for path in dependency_paths((a.out/owner/'image.d').read_text())
                            if not Path(path).is_relative_to(a.out))
    def escape(path):return str(path).replace('\\','\\\\').replace(' ','\\ ').replace('#','\\#').replace('$','$$')
    (a.out/'shared.d').write_text(escape(a.out/'complete.stamp')+': '+' '.join(map(escape,sorted(dependencies)))+'\n')
    (a.out/'complete.stamp').write_text(hashlib.sha256(catalog.read_bytes()).hexdigest()+'\n')

def cli_shared():
    shared_main()


from collections import Counter, defaultdict

whole_program_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(whole_program_ROOT / 'compiler'))
from native_image_graph import parse_manifest as whole_program_parse_manifest, ownership as whole_program_ownership
from native_overlay_link import provider_registry_import_records as whole_program_import_records


def whole_program_components(graph):
    """Deterministic iterative Kosaraju; whole games exceed Python's stack."""
    graph = {k: sorted(v) for k, v in sorted(graph.items())}
    reverse = {k: [] for k in graph}
    for k, peers in graph.items():
        for peer in peers:
            reverse[peer].append(k)
    seen, order = set(), []
    for root in graph:
        if root in seen:
            continue
        seen.add(root)
        stack = [(root, iter(graph[root]))]
        while stack:
            node, children = stack[-1]
            child = next(children, None)
            if child is None:
                order.append(node)
                stack.pop()
            elif child not in seen:
                seen.add(child)
                stack.append((child, iter(graph[child])))
    seen, result = set(), []
    for root in reversed(order):
        if root in seen:
            continue
        group, stack = [], [root]
        seen.add(root)
        while stack:
            node = stack.pop()
            group.append(node)
            for child in reverse[node]:
                if child not in seen:
                    seen.add(child)
                    stack.append(child)
        result.append(sorted(group))
    return sorted(result)


def whole_program_memory_constraints(catalog):
    """Check existing coordinates; alias views are not separate allocations."""
    intervals = []
    images = dict(catalog.get('images', {}))
    image_symbols = {symbol for image in images.values()
                     for field in ('assembly_globals', 'c_globals')
                     for symbol in image.get(field, {})}
    images['main'] = dict(c_globals=catalog.get('c_globals', {}),
                          assembly_globals={k: v for k, v in catalog.get('globals', {}).items()
                                            if k not in image_symbols})
    for owner, image in sorted(images.items()):
        spans = []
        for field in ('assembly_globals', 'c_globals'):
            for symbol, view in image.get(field, {}).items():
                start, size = view['offset'], view['size']
                if start < 0 or size < 0 or start + size > 2**32:
                    raise ValueError('invalid guest extent: ' + owner + '/' + symbol)
                if size:
                    spans.append((start, start + size, field, symbol))
        merged = []
        for start, end, field, symbol in sorted(spans):
            ref = (f'/images/{owner}/{field}/{symbol}' if owner != 'main' else
                   f'/{"c_globals" if field == "c_globals" else "globals"}/{symbol}')
            if merged and start < merged[-1]['end']:
                merged[-1]['end'] = max(merged[-1]['end'], end)
                merged[-1]['views'].append(ref)
            else:
                merged.append(dict(owner=owner, start=start, end=end, views=[ref]))
        intervals.extend(merged)
    reuse = []
    for i, a in enumerate(intervals):
        for b in intervals[i+1:]:
            if a['owner'] != b['owner'] and a['start'] < b['end'] and b['start'] < a['end']:
                reuse.append(dict(owners=[a['owner'], b['owner']],
                                  start=max(a['start'], b['start']), end=min(a['end'], b['end']),
                                  requirement=('conflict with permanently resident main storage'
                                               if 'main' in (a['owner'], b['owner']) else
                                               'prove exclusive original lifetimes before admission')))
    return dict(intervals=intervals, overlap_constraints=reuse,
                original_pc_placement='not established by synthetic code handles',
                relocations='existing per-member data-relocations.json; no reallocation here')


def whole_program_project(manifest, units, catalog):
    owners = whole_program_ownership(manifest)
    graph = {m: set() for m in owners}
    functions, globals_ = defaultdict(list), defaultdict(list)
    obligations, edges = [], []
    described = set()
    for ref, member, desc in units:
        if member not in owners:
            raise ValueError('description outside original manifest: ' + member)
        described.add(member)
        for field, index in (('functions', functions), ('globals', globals_)):
            for i, definition in enumerate(desc[field]):
                if definition['definition']:
                    index[definition['key']].append(dict(
                        member=member, reference=f'{ref}/{field}/{i}'))
    for key, definitions in sorted(globals_.items()):
        members = sorted({d['member'] for d in definitions})
        if len(members) > 1:
            obligations.append(dict(kind='storage-ownership', identity=key, members=members))
    for ref, member, desc in units:
        local = {f['name']: f['key'] for f in desc['functions'] if f['local']}
        for i, call in enumerate(desc['calls']):
            target = call.get('target')
            providers = functions.get(local.get(target, target), [])
            edges.append(dict(member=member, reference=f'{ref}/calls/{i}',
                              providers=providers))
            for provider in providers:
                graph[member].add(provider['member'])
            if not providers:
                obligations.append(dict(kind='unresolved-call' if target else 'dynamic-call',
                                        reference=f'{ref}/calls/{i}', target=target))
        for i, g in enumerate(desc['globals']):
            if g['definition']:
                continue
            providers = globals_.get(g['key'], [])
            for provider in providers:
                graph[member].add(provider['member'])
            if not providers:
                obligations.append(dict(kind='external-data', reference=f'{ref}/globals/{i}',
                                        identity=g['key']))
    for member in sorted(set(owners) - described):
        obligations.append(dict(kind='missing-original-description', member=member))
    # Coordinates and code identities are references into the ONE compiler
    # catalog, never allocated again by this topology analysis.
    code_refs = {f['key']: f'/codes/{i}' for i, f in enumerate(catalog['codes'])}
    for identity in sorted(functions):
        if identity not in code_refs:
            obligations.append(dict(kind='missing-code-placement', identity=identity))
    return dict(schema=1, architecture='B', admitted=False,
                representation='guest32 for original code; typed evidenced host services',
                original_members=owners, function_definitions=dict(sorted(functions.items())),
                global_definitions=dict(sorted(globals_.items())), code_catalog=code_refs,
                dependency_edges=edges, strongly_connected_regions=whole_program_components(graph),
                memory_constraints=whole_program_memory_constraints(catalog),
                obligations=obligations,
                lifecycle=dict(native_code='permanently resident',
                               visibility='original logical load/start/unload',
                               entries='explicit per-original-image entry ownership',
                               memory='original ranges may overlap only while mutually inactive',
                               unresolved=['original instruction PC identity and executable writes',
                                           'callback/task invalidation across reload',
                                           'original constructors/destructors and full startup']),
                soundness='Observed edges only. SCC separation does not establish an ABI boundary; '
                          'unknown indirect targets can join any compatible address-taken domain.')


def whole_program_main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ('game', 'build', 'out'):
        p.add_argument('--' + name, type=Path, required=True)
    a = p.parse_args()
    closure = a.build / 'provider-closure170'
    inputs = {}

    def read(path):
        raw = path.read_bytes()
        inputs[str(path.resolve())] = hashlib.sha256(raw).hexdigest()
        return json.loads(raw)

    units = []
    discovery_path = closure / 'discovery.json'
    discovery = read(discovery_path)
    discovery_reference=str(discovery_path.resolve())
    for i, record in enumerate(discovery['members']):
        if 'description' in record:
            units.append((f'{discovery_reference}#/members/{i}/description',
                          record['object'], record['description']))
    # Reuse each actual per-TU LLVM diagnosis from the existing image compiler.
    candidates = a.build / 'native-overlays/guest32-admission'
    original_images=whole_program_parse_manifest(a.game/'main.lsf')
    for directory in sorted(candidates/name for name in original_images) if candidates.is_dir() else []:
        coverage_path = directory / 'coverage.json'
        if not directory.is_dir() or not coverage_path.is_file():
            continue
        coverage = read(coverage_path)
        for member in coverage['members']:
            desc_path = directory / member['object'] / 'operations.json'
            if desc_path.is_file():
                units.append((str(desc_path.resolve()) + '#', member['object'], read(desc_path)))
    catalog_path = closure / 'catalog.json'
    catalog = read(catalog_path)
    manifest_path = a.game / 'main.lsf'
    inputs[str(manifest_path.resolve())] = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    result = whole_program_project(whole_program_parse_manifest(manifest_path), units, catalog)
    result['catalog'] = str(catalog_path.resolve())
    catalog_reference=result['catalog']
    result['memory_plan'] = dict(reference=catalog_reference + '#/images',
                                 c_globals=catalog_reference + '#/c_globals',
                                 known_globals=catalog_reference + '#/globals',
                                 production_complete=False)
    result['provider_registry'] = str(closure.resolve() / 'links/contracts/provider-registry.json')
    registry = read(Path(result['provider_registry']))
    result['provider_records'] = len(registry['definitions'])
    result['provider_abi_obligations'] = dict(
        reference=result['provider_registry'] + '#/imports',
        statuses=dict(sorted(Counter(
            r['status'] for r in whole_program_import_records(registry)).items())))
    result['compiler_coverage'] = read(closure / 'closure.json')['counts']
    # A current source mismatch invalidates discovery evidence, not merely its
    # cache. Preserve the exact member as an open obligation.
    for record in discovery['members']:
        if 'source' in record and 'sha256' in record:
            source = a.game / record['source']
            if hashlib.sha256(source.read_bytes()).hexdigest() != record['sha256']:
                result['obligations'].append(dict(kind='stale-original-description', member=record['object']))
    result['inputs'] = dict(sorted(inputs.items()))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(result, indent=2, sort_keys=True) + '\n')
    print(f"{len(result['function_definitions'])} defined identities; "
          f"{len(result['strongly_connected_regions'])} observed dependency regions; "
          f"{len(result['obligations'])} open obligations; production NOT admitted")

def cli_whole_program():
    whole_program_main()



provider_plan_DEFAULT_PLAN = Path(__file__).with_name('catalogue.json')
provider_plan_LOCK = Path(__file__).resolve().parents[3] / 'build/sources.lock.json'


def provider_plan_load(path, game, records, requested_roots, *, input_epoch=None):
    fingerprint=input_epoch.fingerprint if input_epoch is not None else lambda path:hashlib.sha256(Path(path).read_bytes()).hexdigest()
    plan = json.loads(Path(path).read_text())
    if "main_provider_plan" in plan:plan = plan["main_provider_plan"]
    if plan.get('version') != 2:
        raise ValueError('Unsupported provider plan version')
    pins = json.loads(provider_plan_LOCK.read_text())['repositories']
    if plan['source_commit'] != pins['upstream/pokeheartgold']['revision']:
        raise ValueError('Provider plan does not match the declared game pin')
    if fingerprint(game/'main.lsf') != plan['source_manifest_sha256']:
        raise ValueError('Original source manifest changed; update the provider plan explicitly')
    members = plan['members']
    names = [m['object'] for m in members]
    if not names or names != sorted(set(names)):
        raise ValueError('Provider plan must contain sorted, unique members')
    original = {r['object']: r for r in records}
    for member in members:
        name = member['object']
        record = original.get(name)
        if record is None or record['kind'] != 'C' or record['source'] != member['source']:
            raise ValueError('Provider plan ownership mismatch: '+name)
        if fingerprint(game/record['source']) != member['source_sha256']:
            raise ValueError('Provider source changed; update its declaration explicitly: '+name)
    selected = set(names)
    compiled = plan['compiled_members']
    hardware = plan['hardware_members']
    if compiled != sorted(set(compiled)) or set(compiled) & hardware.keys() or set(compiled) | hardware.keys() != selected:
        raise ValueError('Provider plan must explicitly partition compiled and hardware members')
    proof = plan['proof_ir_members']
    if proof != sorted(set(proof)) or any(m not in original or original[m]['kind']!='C' for m in proof):
        raise ValueError('Storage proof IR must name unique original C members')
    for root in requested_roots:
        if root not in plan['entrypoints']:
            raise ValueError('Entrypoint is not declared in provider plan: '+root)
        if plan['entrypoints'][root] not in selected:
            raise ValueError('Entrypoint owner is not selected: '+root)
    return plan, selected

import gzip

provider_abi_ROOT = Path(__file__).resolve().parents[2]
provider_abi_DEFAULT_ABI = Path(__file__).with_name('main_provider_abi.json.gz')


def provider_abi_sha(data):
    return hashlib.sha256(data).hexdigest()


def provider_abi_encoded(path):
    return json.dumps(str(path))[1:-1].encode()


def provider_abi_normalize_flags(flags, game, build):
    return [arg.replace(str(game), '$GAME').replace(str(build), '$BUILD') for arg in flags]


def provider_abi_generated_hash(path, build):
    # Nitroarc's guards/comments embed destination paths. Their member IDs and
    # names remain authoritative; normalize only the variable build prefix.
    data = path.read_bytes().replace(str(build).encode(), b'$BUILD')
    guard = re.sub(r'[^a-zA-Z0-9_]', '_', str(build)).encode()
    return provider_abi_sha(data.replace(guard, b'BUILD'))


def provider_abi_compiler_version(clang):
    return subprocess.check_output([str(clang), '--version'], text=True).splitlines()[0]


def provider_abi_predefines(clang, flags):
    result = subprocess.run([str(clang), *flags, '-dM', '-E', '-x', 'c', '-'],
                            input=b'', capture_output=True, check=True)
    return provider_abi_sha(result.stdout)


def provider_abi_recipe_hashes(fingerprint=None):
    # Only the ARM32 frontend contract belongs in the ABI receipt. Other cache
    # and publication helpers share its module but cannot alter declarations.
    import ast
    import inspect
    def tree(value):
        if isinstance(value,ast.AST):
            return [type(value).__name__,[(key,tree(item)) for key,item in ast.iter_fields(value)]]
        if isinstance(value,list):return [tree(item) for item in value]
        return value
    definitions=[ast.parse(inspect.getsource(function)) for function in
                 (globals()['incremental_frontend_flags'],globals()['incremental_frontend_cxx_flags'],globals()['incremental_frontend_private_overlay'])]
    module=provider_abi_ROOT/'compiler/guest32/image.py'
    if fingerprint is not None:fingerprint(module)
    result={module.relative_to(provider_abi_ROOT).as_posix():provider_abi_sha(json.dumps([tree(t) for t in definitions],separators=(',',':')).encode())}
    lower = provider_abi_ROOT.parent / 'common/guest32/lower.cpp'
    result['compiler/guest32/lower.cpp'] = fingerprint(lower) if fingerprint else provider_abi_sha(lower.read_bytes())
    paths = sorted((provider_abi_ROOT / 'compiler/guest32').glob('*.h'))
    for path in paths:
        result[path.relative_to(provider_abi_ROOT).as_posix()]=fingerprint(path) if fingerprint else provider_abi_sha(path.read_bytes())
    return result


def provider_abi_include_environment():
    return {key: os.environ.get(key) for key in ('CPATH','C_INCLUDE_PATH','CPLUS_INCLUDE_PATH')}


def provider_abi_load(path, game, build, records, adapted, flags, clang, output, *, input_epoch=None):
    fingerprint=input_epoch.fingerprint if input_epoch is not None else lambda path:provider_abi_sha(Path(path).read_bytes())
    raw = gzip.decompress(Path(path).read_bytes())
    raw = raw.replace(b'$GAME', provider_abi_encoded(game)).replace(b'$BUILD', provider_abi_encoded(build))
    data = json.loads(raw)
    contract = data['contract']
    if data.get('version') != 1:
        raise ValueError('Unsupported declared provider ABI version')
    if contract['flags'] != list(flags):
        raise ValueError('Declared ABI frontend flags changed; regenerate ABI data explicitly')
    actual_recipes = provider_abi_recipe_hashes(fingerprint)
    if contract['compiler'] != provider_abi_compiler_version(clang) or contract['recipes'] != actual_recipes:
        raise ValueError('Declared ABI compiler contract changed; regenerate ABI data explicitly')
    if contract['include_environment'] != provider_abi_include_environment():
        raise ValueError('Declared ABI include environment changed')
    if contract['predefines'] != provider_abi_predefines(clang, flags):
        raise ValueError('Declared ABI target macros changed; regenerate ABI data explicitly')
    roots = {'game': game, 'build': build}
    for scope, files in contract['inputs'].items():
        for relative, expected in files.items():
            source = roots[scope]/relative
            actual = provider_abi_generated_hash(source, build) if scope == 'build' else fingerprint(source)
            if actual != expected:
                raise ValueError('Declared ABI input changed: '+scope+'/'+relative)
    virtual = {str(Path(entry['name']).relative_to(game)): fingerprint(Path(entry['external-contents']))
               for entry in adapted}
    if virtual != contract['virtual']:
        raise ValueError('Declared ABI adaptations changed; regenerate ABI data explicitly')
    expected = [(r['object'],r.get('source'),r['kind']) for r in records]
    actual = [(r['object'],r.get('source'),r['kind']) for r in data['members']]
    if actual != expected:
        raise ValueError('Declared ABI ownership differs from the original source manifest')
    # Preserve the existing diagnostic/state-proof interface without another
    # JSON serialization of the complete table.
    output.write_bytes(raw)
    return data['members']


def provider_abi_freeze(discovery, game, build, clang, output):
    data = json.loads(Path(discovery).read_text())
    overlay = json.loads((build/'provider-discovery/frontend.json').read_text())['roots']
    virtual_by_path = {str(Path(e['external-contents'])): e for e in overlay}
    inputs = {'game': {}, 'build': {}}
    checked = {}
    clang_sha = provider_abi_sha(Path(clang).read_bytes())
    def verify(path, expected):
        path = Path(path)
        actual = checked.setdefault(str(path), provider_abi_sha(path.read_bytes())) if str(path) not in checked else checked[str(path)]
        if actual != expected:
            raise ValueError('ABI generation evidence is stale: '+str(path))
    for member in data['members']:
        if member.get('source'):
            source = game/member['source']
            inputs['game'][member['source']] = provider_abi_sha(source.read_bytes())
        if 'description' in member:
            work = build/'provider-discovery/members'/member['object']
            for receipt in ('guest.ll.receipt.json', 'description.json.receipt.json'):
                evidence = json.loads((work/receipt).read_text())
                if evidence['environment'] != {key:os.environ.get(key) for key in evidence['environment']}:
                    raise ValueError('ABI generation environment differs from verified compilation')
                if receipt.startswith('guest.ll') and evidence['inputs'][evidence['command'][0]] != clang_sha:
                    raise ValueError('ABI generation compiler differs from verified compilation')
                for source, digest in {**evidence['inputs'], **evidence['outputs']}.items():
                    verify(source, digest)
            receipt = json.loads((work/'guest.ll.receipt.json').read_text())
            if json.loads((work/'description.json').read_text()) != member['description']:
                raise ValueError('ABI description differs from verified output: '+member['object'])
            for source in receipt['inputs']:
                path = Path(source)
                if source in virtual_by_path:
                    continue
                if path.is_relative_to(game):
                    inputs['game'][path.relative_to(game).as_posix()] = provider_abi_sha(path.read_bytes())
                elif path.is_relative_to(build):
                    inputs['build'][path.relative_to(build).as_posix()] = provider_abi_generated_hash(path, build)
                elif path.name not in ('clang', 'SDKSettings.json'):
                    raise ValueError('Undeclared external ABI header: '+source)
        if member.get('kind') == 'C':
            member['frontend_diagnostic'] = '' if member.get('frontend') else 'Not a declared executable frontend; normal builds do not probe this source.'
    flags = globals()['incremental_frontend_flags']
    contract = dict(flags=provider_abi_normalize_flags(flags(game,build),game,build), compiler=provider_abi_compiler_version(clang),
        predefines=provider_abi_predefines(clang, flags(game,build)),
        include_environment=provider_abi_include_environment(),
        recipes=provider_abi_recipe_hashes(), inputs=inputs,
        virtual={str(Path(e['name']).relative_to(game)):provider_abi_sha(Path(e['external-contents']).read_bytes()) for e in overlay})
    payload = dict(version=1, provenance='ARM32 ABI declarations derived from pinned original sources; contains no executable code or objects.',
                   contract=contract, members=data['members'])
    raw = json.dumps(payload, separators=(',', ':')).encode()
    raw = raw.replace(provider_abi_encoded(game), b'$GAME').replace(provider_abi_encoded(build), b'$BUILD')
    output.write_bytes(gzip.compress(raw, mtime=0))
    return sum('description' in m for m in data['members'])

def cli_provider_abi():
    parser = argparse.ArgumentParser(description='Explicit developer-only ABI declaration generation')
    parser.add_argument('--discovery', type=Path, required=True)
    parser.add_argument('--game', type=Path, required=True)
    parser.add_argument('--build', type=Path, required=True)
    parser.add_argument('--clang', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    count = provider_abi_freeze(args.discovery.resolve(), args.game.resolve(), args.build.resolve(), args.clang.resolve(), args.output.resolve())
    print('Declared ABI descriptions:', count)


import struct

recovery_ROOT = Path(__file__).resolve().parents[2]


def recovery_deferred_blockers(report, retry=False):
    """Historical failures may be retained, but never suppress an explicit retry."""
    if report is None or retry:
        return {}
    return {r['member']: r for r in report['results']
            if not r['compiled'] and r['member'] != 'src/scrcmd_battle.o'}


def recovery_load(path, out, game):
    original_owners = globals()['original_layout_original_owners']
    recovery = json.loads(Path(path).read_text())
    report = Path(recovery['historical_report'])
    if not report.is_absolute():
        report = recovery_ROOT / report
    raw = report.read_bytes()
    if hashlib.sha256(raw).hexdigest() != recovery['historical_report_sha256']:
        raise ValueError('historical closure provenance changed')
    historical = json.loads(raw)
    floor = set(recovery['selected_members'])
    compiled = {r['member'] for r in historical['results'] if r['compiled']}
    if floor != set(historical['selected_members']):
        raise ValueError('historical selection mismatch')
    if compiled != set(recovery['previous_compiled_objects_sha256']):
        raise ValueError('historical compiled-member census mismatch')
    owners = original_owners(game)
    if any(owners.get(m) != 'main' for m in floor):
        raise ValueError('selection floor crosses original image ownership')
    recovery_historical_objects(out,recovery['previous_compiled_objects_sha256'])
    return historical, json.loads(report.with_name('catalog.json').read_text())


def recovery_historical_objects(out, expected):
    # Atomic publication retains the preceding generation. Recovery may compile
    # new dispatch domains, but must keep the original 581 objects byte-exact.
    out=Path(out)
    roots=[out]
    canonical=out.name.split('.pending-',1)[0]
    roots.extend(sorted(out.parent.glob(canonical+'.previous-*')))
    for root in roots:
        if all((root/member/'native.o').is_file() and
               hashlib.sha256((root/member/'native.o').read_bytes()).hexdigest()==digest
               for member,digest in expected.items()):
            return root
    raise ValueError('historical native object missing or changed: no intact generation')


def recovery_code_constants(path):
    """Read defined four-byte callback handles from actual ARM64 Mach-O storage."""
    data = Path(path).read_bytes()
    magic, cpu, _, kind, count, _, _, _ = struct.unpack_from('<8I', data)
    if (magic, cpu, kind) != (0xfeedfacf, 0x100000c, 1):
        raise ValueError('expected native ARM64 Mach-O object: ' + str(path))
    offset = 32
    sections = []
    symtab = None
    for _ in range(count):
        cmd, size = struct.unpack_from('<II', data, offset)
        if cmd == 0x19:
            nsects = struct.unpack_from('<I', data, offset + 64)[0]
            for j in range(nsects):
                section = offset + 72 + 80 * j
                address, extent, fileoff = struct.unpack_from('<QQI', data, section + 32)
                sections.append((address, extent, fileoff))
        if cmd == 2:
            symtab = struct.unpack_from('<4I', data, offset + 8)
        offset += size
    if symtab is None:
        raise ValueError('missing Mach-O symbol table')
    symoff, nsyms, stroff, strsize = symtab
    result = {}
    prefix = '_guest32_code_address_'
    for i in range(nsyms):
        index, typ, sect, _, value = struct.unpack_from('<IBBHQ', data, symoff + i * 16)
        if typ & 0xe0 or typ & 0x0e != 0x0e or not sect:
            continue
        name = data[stroff + index:stroff + strsize].split(b'\0', 1)[0].decode()
        if not name.startswith(prefix):
            continue
        address, extent, fileoff = sections[sect - 1]
        delta = value - address
        if delta < 0 or delta + 4 > extent or fileoff + delta + 4 > len(data):
            raise ValueError('callback constant outside initialized section: ' + name)
        result[name[len(prefix):]] = struct.unpack_from('<I', data, fileoff + delta)[0]
    return result


def recovery_verify_callbacks(out, members, catalog):
    codes = {f['name']: f for f in catalog['codes'] if not f['local']}
    count = 0
    for member in sorted(members):
        for name, value in recovery_code_constants(Path(out) / member / 'native.o').items():
            if name not in codes or codes[name]['address'] != value:
                raise ValueError('compiled original callback identity/address mismatch: ' + name)
            count += 1
    return count



if __name__ == "__main__":
    import sys
    tasks = {'image': 'cli_image', 'shared': 'cli_shared', 'whole_program': 'cli_whole_program', 'provider_abi': 'cli_provider_abi'}
    if len(sys.argv)>2 and sys.argv[1]=="--task":
        task=sys.argv[2]
        del sys.argv[1:3]
    else:
        task='image'
    globals()[tasks[task]]()
