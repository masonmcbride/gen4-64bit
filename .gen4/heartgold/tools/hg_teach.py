"""Giratina trainer and coordinate route recorder for HeartGold Silicon / LLDB.
Requires hg_train.py beside this file. Uses native controller input; never edits save data.
"""
import json
import pathlib
import sys
import traceback
import lldb

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import hg_train as T

PATH = T.ROOT / 'local-runtime/teach_routes.json'
ROUTES = ('farm', 'heal', 'return')
KEYS = ('HP_EV','ATK_EV','DEF_EV','SPEED_EV','SPATK_EV','SPDEF_EV')
DEFENSE = {74,27,95}
DIR = {(1,0):0x10,(-1,0):0x20,(0,-1):0x40,(0,1):0x80}
S = {'mode': None, 'approved': False, 'last': None, 'mask': 0, 'age': 99, 'toward_end': True}
T.NAMES.update({487:'Giratina',74:'Geodude',27:'Sandshrew',95:'Onix',41:'Zubat',19:'Rattata'})


def load():
    path = S.get('route_path', PATH)
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    if data.get('version') != 1:
        raise RuntimeError('Unknown route file format')
    return data['routes']


def persist(routes):
    path = S.get('route_path', PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps({'version':1,'routes':routes}, indent=2)+'\n')
    tmp.replace(path)


# ARM64 offsets derived from the upstream declarations, not DS offsets.
# Never enable reads until the live native getters confirm every field.
LAYOUT = dict(location=0x38, avatar=0x78, map_object=0x30, x=0x64, z=0x6c)

def field_ptr(f):
    name = f.GetFunctionName() or f.GetSymbol().GetName() or ''
    if name != 'FieldInput_Update':
        raise RuntimeError('Probe must run at the FieldInput_Update entry breakpoint')
    if f.GetPC() != f.GetSymbol().GetStartAddress().GetLoadAddress(f.GetThread().GetProcess().GetTarget()):
        raise RuntimeError('Not at FieldInput_Update entry; x1 is not guaranteed live')
    ptr = f.FindRegister('x1').GetValueAsUnsigned()
    if not ptr:
        raise RuntimeError('Null FieldSystem pointer')
    return ptr

def getter(t, name, ptr, ret='void *'):
    if not ptr:
        raise RuntimeError('Null argument for '+name)
    return T.call(t,name,ret,'void *',f'(void *){ptr:#x}')

def raw_position(t, fs):
    loc = T.read(t,fs+LAYOUT['location'],8)
    av = T.read(t,fs+LAYOUT['avatar'],8)
    obj = T.read(t,av+LAYOUT['map_object'],8) if av else 0
    if not loc or not av or not obj:
        raise RuntimeError('Null location/avatar/map object')
    pos=(T.read(t,loc,4),T.read(t,obj+LAYOUT['x'],4),T.read(t,obj+LAYOUT['z'],4))
    if pos[0]>4095 or max(pos[1:])>65535:
        raise RuntimeError('Implausible coordinates: '+str(pos))
    return loc,av,obj,pos

def probe(t):
    S.pop('verified',None)
    f=T.frame(t)
    fs=field_ptr(f)
    # Get the authoritative pointers through the original engine, then compare
    # to the candidate memory offsets. No expression evaluation per frame.
    av=getter(t,'FieldSystem_GetPlayerAvatar',fs)
    obj=getter(t,'PlayerAvatar_GetMapObject',av)
    save=getter(t,'FieldSystem_GetSaveData',fs)
    local=getter(t,'Save_LocalFieldData_Get',save)
    loc=getter(t,'LocalFieldData_GetCurrentPosition',local)
    x=getter(t,'PlayerAvatar_GetXCoord',av,'unsigned int')
    z=getter(t,'PlayerAvatar_GetZCoord',av,'unsigned int')
    if not loc or not obj:
        raise RuntimeError('Null native getter result')
    expected=(loc,av,obj,(T.read(t,loc,4),x,z))
    observed=raw_position(t,fs)
    if observed!=expected:
        raise RuntimeError(f'ARM64 layout mismatch: getters={expected!r}, memory={observed!r}')
    S['verified']=(t.GetProcess().GetProcessID(),fs)
    T.report(f'PASS: native getters match ARM64 memory layout.\nFieldSystem={fs:#x}\nMap={expected[3][0]} X={x} Z={z}\nUse teach record farm.')
    return expected[3]

def position(f):
    t=f.GetThread().GetProcess().GetTarget()
    fs=f.FindRegister('x1').GetValueAsUnsigned()
    if not fs or S.get('verified')!=(t.GetProcess().GetProcessID(),fs):
        raise RuntimeError('Unverified FieldSystem: stop at FieldInput_Update and run teach probe')
    return raw_position(t,fs)[3]


def stop(f, msg):
    S['mask'] = 0
    S['mode'] = None
    return T.finish(f,msg)


def add(t, name, cb):
    # Field overlay may not reside in main. Require a unique loaded entry address.
    if name == 'FieldInput_Update':
        matches = t.FindFunctions(name)
        addresses = set()
        for i in range(matches.GetSize()):
            c = matches.GetContextAtIndex(i)
            fn = c.GetFunction()
            sym = c.GetSymbol()
            if not fn.IsValid() and not sym.IsValid():
                continue
            a = (fn.GetStartAddress() if fn.IsValid() else sym.GetStartAddress()).GetLoadAddress(t)
            if a != lldb.LLDB_INVALID_ADDRESS:
                addresses.add(a)
        if len(addresses) != 1:
            raise RuntimeError(f'{name}: expected one loaded entry, got {addresses}')
        addr = addresses.pop()
    else:
        addr = T.address(t,name)
    bp = t.BreakpointCreateByAddress(addr)
    T.ACTIVE.append(bp.GetID())
    if bp.GetNumLocations() != 1:
        raise RuntimeError('Unresolved breakpoint: '+name)
    set_callback(bp,cb)


def set_callback(bp, cb):
    err=bp.SetScriptCallbackFunction(__name__ + '.' + cb.__name__)
    if err is not None and hasattr(err,'Success') and not err.Success():
        raise RuntimeError('Callback registration: '+str(err))


def record_field(f,bp,internal):
    try:
        p = position(f)
        mask = f.FindRegister('x3').GetValueAsUnsigned() & 0xf0
        rows = S['rows']
        if not rows:
            rows.append({'p':list(p),'key':0})
        elif tuple(rows[-1]['p']) != p:
            # key on preceding tile is the direction used to leave it.
            prev = tuple(rows[-1]['p'])
            if p[0] == prev[0]:
                key = DIR.get((p[1]-prev[1],p[2]-prev[2]))
                if key is None:
                    raise RuntimeError(f'Nonadjacent tiles {prev} -> {p}; record while walking normally')
            else:
                key = S.get('last_key',0)
                if key not in DIR.values():
                    raise RuntimeError('Could not identify warp direction; record route again')
            rows[-1]['key'] = key
            rows.append({'p':list(p),'key':0})
        if mask in DIR.values():
            S['last_key'] = mask
        if len(rows)>4096:
            raise RuntimeError('Recording exceeded 4096 tiles')
        S['last'] = p
        return False
    except Exception:
        S['bad'] = True
        return stop(f,traceback.format_exc())


def validate(rows, name):
    if len(rows)<2:
        raise RuntimeError('Record at least two different tiles')
    if name=='farm' and len({r['p'][0] for r in rows})!=1:
        raise RuntimeError('Farm route must remain on one map')
    if len({tuple(r['p']) for r in rows})!=len(rows):
        raise RuntimeError('Record a simple path without doubling back')
    if any(r['key'] not in DIR.values() for r in rows[:-1]):
        raise RuntimeError('Missing movement direction')


def reverse(rows):
    # Reversing a warp is not generally possible from just the destination tile.
    result=[]
    for i in range(len(rows)-1,-1,-1):
        p=rows[i]['p']; key=0
        if i:
            q=rows[i-1]['p']
            if p[0]!=q[0]:
                raise RuntimeError('Record return separately for map transitions')
            key=DIR[(q[1]-p[1],q[2]-p[2])]
        result.append({'p':p,'key':key})
    return result


def concat(a,b):
    if a[-1]['p']!=b[0]['p']:
        raise RuntimeError('Routes do not join at the same tile')
    return a[:-1]+b


def plan(p, purpose):
    routes=load()
    farm=routes.get('farm')
    if not farm:
        raise RuntimeError('Record farm first')
    if purpose=='farm':
        rows=farm if S['toward_end'] else reverse(farm)
        if list(p)==rows[-1]['p']:
            S['toward_end']=not S['toward_end']; rows=reverse(rows)
    elif purpose=='heal':
        rows=concat(farm,routes['heal'])
    elif purpose=='return':
        rows=routes['return']
    else:
        raise RuntimeError('Unknown destination')
    index=next((i for i,r in enumerate(rows) if r['p']==list(p)),None)
    if index is None:
        raise RuntimeError(f'Not on recorded {purpose} path: {p}. Walk to a recorded tile.')
    return rows[index:]


def drive_field(f,bp,internal):
    try:
        p=position(f)
        S['last']=p; S['age']=0
        if S.get('path') is None:
            S['path']=plan(p,S['purpose']); S['index']=0
        rows=S['path']; i=S['index']
        if list(p)!=rows[i]['p']:
            if i+1>=len(rows) or list(p)!=rows[i+1]['p']:
                return stop(f,f'Route diverged at {p}; inspect game.')
            i+=1; S['index']=i; S['stalled']=0
        else:
            S['stalled']+=1
        if i==len(rows)-1:
            if S['purpose']!='farm':
                return stop(f,f'Arrived at {S["purpose"]}: {p}. Heal at nurse if needed; teach return to go back.')
            S['toward_end']=not S['toward_end']
            S['path']=plan(p,'farm'); S['index']=0; S['stalled']=0
            rows=S['path']; i=0
        if S['stalled']>150:
            return stop(f,f'Blocked at {p}; route stopped.')
        S['mask']=rows[i]['key']
        return False
    except Exception:
        return stop(f,traceback.format_exc())


def drive_input(f,bp,internal):
    try:
        t=f.GetThread().GetProcess().GetTarget()
        T.RUN['polls']+=1
        if T.RUN['polls']>T.RUN['limit']:
            return stop(f,'Movement budget reached; inspect then teach again.')
        S['age']+=1
        mask=S['mask'] if S['age']<=4 else 0
        a=f.FindRegister('x9').GetValueAsUnsigned()+0x88
        if a!=T.RUN['field']:
            raise RuntimeError('Input fingerprint address mismatch')
        old=T.read(t,a,4)
        e=lldb.SBError()
        n=f.GetThread().GetProcess().WriteMemory(a,((old & ~0xf0)|mask).to_bytes(4,'little'),e)
        if n!=4 or not e.Success():
            raise RuntimeError(str(e))
        return False
    except Exception:
        return stop(f,traceback.format_exc())


def encounter(f,bp,internal):
    S['mask']=0
    # Preserve an in-progress recording so teach save can recover its prefix.
    if S['mode']=='record':
        return T.finish(f,'Encounter interrupted recording. Flee manually, then restart recording.')
    return stop(f,'Encounter reached. Type teach to check species and attack policy.')


def arm_route(t,purpose):
    if not S.get('verified') or S['verified'][0]!=t.GetProcess().GetProcessID():
        raise RuntimeError('Run teach probe at FieldInput_Update first')
    S.update(mode='drive',purpose=purpose,path=None,index=0,mask=0,age=99,stalled=0,approved=False)
    try:
        T.arm(t,1800,'Battle_LaunchApp')
        set_callback(t.FindBreakpointByID(T.ACTIVE[0]),drive_input)
        set_callback(t.FindBreakpointByID(T.ACTIVE[1]),encounter)
        add(t,'FieldInput_Update',drive_field)
    except Exception:
        T.clear(t,True); S['mode']=None; raise


def desc(d):
    return '\n'.join(x for x in T.describe(d).splitlines() if not x.startswith('Policy:'))


def gain(d):
    if d['HELD_ITEM'] not in (0,215):
        raise RuntimeError('Use no held item or Macho Brace (215) for Defense training')
    return (2 if d['HELD_ITEM']==215 else 1)*(2 if d['POKERUS'] else 1)


def teach(debugger,command,result,internal):
    try:
        t=T.target(debugger); args=command.split(); cmd=args[0] if args else 'run'
        if cmd=='probe':
            T.clear(t,True); S.update(mode=None,mask=0,approved=False)
            probe(t); return
        if cmd=='stop':
            T.clear(t,True); S.update(mode=None,mask=0,approved=False); T.report('Stopped.'); return
        if cmd=='record' and len(args)==2 and args[1] in ROUTES:
            if not S.get('verified') or S['verified'][0]!=t.GetProcess().GetProcessID():
                raise RuntimeError('Run teach probe at FieldInput_Update first')
            T.clear(t,True); S.update(mode='record',name=args[1],rows=[],last_key=0,bad=False,approved=False)
            try:
                add(t,'FieldInput_Update',record_field); add(t,'Battle_LaunchApp',encounter)
            except Exception:
                T.clear(t,True); S['mode']=None; raise
            T.report('Recording '+args[1]+'. Walk normally, release keys at destination, pause externally, then teach save.')
            debugger.HandleCommand('continue'); return
        if cmd=='save':
            if S['mode']!='record' or S.get('bad'):
                raise RuntimeError('No valid recording to save')
            T.clear(t,True); S['mode']=None
            rows=S['rows']; name=S['name']; validate(rows,name)
            routes=load(); routes[name]=rows
            if 'farm' in routes and 'heal' in routes and routes['farm'][-1]['p']!=routes['heal'][0]['p']:
                raise RuntimeError('heal must start exactly at farm endpoint')
            if 'heal' in routes and 'return' in routes and (routes['heal'][-1]['p']!=routes['return'][0]['p'] or routes['heal'][0]['p']!=routes['return'][-1]['p']):
                raise RuntimeError('return must start at nurse tile and end at original cave endpoint')
            persist(routes); T.report(f'Saved {name}: {len(rows)} tiles, {rows[0]["p"]} -> {rows[-1]["p"]}\n{PATH}'); return
        if cmd=='routes':
            routes=load(); T.report(json.dumps(routes,indent=2)); return
        if cmd=='fight':
            if not S['approved']:
                raise RuntimeError('No approved encounter; use teach at Battle_LaunchApp')
            if T.frame(t).GetPC() in (T.address(t,'Battle_LaunchApp'),T.address(t,'Battle_Exit')):
                raise RuntimeError('Manually switch to Heracross and select its attack first')
            T.arm(t,1800,'Battle_Exit'); S['approved']=False
            T.report('A pulses armed; supervise move-learning prompts.'); debugger.HandleCommand('continue'); return
        if cmd not in ('run','status','heal','return'):
            raise RuntimeError('teach [probe|record farm|record heal|record return|save|routes|fight|status|heal|return|stop]')
        if S['mode']=='record':
            raise RuntimeError('Finish recording with teach save or teach stop')
        if T.frame(t).GetPC()==T.address(t,'Battle_Exit') and cmd!='status':
            T.report('Resume until back on the field, pause, then teach. Battle rewards may not yet be committed.'); return
        d=T.snapshot(t)
        if d['SPECIES']!=487:
            raise RuntimeError('Giratina must lead')
        if cmd=='status':
            T.report(desc(d)); return
        if S['approved']:
            raise RuntimeError('Approved switch battle pending: teach fight or teach stop')
        g=gain(d)
        if 'battle_type' in d:
            ok=(d['battle_type']==0 and d.get('battle_lead')==487 and d['enemy'] in DEFENSE and d['DEF_EV']+g<=252 and sum(d[k] for k in KEYS)+g<=510)
            if not ok:
                T.clear(t,True); T.report(desc(d)+'\nFlee manually; not an approved Defense encounter.'); debugger.HandleCommand('continue'); return
            if d['LEVEL']>=5 and d['MOVE1']==225 and d['MOVE1_PP']>=3 and d['HP']*4>=3*d['MAX_HP'] and not d['STATUS'] and d['LEVEL']>=d['enemy_level']:
                T.arm(t,1800,'Battle_Exit'); T.report(desc(d)+f'\nDragonBreath A pulses; +{g} Defense EVs. Supervise menus.'); debugger.HandleCommand('continue'); return
            S['approved']=True; T.clear(t,True)
            T.report(desc(d)+'\nSwitch to Heracross manually, select suitable attack, pause at move menu, teach fight.'); debugger.HandleCommand('continue'); return
        if d['DEF_EV']>=252 or d['DEF_EV']+g>252 or sum(d[k] for k in KEYS)+g>510:
            T.clear(t,True); T.report(desc(d)+'\nDefense goal reached or next KO would overshoot.'); return
        if cmd=='run' and d['LEVEL']>=5 and d['MOVE1']!=225:
            raise RuntimeError('Put DragonBreath (225) in move slot 1 first')
        need_heal=(not d['MAX_HP'] or d['HP']*4<3*d['MAX_HP'] or d['STATUS'] or (d['LEVEL']>=5 and d['MOVE1_PP']<3))
        purpose=('heal' if need_heal else 'farm') if cmd=='run' else cmd
        arm_route(t,purpose); T.report(desc(d)+'\nFollowing recorded '+purpose+' route.'); debugger.HandleCommand('continue')
    except Exception:
        T.report(traceback.format_exc())


def __lldb_init_module(debugger,internal):
    for cb in (record_field,drive_field,drive_input,encounter):
        setattr(T,cb.__name__,cb)
    debugger.HandleCommand(f'command script add --overwrite -f {__name__}.teach teach')
    T.report('teach installed: probe, record farm|heal|return, save, routes, fight, status, heal, return, stop; teach to train')

# Continuous controller. Named breakpoints are deliberately pending until the
# battle overlays load. No unverified menu is allowed to receive A pulses.
_manual_teach = teach
AUTO = {}

def log(msg):
    print('[teach] '+msg, flush=True)

def halt(f,msg):
    policy=AUTO.get('policy')
    if hasattr(policy,'paused'):
        try: policy.paused(msg)
        except Exception as error: msg+='; progress journal: '+str(error)
    if AUTO.get('native_input'):
        try: T.call(cb_target(f),'HG_TrainerSetMode','int','int','0')
        except Exception: pass
    AUTO['running']=False
    S['mask']=0
    return stop(f,'TEACH PAUSED: '+msg)

def named(t,name,cb):
    # ABI argument registers are only guaranteed at the exact entry. Keep the
    # older pending-symbol behavior for existing trainers; audited profiles
    # require a loaded, unique entry instead of LLDB's default prologue skip.
    b=(t.BreakpointCreateByAddress(T.address(t,name)) if getattr(AUTO.get('policy'),'generalized',False)
       else t.BreakpointCreateByName(name))
    if not b.IsValid(): raise RuntimeError('Cannot create breakpoint '+name)
    T.ACTIVE.append(b.GetID()); set_callback(b,cb)
    AUTO.setdefault('hooks',{})[name]=b.GetID()
    return b

def resolved(t,name):
    n=AUTO['hooks'].get(name)
    if n is None: return False
    b=t.FindBreakpointByID(n)
    return b.IsValid() and b.GetNumResolvedLocations()==1

def reg(f,n): return f.FindRegister(n).GetValueAsUnsigned()

def setreg(f,n,value):
    if not f.FindRegister(n).SetValueFromCString(hex(value)):
        raise RuntimeError('Could not set input return register '+n)

def cb_target(f): return f.GetThread().GetProcess().GetTarget()

def choose_return(f,value):
    # Let the native cursor/touch function run, then replace only its input
    # result. Caller still does all original menu cleanup and battle logic.
    t=cb_target(f); lr=reg(f,'lr')
    if not lr: raise RuntimeError('Missing return address')
    b=t.BreakpointCreateByAddress(lr)
    if b.GetNumLocations()!=1:
        t.BreakpointDelete(b.GetID()); raise RuntimeError('Ambiguous input return')
    b.SetOneShot(True); b.SetThreadID(f.GetThread().GetThreadID())
    AUTO['returns'][b.GetID()]=value
    T.ACTIVE.append(b.GetID())
    commands=lldb.SBStringList()
    commands.AppendString('script '+__name__+'.menu_return_command()')
    b.SetCommandLineCommands(commands)

def menu_return_command():
    thread=lldb.debugger.GetSelectedTarget().GetProcess().GetSelectedThread()
    f=thread.GetFrameAtIndex(0)
    try:
        bid=thread.GetStopReasonDataAtIndex(0)
        value=AUTO['returns'].pop(bid)
        if bid in T.ACTIVE: T.ACTIVE.remove(bid)
        if not AUTO['running'] or AUTO['phase']!='battle':
            raise RuntimeError('Menu return outside active battle automation')
        setreg(f,'x0',value)
        lldb.debugger.HandleCommand('continue')
    except Exception:
        halt(f,traceback.format_exc())


def auto_main_cursor(f,bp,internal):
    try:
        if AUTO['phase']!='battle' or not AUTO.get('menu_ready'): return halt(f,'Unexpected command menu')
        if reg(f,'x1')!=0: return False  # native cursor initialization
        action=AUTO['action']
        choose_return(f,{'attack':0,'switch':2,'flee':3}[action])
        AUTO['menu_ready']=False
        if action=='switch': AUTO['switch_pending']=True
        return False
    except Exception: return halt(f,traceback.format_exc())

def auto_move_cursor(f,bp,internal):
    try:
        if AUTO['phase']!='battle' or AUTO['action']!='attack': return halt(f,'Unexpected move menu')
        if reg(f,'x1')==0: choose_return(f,AUTO['move_slot']+1)
        return False
    except Exception: return halt(f,traceback.format_exc())

def auto_party_touch(f,bp,internal):
    try:
        if AUTO['phase']!='battle' or not AUTO.get('switch_pending'): return halt(f,'Unexpected party menu')
        caller=f.GetThread().GetFrameAtIndex(1).GetFunctionName() or ''
        if caller=='BattlePartyMenu_HandlePartyListSelection' and not AUTO.get('party_picked'):
            choose_return(f,getattr(AUTO.get('policy'),'helper_slot',1)); AUTO['party_picked']=True
        elif caller=='BattlePartyMenu_GetMonMenuInput' and AUTO.get('party_picked'):
            choose_return(f,0)
        return False
    except Exception: return halt(f,traceback.format_exc())

def auto_party_result(f,bp,internal):
    try:
        if reg(f,'x2')!=0:return False
        if AUTO['phase']!='battle' or not AUTO.get('switch_pending') or reg(f,'x3')!=getattr(AUTO.get('policy'),'helper_slot',1):
            return halt(f,'Unexpected party selection; choose Heracross manually. No result changed.')
        AUTO['switch_pending']=False
        return False
    except Exception: return halt(f,traceback.format_exc())

def auto_choice(f,bp,internal):
    if AUTO['phase']=='battle':
        return halt(f,'Move-learning or other battle decision. Resume manually to see the prompt; no answer selected.')
    return False

def auto_call(t,name,ret,types,args):
    # Same expression mechanism as hg_train, but allows the battle overlay.
    matches=t.FindFunctions(name); addresses=set()
    for i in range(matches.GetSize()):
        c=matches.GetContextAtIndex(i); fn=c.GetFunction(); sy=c.GetSymbol()
        if fn.IsValid() or sy.IsValid():
            a=(fn.GetStartAddress() if fn.IsValid() else sy.GetStartAddress()).GetLoadAddress(t)
            if a!=lldb.LLDB_INVALID_ADDRESS: addresses.add(a)
    if len(addresses)!=1: raise RuntimeError('Expected unique loaded '+name)
    a=addresses.pop(); opt=lldb.SBExpressionOptions(); opt.SetIgnoreBreakpoints(True); opt.SetUnwindOnError(True); opt.SetTimeoutInMicroSeconds(2000000)
    v=T.frame(t).EvaluateExpression(f'(({ret} (*)({types})){a:#x})({args})',opt)
    if not v.GetError().Success(): raise RuntimeError(name+': '+str(v.GetError()))
    return v.GetValueAsUnsigned()

def mon_info(t,ptr):
    fs=T.fields()
    keys=['SPECIES','LEVEL','HP','MAX_HP','STATUS']+[f'MOVE{i}' for i in range(1,5)]+[f'MOVE{i}_PP' for i in range(1,5)]
    return {k:T.mondata(t,ptr,k,fs) for k in keys}

def auto_snapshot(t):
    if hasattr(AUTO.get('policy'),'snapshot'):return AUTO['policy'].snapshot(t)
    d=T.snapshot(t)
    policy=AUTO.get('policy')
    if policy:
        fs=T.fields()
        for key in ['PERSONALITY']+[f'MOVE{i}' for i in range(2,5)]+[f'MOVE{i}_PP' for i in range(2,5)]:
            d[key]=T.mondata(t,d['pointer'],key,fs)
        policy.validate_mon(d)
        if AUTO.setdefault('personality',d['PERSONALITY'])!=d['PERSONALITY']:
            raise RuntimeError('The lead Giratina changed; stop and inspect the party')
    return d

def auto_ev_key(): return AUTO['policy'].ev_key if AUTO.get('policy') else 'DEF_EV'
def auto_goal(): return AUTO['policy'].goal if AUTO.get('policy') else 252
def auto_gain(d): return AUTO['policy'].gain(d) if AUTO.get('policy') else gain(d)
def auto_label(): return AUTO['policy'].label if AUTO.get('policy') else 'Defense'
def auto_helper(t,d):
    if hasattr(AUTO.get('policy'),'helper'):return AUTO['policy'].helper(t)
    return get_helper(t) if not AUTO.get('policy') and d['LEVEL']<5 else None

def get_helper(t):
    save=T.call(t,'SaveData_Get','void *'); party=T.call(t,'SaveArray_Party_Get','void *','void *',f'(void *){save:#x}')
    if T.call(t,'Party_GetCount','int','void *',f'(void *){party:#x}')<2: raise RuntimeError('Heracross must be in slot 2')
    ptr=T.call(t,'Party_GetMonByIndex','void *','void *, int',f'(void *){party:#x}, 1')
    d=mon_info(t,ptr)
    if d['SPECIES']!=214: raise RuntimeError('Heracross must be in slot 2')
    return d

# Prefer super-effective moves; otherwise use known damaging moves only.
HELPER_MOVES=(370,280,249,179,67,69,30,31,332,224,65,33)
def attack_slot(d,helper=False):
    if helper and hasattr(AUTO.get('policy'),'helper_attack_slot'):return AUTO['policy'].helper_attack_slot(d)
    if AUTO.get('policy') and not helper: return AUTO['policy'].attack_slot(d)
    for move in (HELPER_MOVES if helper else (225,)):
        for i in range(1,5):
            if d[f'MOVE{i}']==move and d[f'MOVE{i}_PP']>0: return i-1
    return None

def auto_command_menu(f,bp,internal):
    try:
        if AUTO['phase']!='battle': return halt(f,'Unexpected battle command')
        # EmitSetCommandSelectionMenu(BattleSystem*, BattleContext*, battler, partySlot)
        if reg(f,'x2')!=0: return False
        bs=reg(f,'x0'); slot=reg(f,'x3'); t=cb_target(f)
        policy=AUTO.get('policy'); general=getattr(policy,'generalized',False)
        helper_slot=getattr(policy,'helper_slot',1)
        if slot not in (0,helper_slot): return halt(f,'Unexpected active party slot '+str(slot))
        if AUTO.get('policy') and not general and slot!=0: return halt(f,'HP farming requires Giratina to stay active')
        if AUTO.get('switch_pending'): return halt(f,'Switch did not complete; inspect party menu')
        AUTO['turns']+=1
        if AUTO['turns']>20: return halt(f,'Battle turn limit reached')
        ptr=auto_call(t,'BattleSystem_GetPartyMon','void *','void *, int, int',f'(void *){bs:#x}, 0, {slot}')
        d=mon_info(t,ptr)
        if general: policy.validate_active(t,ptr,d,slot)
        elif d['SPECIES']!=(487 if slot==0 else 214): return halt(f,'Unexpected active species')
        # Sleep uses the low three status bits as a turn counter. Keep choosing
        # the attack so the original battle engine advances sleep/wake turns.
        unsafe_status=d['STATUS']
        if getattr(AUTO.get('policy'),'wait_out_sleep',False): unsafe_status &= ~0x7
        if d['HP']*3<d['MAX_HP'] or d['HP']==0 or unsafe_status:
            action='flee'; AUTO['need_heal']=True
        elif not AUTO['approved']: action='flee'
        elif general and slot==0 and policy.switch_training: action='switch'
        elif slot==0 and AUTO['lead_level']<5 and not AUTO.get('policy'):
            action='switch'
        else:
            move=attack_slot(d,slot==helper_slot and slot!=0)
            if move is None: action='flee'; AUTO['need_heal']=True
            else: action='attack'; AUTO['move_slot']=move
        AUTO.update(action=action,menu_ready=True)
        return False
    except Exception: return halt(f,traceback.format_exc())

def auto_encounter(f,bp,internal):
    try:
        if hasattr(AUTO.get('policy'),'encounter'):return AUTO['policy'].encounter(f)
        if AUTO['phase']!='field': return halt(f,'Unexpected encounter during non-field state')
        t=cb_target(f)
        if AUTO.get('native_input') and T.call(t,'HG_TrainerSetMode','int','int','2')!=0:
            return halt(f,'Unexpected encounter while travelling or native controller stopped')
        if AUTO.get('native_input'):
            required=('BattleInput_CursorMove_MainMenu','BattleInput_CursorMove_FightMenu',
                'BattleController_EmitSelectCommand','BattleController_EmitDrawYesNoBox',
                'BattleInput_CreateKeepForgetMenuObjects','BattleInput_CreateGiveUpOnMoveMenuObjects')
            if not all(resolved(t,name) for name in required):
                return halt(f,'Required battle decision hooks are not resolved; native input stopped')
        d=auto_snapshot(t); g=auto_gain(d); key=auto_ev_key(); goal=auto_goal()
        if d.get('battle_type')!=0 or d.get('battle_lead')!=487: return halt(f,'Not a wild Giratina encounter')
        if d['SPECIES']!=487: return halt(f,'Giratina not leading')
        allowed=AUTO['policy'].species if AUTO.get('policy') else DEFENSE
        ok=d['enemy'] in allowed and d[key]+g<=goal and sum(d[k] for k in KEYS)+g<=510 and S.get('purpose')=='farm'
        AUTO.update(phase='battle', approved=ok, lead_level=d['LEVEL'], before=d[key],
            before_evs=tuple(d[k] for k in KEYS), expected=g if ok else 0, turns=0, menu_ready=False,
            action=None, switch_pending=False, party_picked=False, budget=0)
        S['mask']=0
        log(f"{T.NAMES.get(d['enemy'],d['enemy'])} Lv {d['enemy_level']}; {'train' if ok else 'flee'}; Giratina Lv {d['LEVEL']} {auto_label()} EVs {d[key]}/{goal}")
        return False
    except Exception: return halt(f,traceback.format_exc())

def auto_exit(f,bp,internal):
    if AUTO['phase']!='battle': return halt(f,'Unexpected Battle_Exit')
    if hasattr(AUTO.get('policy'),'exit_battle'):
        try:AUTO['policy'].exit_battle(f)
        except Exception:return halt(f,traceback.format_exc())
    AUTO.update(phase='after_battle',budget=0,menu_ready=False)
    S.update(mask=0,path=None)
    if AUTO.get('native_input'):
        cb_target(f).FindBreakpointByID(AUTO['field_hook']).SetEnabled(True)
    return False

def need_heal(d,helper=None):
    if AUTO.get('policy'):
        policy=AUTO['policy']
        return policy.need_heal(d) or bool(helper and hasattr(policy,'helper_need_heal') and policy.helper_need_heal(helper))
    if not d['MAX_HP'] or d['HP']*4<d['MAX_HP']*3 or d['STATUS']: return True
    if d['LEVEL']>=5 and d['MOVE1_PP']<3: return True
    if helper and (helper['HP']*4<helper['MAX_HP']*3 or helper['STATUS'] or attack_slot(helper,True) is None): return True
    return False

def choose_path(p,purpose):
    S.update(purpose=purpose,path=None,index=0,stalled=0,mask=0,age=99)
    if purpose=='farm':
        farm=load()['farm']; S['toward_end']=list(p)!=farm[-1]['p']
    S['path']=plan(p,purpose)

def auto_field(f,bp,internal):
    try:
        t=cb_target(f)
        if AUTO['phase']=='battle': return halt(f,'Field resumed before Battle_Exit')
        if AUTO['phase']=='starting' or not S.get('verified'):
            if not S.get('verified'): probe(t)
            p=position(f); AUTO.update(phase='field',budget=0,refresh=True)
            if hasattr(AUTO.get('policy'),'field_started'):AUTO['policy'].field_started(t)
        else: p=position(f)
        if AUTO['phase']=='after_battle':
            AUTO.update(phase='field',budget=0,refresh=True)
            d=auto_snapshot(t); key=auto_ev_key()
            if hasattr(AUTO.get('policy'),'after_battle'):
                message=AUTO['policy'].after_battle(t,d)
                if message:return halt(f,message)
            else:
                delta=d[key]-AUTO['before']
                if delta not in (0,AUTO['expected']) or (not AUTO['approved'] and delta): return halt(f,f'Unexpected {auto_label()} EV delta '+str(delta))
                if AUTO.get('policy'): AUTO['policy'].verify_evs(AUTO['before_evs'],tuple(d[k] for k in KEYS),AUTO['expected'])
                AUTO['empty_battles']=AUTO.get('empty_battles',0)+1 if AUTO['approved'] and not delta else 0
                if AUTO['empty_battles']>=3: return halt(f,f'Three approved battles awarded no EVs; inspect Giratina')
                log(f"Giratina Lv {d['LEVEL']}: {auto_label()} EVs {d[key]}/{auto_goal()} (+{delta})")
        if AUTO['phase']=='healing':
            # Do not leave the nurse until normal game dialogue has finished and
            # the party's persistent HP and PP reflect healing.
            if p!=tuple(load()['heal'][-1]['p']): return halt(f,'Moved away from Nurse Joy')
            if AUTO['budget']>=120 and AUTO['budget']-AUTO.get('last_heal_check',0)>=30:
                AUTO['last_heal_check']=AUTO['budget']
                d=auto_snapshot(t); helper=auto_helper(t,d)
                script_busy=(AUTO['policy'].script_busy(t) if hasattr(AUTO.get('policy'),'script_busy') else False)
                if d['HP']==d['MAX_HP'] and not d['STATUS'] and not need_heal(d,helper) and not script_busy:
                    AUTO.update(phase='field',budget=0,need_heal=False,refresh=False)
                    choose_path(p,'return'); log('Healed; returning to farming path')
            if AUTO['phase']=='healing': return False
        if AUTO.pop('refresh',False):
            d=auto_snapshot(t); g=auto_gain(d); key=auto_ev_key(); goal=auto_goal()
            if AUTO.get('policy'):AUTO['policy'].validate_mon(d)
            elif d['SPECIES']!=487: return halt(f,'Giratina must lead')
            if d[key]>=goal: return halt(f,f"{auto_label()} training complete: {d[key]} EVs")
            if d[key]+g>goal or sum(d[k] for k in KEYS)+g>510: return halt(f,f'Next KO would overshoot; remove EV-boosting item or finish the remainder manually')
            if not AUTO.get('policy') and d['LEVEL']>=5 and d['MOVE1']!=225: return halt(f,f'Put DragonBreath first before resuming')
            helper=auto_helper(t,d)
            heal=need_heal(d,helper) or AUTO.get('need_heal',False)
            routes=load(); nurse=tuple(routes['heal'][-1]['p'])
            # When interrupted en route, rejoin the corresponding recorded path.
            prior=S.get('purpose')
            if p==nurse:
                if heal:
                    AUTO.update(phase='healing',budget=0,last_heal_check=0); S['mask']=0; return False
                purpose='return'
            elif prior in ('heal','return') and p in [tuple(r['p']) for r in routes[prior]]: purpose=prior
            elif AUTO.get('policy') and not heal and p in [tuple(r['p']) for r in routes['return']]: purpose='return'
            elif AUTO.get('policy') and heal and p in [tuple(r['p']) for r in routes['heal']]: purpose='heal'
            else: purpose='heal' if heal else 'farm'
            choose_path(p,purpose)
            if hasattr(AUTO.get('policy'),'field_ready'):AUTO['policy'].field_ready(t,purpose)
        S['last']=p; S['age']=0
        rows=S['path']; i=S['index']
        if list(p)!=rows[i]['p']:
            if i+1>=len(rows) or list(p)!=rows[i+1]['p']: return halt(f,f'Route diverged at {p}')
            i+=1; S['index']=i; S['stalled']=0
        else: S['stalled']+=1
        if i==len(rows)-1:
            purpose=S['purpose']
            if purpose=='heal':
                AUTO.update(phase='healing',budget=0,last_heal_check=0); S['mask']=0; log('At Nurse Joy; healing'); return False
            if purpose=='return':
                if AUTO.get('headbutt'):
                    S.update(purpose='farm',mask=0,path=None)
                    AUTO['budget']=0
                    return False
                choose_path(p,'farm'); AUTO['budget']=0
            else:
                S['toward_end']=not S['toward_end']; S['path']=plan(p,'farm'); S['index']=0; S['stalled']=0; AUTO['budget']=0
            rows=S['path']; i=0
        if S['stalled']>240: return halt(f,f'Blocked at {p}')
        if hasattr(AUTO.get('policy'),'movement'):
            AUTO['policy'].movement(t,rows[i])
        S['mask']=rows[i]['key']
        return False
    except Exception: return halt(f,traceback.format_exc())

def auto_input(f,bp,internal):
    try:
        t=cb_target(f); phase=AUTO['phase']; AUTO['budget']+=1; n=AUTO['budget']
        if n>(12000 if phase=='battle' else 3600): return halt(f,f'{phase} input timeout')
        mask=0
        if phase=='field':
            if S.get('surf_action'):
                mask=S['surf_facing'] if n<=12 else (1 if n%18==1 else 0)
            elif AUTO.get('headbutt') and S.get('purpose')=='farm':
                mask=AUTO.get('tree_facing',0) if n<=12 else (1 if n%18==1 else 0)
            else:
                S['age']+=1; mask=S['mask'] if S['age']<=4 else 0
        elif phase=='healing':
            facing=AUTO.get('heal_facing',0)
            mask=facing if facing and n<=12 else (1 if n%18==1 else 0)
        elif phase=='battle':
            # If battle overlay symbols were stripped, never blindly mash A.
            required=('BattleInput_CursorMove_MainMenu','BattleInput_CursorMove_FightMenu','BattleController_EmitSelectCommand','BattleController_EmitDrawYesNoBox','BattleInput_CreateKeepForgetMenuObjects','BattleController_EmitPrintSendOutMessage')
            if all(resolved(t,name) for name in required):
                # Before a switch, party selection must have its own resolved
                # native touch hook. If absent, stop instead of choosing at random.
                if AUTO.get('switch_pending') and not AUTO.get('party_picked'):
                    if resolved(t,'BattlePartyMenu_CheckTouchHitbox'): mask=0
                    elif n%120==0: return halt(f,'Battle party menu hook not loaded; switch to Heracross manually')
                else: mask=1 if n%12==1 else 0
            elif n>480: return halt(f,'Required battle or move-learning breakpoint unavailable')
        a=reg(f,'x9')+0x88
        if a!=T.RUN['field']: return halt(f,'Input address fingerprint mismatch')
        old=T.read(t,a,4); e=lldb.SBError()
        size=t.GetProcess().WriteMemory(a,((old & ~0xf3)|mask).to_bytes(4,'little'),e)
        if size!=4 or not e.Success(): return halt(f,str(e))
        return False
    except Exception: return halt(f,traceback.format_exc())

def auto_start(t,policy=None,route_path=None,heal_facing=0):
    if route_path is None: S.pop('route_path',None)
    else: S['route_path']=route_path
    routes=load()
    if any(k not in routes for k in ROUTES): raise RuntimeError('Record the farming path and healing round trip first')
    for k in ROUTES: validate(routes[k],k)
    concat(routes['farm'],routes['heal']); concat(routes['heal'],routes['return'])
    if routes['return'][-1]['p']!=routes['farm'][-1]['p']: raise RuntimeError('Return endpoint does not match farming endpoint')
    if policy: policy.validate_routes(routes)
    if not S.get('verified') or S['verified'][0]!=t.GetProcess().GetProcessID(): S.pop('verified',None)
    AUTO.clear(); AUTO.update(running=True,phase='starting',budget=0,returns={},hooks={},need_heal=False,
        policy=policy,heal_facing=heal_facing)
    S.update(mode='auto',mask=0,path=None,purpose=None)
    install_auto_hooks(t,auto_field)

def install_auto_hooks(t,field_callback,native_input=False):
    try:
        if native_input:
            T.clear(t,True)
            add(t,'Battle_LaunchApp',auto_encounter)
        else:
            T.arm(t,1800,'Battle_LaunchApp')
            set_callback(t.FindBreakpointByID(T.ACTIVE[0]),auto_input)
            set_callback(t.FindBreakpointByID(T.ACTIVE[1]),auto_encounter)
        add(t,'FieldInput_Update',field_callback)
        AUTO['field_hook']=T.ACTIVE[-1]
        add(t,'Battle_Exit',auto_exit)
        for name,cb in [('BattleInput_CursorMove_MainMenu',auto_main_cursor),('BattleInput_CursorMove_FightMenu',auto_move_cursor),('BattleController_EmitSelectCommand',auto_command_menu),('BattleController_EmitDrawYesNoBox',auto_choice),('BattleInput_CreateKeepForgetMenuObjects',auto_choice),('BattleInput_CreateGiveUpOnMoveMenuObjects',auto_choice),('BattlePartyMenu_CheckTouchHitbox',auto_party_touch),('BattleController_EmitPrintSendOutMessage',auto_party_result)]: named(t,name,cb)
        if hasattr(AUTO.get('policy'),'install'):AUTO['policy'].install(t)
    except Exception:
        T.clear(t,True); AUTO['running']=False; raise

def teach(debugger,command,result,internal):
    args=command.strip().split()
    if args and args[0]=='staryu':
        try:
            from hg_staryu import command_staryu
            return command_staryu(sys.modules[__name__],debugger,' '.join(args[1:]),result,internal)
        except Exception:T.report(traceback.format_exc());return
    if args and args[0]=='hp':
        from hg_hoothoot import command_hp
        return command_hp(sys.modules[__name__],debugger,' '.join(args[1:]),result,internal)
    if S.get('route_path',PATH)!=PATH:
        if args and args[0]=='stop':
            AUTO['running']=False
            return _manual_teach(debugger,command,result,internal)
        if AUTO.get('running') or S.get('mode') in ('record','hp_probe'):
            T.report('HP recorder/trainer is active; use teach hp stop before switching modes.');return
        S.pop('route_path',None)
    if args and args[0] not in ('auto','run'):
        if args[0]=='stop': AUTO['running']=False
        return _manual_teach(debugger,command,result,internal)
    try:
        t=T.target(debugger)
        if T.frame(t).GetPC() in (T.address(t,'Battle_LaunchApp'),T.address(t,'Battle_Exit')):
            raise RuntimeError('Start teach on the field, outside battle')
        auto_start(t)
        T.report('Continuous Defense training armed. Move-learning/unknown UI stops before selection. Existing recorded routes retained.')
        debugger.HandleCommand('continue')
    except Exception: T.report(traceback.format_exc())

def __lldb_init_module(debugger,internal):
    debugger.HandleCommand(f'command script add --overwrite -f {__name__}.teach teach')
    T.report('teach installed: teach (Defense), teach hp (Hoothoot), teach staryu help (Staryu/Starmie), teach stop, teach status, teach routes')
