"""Shared, content-checked native fixtures under the canonical build tree.

Only compiler commands writing inside an active fixture workspace are reused.
Executions, compiler failures, stdin probes and other tools run every time.
"""
from contextlib import contextmanager
import atexit
import fcntl
import hashlib
import inspect
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import tempfile

from provider_software_execution import compile_step
from image import incremental_snapshot_tools as snapshot_tools, incremental_Pending as Pending

_active=[]
_tools={}
_xcrun={}
_json={}
_guard=threading.RLock()
_sessions=[]


def load_json(path):
    """Read shared build metadata once per process; callers borrow its rows."""
    path=Path(path);s=path.stat()
    identity=(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
    previous=_json.get(str(path))
    if previous is None or previous[0]!=identity:
        _json[str(path)]=(identity,json.loads(path.read_text()))
    return _json[str(path)][1]


@contextmanager
def workspace(build,test,*,work=None):
    if isinstance(test,str):
        name=test+'.script';index=0
    else:
        owner=Path(inspect.getfile(type(test))).stem
        name=f'{owner}.{type(test).__name__}.{test._testMethodName}'
        index=getattr(test,'_fixture_directory_count',0)
        test._fixture_directory_count=index+1
    # A case can create multiple independent fixture directories in a loop.
    root=Path(build).resolve()/'test-state'/name/str(index)
    root.mkdir(parents=True,exist_ok=True)
    with (root/'lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if work is None:
            work=root/'work'
            if work.exists():shutil.rmtree(work)
        work=Path(work).resolve();work.mkdir(exist_ok=True)
        scope=dict(root=root,work=work,commands=[],slots=set())
        _active.append(scope)
        try:
            yield str(work)
        finally:
            _active.remove(scope)
            # Retain current configurations, not historical fixture binaries.
            artifacts=root/'artifacts'
            if artifacts.exists():
                for child in artifacts.iterdir():
                    if child.name not in scope['slots']:shutil.rmtree(child)
            manifest=root/'commands.json'
            manifest.write_text(json.dumps(scope['commands'],separators=(',',':'))+'\n')


def session(build,name,work):
    scope=workspace(build,name,work=work);scope.__enter__();_sessions.append(scope)


def close_sessions():
    while _sessions:_sessions.pop().__exit__(None,None,None)


atexit.register(close_sessions)


def run(command,**kwargs):
    allowed={'cwd','capture_output','text','check','timeout'}
    if (not isinstance(command,(tuple,list)) or not command or
            kwargs.keys()-allowed or not _active):
        return subprocess.run(command,**kwargs)
    original=list(map(str,command));args=original[:]
    tool=Path(args[0]).name
    if tool=='xcrun' and len(args)>1 and args[1] in ('clang','clang++'):
        tool=args[1];args=args[1:]
        if tool not in _xcrun:
            _xcrun[tool]=subprocess.check_output(['/usr/bin/xcrun','--find',tool],text=True).strip()
        args[0]=_xcrun[tool]
    lower=tool=='guest32-lower'
    if tool not in ('clang','clang++','cc') and not lower:
        return subprocess.run(command,**kwargs)
    directory=Path(kwargs.get('cwd') or Path.cwd()).resolve()
    if lower:
        output_index=args.index('--diagnose')+1 if '--diagnose' in args else 2
    elif '-o' in args:output_index=args.index('-o')+1
    else:return subprocess.run(command,**kwargs)
    output=Path(args[output_index])
    if not output.is_absolute():output=directory/output
    scope=next((s for s in reversed(_active) if output.is_relative_to(s['work'])),None)
    if scope is None:return subprocess.run(command,**kwargs)
    compiler=shutil.which(args[0]);args[0]=compiler or args[0]
    sources=[str(directory/x) if not Path(x).is_absolute() else x for i,x in enumerate(args[1:],1)
             if i != output_index and Path(x).suffix in ('.c','.cpp','.s','.S','.ll','.bc','.json','.hgc')]
    # Each current source/configuration gets its own immutable compiled slot.
    key=hashlib.sha256(json.dumps([args,[(p,hashlib.sha256(Path(p).read_bytes()).hexdigest())
                                      for p in sources if Path(p).is_file()]]).encode()).hexdigest()
    slot=scope['root']/'artifacts'/key;slot.mkdir(parents=True,exist_ok=True)
    scope['slots'].add(key)
    artifact=slot/output.name
    args[output_index]=str(artifact)
    rejected=slot/'rejected'
    started=time.perf_counter()
    with _guard:
        if args[0] not in _tools:_tools.update(snapshot_tools([args[0]]))
        previous=Path.cwd()
        try:
            os.chdir(directory)
            result=compile_step(args,_tools,execute=(os.environ.get('HEARTGOLD_TEST_STATE')!='consume' or rejected.exists()),
                deadline=time.monotonic()+kwargs['timeout'] if kwargs.get('timeout') is not None else None)
        finally:
            os.chdir(previous)
    if isinstance(result,Pending):
        raise RuntimeError('Compiled fixture is missing or stale; rebuild heartgold_test_state: '+str(output))
    scope['commands'].append(dict(command=original,artifact=str(artifact),
        cache_hit=result.cache_hit,seconds=time.perf_counter()-started,returncode=result.returncode))
    if result.returncode==0:
        rejected.unlink(missing_ok=True)
        # Tests can overwrite or deliberately damage their own output safely.
        # A fresh inode avoids macOS retaining code-signing pages from a
        # previous executable configuration at this path. Publication time is
        # current, as it would be for a real linker invocation.
        with tempfile.NamedTemporaryFile(dir=output.parent,prefix='.'+output.name+'.',delete=False) as stream:
            temporary=Path(stream.name)
        try:
            shutil.copyfile(artifact,temporary)
            temporary.chmod(artifact.stat().st_mode&0o777)
            os.replace(temporary,output)
        finally:
            temporary.unlink(missing_ok=True)
    else:
        # Deliberate rejection cases execute again rather than reuse a failure.
        rejected.touch()
    stdout,stderr=result.stdout,result.stderr
    if not kwargs.get('capture_output'):
        if stdout:sys.stdout.write(stdout)
        if stderr:sys.stderr.write(stderr)
        stdout=stderr=None
    elif not kwargs.get('text'):
        stdout=stdout.encode();stderr=stderr.encode()
    completed=subprocess.CompletedProcess(original,result.returncode,stdout,stderr)
    completed.cache_hit=result.cache_hit
    if kwargs.get('check'):completed.check_returncode()
    return completed
