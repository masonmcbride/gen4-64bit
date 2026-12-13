"""Account for unpublished fork work without changing the dependency's Git state."""
import hashlib
import json
import subprocess
from dependencies import LOCK_FILE, ROOT

def export():
    sdk=ROOT/'upstream/libntr'
    pins=json.loads(LOCK_FILE.read_text())
    base=pins['repositories']['upstream/libntr']['revision']
    development=pins['development']['upstream/libntr']
    patch=subprocess.check_output(['git','-C',str(sdk),'diff','--binary',base])
    others=subprocess.check_output(['git','-C',str(sdk),'ls-files','--others','--exclude-standard','-z']).decode().split('\0')
    for name in sorted(filter(None,others)):
        result=subprocess.run(['git','diff','--no-index','--binary','--','/dev/null',name],cwd=sdk,capture_output=True)
        if result.returncode not in (0,1):raise RuntimeError(result.stderr.decode())
        patch+=result.stdout
    destination=ROOT/development['patch'];destination.parent.mkdir(exist_ok=True)
    destination.write_bytes(patch)
    development['sha256']=hashlib.sha256(patch).hexdigest()
    LOCK_FILE.write_text(json.dumps(pins,indent=2)+'\n')
    print(f'Unpublished libntr work exported: {len(patch)} bytes; base pin unchanged.')

if __name__=='__main__':export()
