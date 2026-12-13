"""Provision the WSL host toolchain locally; do not install system packages."""
import hashlib
import json
from pathlib import Path
import platform
import subprocess
import sys
import tarfile
import urllib.request
from dependencies import LOCK_FILE, ROOT

def main():
    if platform.system()!='Linux' or platform.machine()!='x86_64':
        raise SystemExit('This bootstrap describes the verified WSL/Linux x86-64 build host. On macOS use the preserved Homebrew bootstrap; other hosts need explicit toolchain paths.')
    lock=json.loads(LOCK_FILE.read_text())['toolchains']
    out=ROOT/'build/toolchains';out.mkdir(parents=True,exist_ok=True)
    for item in lock['archives']:
        archive=out/item['file']
        if not archive.exists():
            temp=archive.with_suffix('.download')
            with urllib.request.urlopen(item['url']) as response,temp.open('wb') as output:
                while chunk:=response.read(1024*1024):output.write(chunk)
            temp.replace(archive)
        digest=hashlib.sha256()
        with archive.open('rb') as data:
            while chunk:=data.read(1024*1024):digest.update(chunk)
        if digest.hexdigest()!=item['sha256']:raise SystemExit(f'Toolchain checksum mismatch: {archive}')
        with tarfile.open(archive) as bundle:
            top=bundle.next().name.split('/')[0]
            if not (out/top/'bin/clang').exists():
                # Verified release archives retain their executable symlinks.
                for entry in bundle.getmembers():
                    if Path(entry.name).is_absolute() or '..' in Path(entry.name).parts:raise SystemExit('Unsafe archive member')
                bundle.extractall(out)
    subprocess.run(['uv', 'pip', 'install', '--python', sys.executable, '--target',
                    str(out/'python'), 'cmake=='+lock['cmake_version']], check=True)
    packages=lock['ubuntu_build_packages']
    subprocess.run(['apt','download',*packages],cwd=out,check=True)
    for archive in out.glob('*.deb'):
        destination='host-deps' if archive.name.startswith('libzstd-dev_') else 'shader-tools'
        subprocess.run(['dpkg-deb','-x',str(archive),str(out/destination)],check=True)

    ds_tools = ROOT / 'build/reference-ds/toolchain'
    ds_tools.mkdir(parents=True, exist_ok=True)
    subprocess.run(['apt', 'download', *lock['ubuntu_ds_packages']], cwd=ds_tools, check=True)
    for package in ds_tools.glob('*.deb'):
        subprocess.run(['dpkg-deb', '-x', package, ds_tools], check=True)

if __name__=='__main__':main()
