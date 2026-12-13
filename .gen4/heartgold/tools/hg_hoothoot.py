"""National Park Hoothoot HP farming, exposed as `teach hp` by hg_teach.

Record two things using normal play:
  teach hp record farm   -- walk one grass strip, then pause; teach hp save
  teach hp record heal   -- from that endpoint, visit and use Nurse Joy,
                            walk back to the endpoint, pause; teach hp save
  teach hp               -- repeat DragonBreath battles and healing to 252 HP EVs

For an Ecruteak Headbutt tree, start facing the tree with menus closed:
  teach hp tree record heal -- walk to Nurse Joy, heal once, return to this tile
  teach hp save             -- pause in LLDB first; save both route directions
  teach hp tree             -- farm Hoothoot and replay the healing trip

The healing script breakpoint marks the nurse tile/facing automatically. Map
warps are recorded in each direction; no guessed inverse warp coordinates.
Only controller/menu input is automated. Pokemon data and saves are never edited.
"""
import json
import traceback

H = None
HP_ROUTE_NAME = 'teach_hoothoot_hp_routes.json'
TREE_ROUTE_NAME = 'teach_ecruteak_tree_hp_routes.json'
EV_KEYS = ('HP_EV','ATK_EV','DEF_EV','SPEED_EV','SPATK_EV','SPDEF_EV')
DIRECTIONS = {(1,0):16,(-1,0):32,(0,-1):64,(0,1):128}
FACING = {0:64,1:128,2:32,3:16}  # original DIR_NORTH/SOUTH/WEST/EAST


class EcruteakHeadbuttHP:
    """Only Hoothoot gives HP EVs in Ecruteak's Headbutt encounter tables."""
    ev_key = 'HP_EV'
    label = 'HP'
    goal = 252
    species = frozenset({163})
    wait_out_sleep = True

    @staticmethod
    def gain(d): return HoothootHP.gain(d)
    @staticmethod
    def attack_slot(d): return HoothootHP.attack_slot(d)
    @staticmethod
    def validate_mon(d): return HoothootHP.validate_mon(d)
    @staticmethod
    def need_heal(d): return HoothootHP.need_heal(d)
    @staticmethod
    def verify_evs(before,after,expected): return HoothootHP.verify_evs(before,after,expected)


def tree_field(f,bp,internal):
    try:
        t=H.cb_target(f)
        if H.AUTO['phase']=='after_battle' and not H.S.get('verified'):
            H.probe(t)
        if H.S.get('purpose') in ('heal','return') or H.AUTO['phase']=='healing':
            return H.auto_field(f,bp,internal)
        if H.AUTO['phase']=='battle':return H.halt(f,'Field resumed before Battle_Exit')
        if H.AUTO['phase']=='starting':
            H.probe(t)
            p=H.position(f)
            fs=H.S['verified'][1]
            avatar=H.getter(t,'FieldSystem_GetPlayerAvatar',fs)
            facing=H.getter(t,'PlayerAvatar_GetFacingDirection',avatar,'unsigned int')
            offsets={0:(0,-1),1:(0,1),2:(-1,0),3:(1,0)}
            table=next(row for row in json.loads((H.T.ROOT/'upstream/pokeheartgold/files/arc/headbutt.json').read_text())['tables'] if row['Map']=='T27')
            trees={(v['x'],v['y']) for group in table['Trees'] for v in group}
            dx,dz=offsets[facing]
            if p[0]!=78 or (p[1]+dx,p[2]+dz) not in trees:
                return H.halt(f,f'Face a Headbutt tree in Ecruteak first. Current position: {p}')
            H.AUTO['tree_position']=p
            H.AUTO['tree_facing']=FACING[facing]
            config=read_config()
            if config.get('tree'):
                validate_tree_config(config)
                if config['tree']['p']!=list(p) or config['tree']['facing']!=FACING[facing]:
                    return H.halt(f,'This is not the recorded tree tile/facing; record its healing trip first')
                H.AUTO['heal_facing']=config.get('heal_facing',0)
        elif H.position(f)!=H.AUTO['tree_position']:
            return H.halt(f,'Moved away from the recorded Headbutt tree')
        if H.AUTO['phase'] not in ('starting','after_battle'):return False
        d=H.auto_snapshot(t)
        HoothootHP.validate_mon(d)
        if H.AUTO['phase']=='after_battle':
            before=H.AUTO['before_evs'];after=tuple(d[k] for k in EV_KEYS)
            HoothootHP.verify_evs(before,after,H.AUTO['expected'])
            delta=after[0]-before[0]
            H.AUTO['empty_battles']=H.AUTO.get('empty_battles',0)+1 if H.AUTO['approved'] and not delta else 0
            if H.AUTO['empty_battles']>=3:return H.halt(f,'Three approved battles awarded no EVs; inspect Giratina')
            H.log(f"Giratina HP EVs: {d['HP_EV']}/252 (+{delta})")
        if d['HP_EV']>=252:return H.halt(f,f"HP training complete: {d['HP_EV']} HP EVs")
        gain=HoothootHP.gain(d)
        if d['HP_EV']+gain>252 or sum(d[k] for k in EV_KEYS)+gain>510:
            return H.halt(f,'Next KO exceeds the EV budget; remove the boosting item or inspect EV totals')
        if (HoothootHP.need_heal(d) or H.AUTO.get('need_heal')) and not (H.AUTO.get('native_input') and H.AUTO['phase']=='starting'):
            if H.AUTO.get('native_input'):
                # Native input checks HP/PP and replays the route itself.
                return native_resume(t,d)
            config=read_config()
            if config.get('tree') and all(k in config['routes'] for k in ('heal','return')):
                validate_tree_config(config)
                H.AUTO.update(phase='field',budget=0,refresh=False)
                H.choose_path(H.position(f),'heal')
                H.log('Healing needed; walking the recorded route to Nurse Joy')
                return False
            return H.halt(f,'Heal Giratina at the Pokemon Center, return facing this tree, then run teach hp tree again')
        # The field script uses any party member knowing Headbutt, without
        # consuming its battle PP. Giratina remains the battle lead.
        if H.AUTO.get('native_input') and H.AUTO['phase']!='starting':
            return native_resume(t,d)
        save=H.T.call(t,'SaveData_Get','void *')
        party=H.T.call(t,'SaveArray_Party_Get','void *','void *',f'(void *){save:#x}')
        count=H.T.call(t,'Party_GetCount','int','void *',f'(void *){party:#x}')
        knows=False
        for i in range(count):
            ptr=H.T.call(t,'Party_GetMonByIndex','void *','void *, int',f'(void *){party:#x}, {i}')
            mon=H.mon_info(t,ptr)
            if any(mon[f'MOVE{slot}']==29 for slot in range(1,5)):knows=True
        if not knows:return H.halt(f,'Keep a Pokemon that knows Headbutt in the party')
        if H.AUTO.get('native_input'):return native_resume(t,d)
        H.AUTO.update(phase='field',budget=0)
        H.S.update(purpose='farm',mask=0)
        return False
    except Exception:return H.halt(f,traceback.format_exc())


def native_resume(t,d):
    if not H.AUTO.get('native_configured'):
        config=read_config()
        if not config.get('tree'):
            config={'tree':{'p':list(H.AUTO['tree_position']),'facing':H.AUTO['tree_facing']},'routes':{}}
        fs=H.T.fields()
        slot=next(i for i in range(1,5) if d[f'MOVE{i}']==225)
        control={'fs':H.S['verified'][1],'mon':d['pointer'],
            'getter':H.T.address(t,'GetMonData'),'task':H.T.address(t,'FieldSystem_TaskIsRunning'),
            'layout':[H.LAYOUT[k] for k in ('location','avatar','map_object','x','z')],
            'fields':[fs[k] for k in ('HP','MAX_HP','STATUS',f'MOVE{slot}_PP')],
            'evs':[fs[k] for k in EV_KEYS],'item':fs['HELD_ITEM'],'pokerus':fs['POKERUS'],
            'personality':fs['PERSONALITY'],'identity':d['PERSONALITY'],'config':config}
        path=H.T.ROOT/'local-runtime/trainer-control.json'
        temporary=path.with_suffix('.tmp');temporary.write_text(json.dumps(control));temporary.replace(path)
        if H.T.call(t,'HG_TrainerConfigure','int','const char *',json.dumps(str(path)))!=0:
            raise RuntimeError('Native trainer rejected the route or current field pointers')
        H.AUTO['native_configured']=True
    elif H.T.call(t,'HG_TrainerSetMode','int','int','1')!=0:
        raise RuntimeError('Could not resume native tree input')
    H.AUTO.update(phase='field',budget=0)
    H.S.update(purpose='farm',mask=0)
    # Only the first field frame after Battle_Exit needs Python diagnostics.
    t.FindBreakpointByID(H.AUTO['field_hook']).SetEnabled(False)
    return False


def start_tree(t,native_input=True):
    frame=H.T.frame(t)
    name=frame.GetFunctionName() or frame.GetSymbol().GetName() or ''
    if name.startswith('Battle'):
        raise RuntimeError('Already in battle. At BattleController_EmitSelectCommand use teach hp tree resume; otherwise finish the battle before starting at the tree.')
    if native_input:
        try:H.T.address(t,'HG_TrainerConfigure')
        except RuntimeError:
            raise RuntimeError('This running game predates native trainer input. Save normally, quit, run ./build.sh, then ./run_cmd --debug and reload teach.')
    else:
        # Immediate fallback for an already-running executable. Leave native
        # replay stopped so ordinary input cannot cancel the Python controller.
        try:H.T.call(t,'HG_TrainerSetMode','int','int','0')
        except RuntimeError:pass
    config=read_config()
    if config.get('tree') and all(k in config['routes'] for k in ('heal','return')):
        validate_tree_config(config)
    H.AUTO.clear()
    H.AUTO.update(running=True,phase='starting',budget=0,returns={},hooks={},need_heal=False,
                  policy=EcruteakHeadbuttHP(),headbutt=True,native_input=native_input)
    H.S.update(mode='auto',mask=0,path=None,purpose='farm')
    H.S.pop('verified',None)
    H.install_auto_hooks(t,tree_field,native_input=native_input)


def resume_tree_battle(t):
    """Adopt a wild battle paused exactly at the command-emission entry."""
    f=H.T.frame(t)
    if f.GetPC()!=H.T.address(t,'BattleController_EmitSelectCommand'):
        raise RuntimeError('Resume requires the BattleController_EmitSelectCommand entry stop')
    if H.reg(f,'x2')!=0 or H.reg(f,'x3')!=0:
        raise RuntimeError('Resume requires the player lead in party slot zero')
    bs=H.reg(f,'x0')
    if H.auto_call(t,'BattleSystem_GetBattleType','unsigned int','void *',f'(void *){bs:#x}')!=0:
        raise RuntimeError('Only single wild battles can be resumed')
    player=H.auto_call(t,'BattleSystem_GetPartyMon','void *','void *, int, int',f'(void *){bs:#x}, 0, 0')
    enemy=H.auto_call(t,'BattleSystem_GetPartyMon','void *','void *, int, int',f'(void *){bs:#x}, 1, 0')
    if H.mon_info(t,player)['SPECIES']!=487:
        raise RuntimeError('Giratina must be the active lead')
    opponent=H.mon_info(t,enemy)
    config=read_config();validate_tree_config(config)
    H.AUTO['policy']=EcruteakHeadbuttHP()
    d=H.auto_snapshot(t);g=HoothootHP.gain(d)
    approved=opponent['SPECIES']==163 and d['HP_EV']+g<=252 and sum(d[k] for k in EV_KEYS)+g<=510
    try:H.T.call(t,'HG_TrainerSetMode','int','int','0')
    except RuntimeError:pass
    H.AUTO.clear()
    H.AUTO.update(running=True,phase='battle',budget=0,returns={},hooks={},need_heal=False,
        policy=EcruteakHeadbuttHP(),headbutt=True,native_input=False,
        tree_position=tuple(config['tree']['p']),tree_facing=config['tree']['facing'],
        heal_facing=config['heal_facing'],approved=approved,lead_level=d['LEVEL'],
        before=d['HP_EV'],before_evs=tuple(d[k] for k in EV_KEYS),expected=g if approved else 0,
        turns=0,menu_ready=False,action=None,switch_pending=False,party_picked=False)
    H.S.update(mode='auto',mask=0,path=None,purpose='farm');H.S.pop('verified',None)
    H.install_auto_hooks(t,tree_field,native_input=False)
    if H.auto_command_menu(f,None,None):
        raise RuntimeError('Could not adopt the current battle; automation remains paused')
    H.T.report(f"Resuming wild battle against species {opponent['SPECIES']}: {'DragonBreath' if approved else 'flee'}. Tree farming and healing follow after battle.")


class HoothootHP:
    ev_key = 'HP_EV'
    label = 'HP'
    goal = 252
    species = frozenset({163})
    wait_out_sleep = True

    @staticmethod
    def gain(d):
        item=d['HELD_ITEM']
        if item in range(289,294):
            raise RuntimeError('Remove the non-HP Power item before HP training')
        base=5 if item==294 else 1  # Hoothoot 1 HP + Power Weight 4
        return base*(2 if item==215 else 1)*(2 if d['POKERUS'] else 1)

    @staticmethod
    def attack_slot(d):
        return next((i-1 for i in range(1,5)
            if d.get(f'MOVE{i}')==225 and d.get(f'MOVE{i}_PP',0)>0),None)

    @staticmethod
    def validate_mon(d):
        if d['SPECIES']!=487:
            raise RuntimeError('Giratina must lead the party')
        if not any(d.get(f'MOVE{i}')==225 for i in range(1,5)):
            raise RuntimeError('Giratina needs DragonBreath in one of its move slots')
        HoothootHP.gain(d)

    @staticmethod
    def need_heal(d):
        pp=max((d.get(f'MOVE{i}_PP',0) for i in range(1,5)
            if d.get(f'MOVE{i}')==225),default=0)
        return not d['MAX_HP'] or d['HP']*4<d['MAX_HP']*3 or bool(d['STATUS']) or pp<3

    @staticmethod
    def verify_evs(before,after,expected):
        delta=tuple(b-a for a,b in zip(before,after))
        if len(before)!=6 or len(after)!=6 or delta[0] not in (0,expected) or any(delta[1:]):
            raise RuntimeError('Unexpected EV change after battle: '+str(delta))

    @staticmethod
    def validate_routes(routes):
        validate_bundle(routes)
        if any(r['p'][0]!=96 for r in routes['farm']):
            raise RuntimeError('Record the farming strip in National Park (map 96), outside the Bug-Catching Contest')


def validate_path(rows,name):
    if not isinstance(rows,list) or len(rows)<2:
        raise RuntimeError(f'{name}: record at least two different tiles')
    seen=set()
    for i,row in enumerate(rows):
        p=row.get('p') if isinstance(row,dict) else None
        if not isinstance(p,(tuple,list)) or len(p)!=3 or any(type(x) is not int or x<0 for x in p):
            raise RuntimeError(f'{name}: invalid map/X/Z coordinate at row {i}')
        if tuple(p) in seen:
            raise RuntimeError(f'{name}: walk a simple path; do not double back within one leg')
        seen.add(tuple(p))
        if i==len(rows)-1:
            if row.get('key')!=0:raise RuntimeError(f'{name}: final tile must release movement')
            continue
        q=rows[i+1].get('p')
        if not isinstance(q,(tuple,list)) or len(q)!=3 or any(type(x) is not int for x in q):
            raise RuntimeError(f'{name}: invalid next coordinate at row {i}')
        if row.get('key') not in DIRECTIONS.values():
            raise RuntimeError(f'{name}: missing departure direction at row {i}')
        if p[0]==q[0] and DIRECTIONS.get((q[1]-p[1],q[2]-p[2]))!=row['key']:
            raise RuntimeError(f'{name}: nonadjacent tiles or wrong direction at row {i}')


def validate_bundle(routes,tree=False):
    for name in ('farm','heal','return'):
        if name not in routes:raise RuntimeError('Record the farming strip and healing round trip first')
        if tree and name=='farm':
            if len(routes[name])!=1 or routes[name][0].get('key')!=0:
                raise RuntimeError('Tree farming must have one stationary anchor')
            continue
        validate_path(routes[name],name)
    if routes['farm'][-1]['p']!=routes['heal'][0]['p'] or routes['farm'][-1]['p']!=routes['return'][-1]['p']:
        raise RuntimeError('The healing trip must start and end at the farming strip endpoint')
    if routes['heal'][-1]['p']!=routes['return'][0]['p']:
        raise RuntimeError('Healing and return legs do not meet at Nurse Joy')


def split_healing_trip(rows,nurse):
    if type(nurse) is not int or not 0<nurse<len(rows)-1:
        raise RuntimeError('Use Nurse Joy once, then return to the farming endpoint before saving')
    outward=[dict(r,p=list(r['p'])) for r in rows[:nurse+1]]
    inward=[dict(r,p=list(r['p'])) for r in rows[nurse:]]
    outward[-1]['key']=inward[-1]['key']=0
    validate_path(outward,'heal');validate_path(inward,'return')
    if outward[0]['p']!=inward[-1]['p']:
        raise RuntimeError('Return to the same farming tile where the healing recording began')
    return outward,inward


def config_path():
    if H.S.get('route_owner')=='staryu':return H.S['route_path']
    return H.T.ROOT/'local-runtime'/(TREE_ROUTE_NAME if H.S.get('hp_tree_mode') else HP_ROUTE_NAME)


def validate_tree_config(config):
    tree=config.get('tree',{})
    p=tree.get('p')
    if not isinstance(p,list) or len(p)!=3 or any(type(v) is not int or v<0 for v in p) or p[0]!=78 or tree.get('facing') not in FACING.values():
        raise RuntimeError('Invalid Ecruteak tree anchor/facing')
    validate_bundle(config['routes'],tree=True)
    if config['routes']['farm'][0]['p']!=p or config.get('heal_facing') not in FACING.values():
        raise RuntimeError('Tree anchor or nurse facing does not match the recorded trip')


def tree_record_start(f,bp,internal):
    try:
        t=H.cb_target(f);H.probe(t);p=list(H.position(f))
        fs=H.S['verified'][1]
        avatar=H.getter(t,'FieldSystem_GetPlayerAvatar',fs)
        facing=H.getter(t,'PlayerAvatar_GetFacingDirection',avatar,'unsigned int')
        offsets={0:(0,-1),1:(0,1),2:(-1,0),3:(1,0)}
        table=next(row for row in json.loads((H.T.ROOT/'upstream/pokeheartgold/files/arc/headbutt.json').read_text())['tables'] if row['Map']=='T27')
        trees={(v['x'],v['y']) for group in table['Trees'] for v in group}
        dx,dz=offsets[facing]
        if p[0]!=78 or (p[1]+dx,p[2]+dz) not in trees:
            raise RuntimeError('Start facing a Headbutt tree in Ecruteak')
        write_config({'version':1,'tree':{'p':p,'facing':FACING[facing]},
                      'routes':{'farm':[{'p':p,'key':0}]}})
        record(t,'heal',from_callback=True)
        H.log('Recording tree → Nurse Joy (heal once) → same tree tile. Face the tree again, pause, then teach hp save.')
        return False
    except Exception:
        H.T.clear(H.cb_target(f),True);H.S.update(mode=None,mask=0)
        H.T.report(traceback.format_exc());return True


def read_config():
    path=config_path()
    if not path.exists():return {'version':1,'routes':{}}
    data=json.loads(path.read_text())
    if data.get('version')!=1 or not isinstance(data.get('routes'),dict):
        raise RuntimeError('Unknown HP route format')
    return data


def write_config(data):
    path=config_path();path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data,indent=2)+'\n');temporary.replace(path)


def hp_record_field(f,bp,internal):
    # Reuse the verified native coordinate reader and actual departure keys.
    return H.record_field(f,bp,internal)


def hp_probe_field(f,bp,internal):
    try:
        H.probe(H.cb_target(f))
        H.T.report('HP coordinate reader verified. Use teach hp record farm.')
    except Exception:
        H.T.report(traceback.format_exc())
    finally:
        H.T.clear(H.cb_target(f),True);H.S.update(mode=None,mask=0)
    return True


def hp_record_nurse(f,bp,internal):
    try:
        if H.S.get('mode')!='record' or H.S.get('name')!='hp_heal':return False
        if 'hp_nurse' in H.S:raise RuntimeError('Heal only once during the recorded round trip')
        rows=H.S['rows']
        if not rows:raise RuntimeError('No path recorded before healing')
        t=H.cb_target(f);fs=H.S['verified'][1]
        if list(H.raw_position(t,fs)[3])!=rows[-1]['p']:
            raise RuntimeError('Healing tile does not match the last recorded field position')
        avatar=H.getter(t,'FieldSystem_GetPlayerAvatar',fs)
        facing=H.getter(t,'PlayerAvatar_GetFacingDirection',avatar,'unsigned int')
        if facing not in FACING:raise RuntimeError('Unknown player facing at Nurse Joy')
        H.S.update(hp_nurse=len(rows)-1,hp_nurse_facing=FACING[facing])
        H.log('Healing recorded. Walk back to the farming endpoint, pause, then teach hp save.')
        return False
    except Exception:
        H.S['bad']=True
        return H.stop(f,traceback.format_exc())


def record(t,kind,from_callback=False):
    if not H.S.get('verified') or H.S['verified'][0]!=t.GetProcess().GetProcessID():
        raise RuntimeError('Stop at FieldInput_Update and run teach hp probe first')
    config=read_config()
    if kind=='heal' and 'farm' not in config['routes']:
        raise RuntimeError('Record and save the farming strip first')
    fs=H.S['verified'][1];p=list(H.raw_position(t,fs)[3])
    if kind=='farm' and p[0]!=96:raise RuntimeError('Start farming recording inside National Park (map 96)')
    if kind=='heal' and p!=config['routes']['farm'][-1]['p']:
        raise RuntimeError('Start the healing trip at the endpoint where you saved the farming strip')
    # Deleting the breakpoint currently executing a Python callback can leave
    # LLDB stopped even when that callback returns False. Disable it instead;
    # save/stop will delete it together with the recording hooks later.
    H.T.clear(t,not from_callback);H.AUTO['running']=False
    H.S.update(mode='record',name='hp_'+kind,rows=[{'p':p,'key':0}],last_key=0,bad=False,mask=0)
    H.S.pop('hp_nurse',None);H.S.pop('hp_nurse_facing',None)
    try:
        H.add(t,'FieldInput_Update',hp_record_field)
        if kind=='heal':H.add(t,'ScrCmd_HealParty',hp_record_nurse)
    except Exception:
        H.T.clear(t,True);H.S['mode']=None;raise


def save(t):
    if H.S.get('mode')!='record' or H.S.get('name') not in ('hp_farm','hp_heal') or H.S.get('bad'):
        raise RuntimeError('No valid HP route recording to save')
    config=read_config();routes=config['routes'];rows=H.S['rows'];kind=H.S['name']
    if kind=='hp_farm':
        validate_path(rows,'farm')
        if any(r['p'][0]!=96 for r in rows):raise RuntimeError('Farm path must stay in National Park')
        routes['farm']=[dict(p=list(r['p']),key=r['key']) for r in rows]
        # Re-recording farm invalidates a healing trip with a different anchor.
        if routes.get('heal') and routes['heal'][0]['p']!=rows[-1]['p']:
            routes.pop('heal',None);routes.pop('return',None);config.pop('heal_facing',None)
    else:
        heal,back=split_healing_trip(rows,H.S.get('hp_nurse'))
        routes.update(heal=heal,**{'return':back});validate_bundle(routes,tree=bool(config.get('tree')))
        config['heal_facing']=H.S['hp_nurse_facing']
        if config.get('tree'):validate_tree_config(config)
    write_config(config);H.T.clear(t,True);H.S.update(mode=None,mask=0)
    H.T.report(f'Saved {"farming strip" if kind=="hp_farm" else "healing round trip"}: {len(rows)} tiles\n{config_path()}')


def command_hp(controller,debugger,command,result,internal):
    global H
    H=controller
    for callback in (hp_record_field,hp_record_nurse,hp_probe_field,tree_field,tree_record_start):setattr(H,callback.__name__,callback)
    H.T.NAMES[163]='Hoothoot'
    H.T.NAMES[102]='Exeggcute'
    try:
        t=H.T.target(debugger);args=command.split();cmd=args[0] if args else 'run'
        if cmd=='stop':
            if H.AUTO.get('native_input'):H.T.call(t,'HG_TrainerSetMode','int','int','0')
            H.AUTO['running']=False;H.T.clear(t,True);H.S.update(mode=None,mask=0)
            H.T.report('HP recording/training stopped.');return
        if cmd=='tree':
            if H.AUTO.get('running') or H.S.get('mode') in ('record','hp_probe'):
                raise RuntimeError('Use teach hp stop before switching or restarting tree mode')
            H.S['hp_tree_mode']=True
            args=args[1:];cmd=args[0] if args else 'tree_run'
        elif args==['record','farm']:
            if H.AUTO.get('running') or H.S.get('mode') in ('record','hp_probe'):
                raise RuntimeError('Stop the current session before switching to grass farming')
            H.S.pop('hp_tree_mode',None)
        if (H.AUTO.get('running') or H.S.get('mode') in ('record','hp_probe')) and H.S.get('route_path',H.PATH)!=config_path():
            raise RuntimeError('Stop the current teach session before switching to HP training')
        H.S['route_path']=config_path()
        if cmd=='probe':
            if H.AUTO.get('running') or H.S.get('mode') in ('record','hp_probe'):raise RuntimeError('Stop recording/training before probing')
            H.T.clear(t,True);H.S.update(mode='hp_probe',mask=0)
            try:H.add(t,'FieldInput_Update',hp_probe_field)
            except Exception:H.S['mode']=None;H.T.clear(t,True);raise
            H.T.report('Continuing to the next field-input entry to verify native coordinates.')
            debugger.HandleCommand('continue');return
        if cmd=='save':save(t);return
        if cmd=='routes':H.T.report(json.dumps(read_config(),indent=2));return
        if cmd=='status':
            d=H.auto_snapshot(t) if H.AUTO.get('policy') else H.T.snapshot(t)
            H.T.report(H.desc(d)+f'\nHP target: 252; Hoothoot only; routes: {config_path()}');return
        if H.AUTO.get('running') or H.S.get('mode') in ('record','hp_probe'):
            raise RuntimeError('Use teach hp stop or teach hp save before starting another session')
        if H.S.get('hp_tree_mode') and args==['record','heal']:
            H.T.clear(t,True);H.S.update(mode='hp_probe',mask=0)
            try:H.add(t,'FieldInput_Update',tree_record_start)
            except Exception:H.S['mode']=None;raise
            H.T.report('Continuing to capture this tree and start recording the healing round trip.')
            debugger.HandleCommand('continue');return
        if H.S.get('hp_tree_mode') and cmd=='resume':
            resume_tree_battle(t)
            debugger.HandleCommand('continue');return
        if H.S.get('hp_tree_mode') and cmd in ('tree_run','run','auto','legacy'):
            start_tree(t,native_input=cmd!='legacy')
            H.T.report('Ecruteak Headbutt HP farming armed: DragonBreath on Hoothoot; flee others; recorded healing trips replay automatically. Stops at 252 HP EVs.')
            debugger.HandleCommand('continue');return
        if cmd=='record' and len(args)==2 and args[1] in ('farm','heal'):
            record(t,args[1])
            H.T.report('Recording '+('one pass along the farming strip' if args[1]=='farm' else 'farm → Nurse Joy (heal once) → farm')+'. Pause at the endpoint, then teach hp save.')
            debugger.HandleCommand('continue');return
        if cmd not in ('run','auto') or len(args)>1:
            raise RuntimeError('teach hp [probe|record farm|record heal|save|routes|status|stop]')
        if H.T.frame(t).GetPC() in (H.T.address(t,'Battle_LaunchApp'),H.T.address(t,'Battle_Exit')):
            raise RuntimeError('Start HP training on the field, outside battle')
        config=read_config();HoothootHP.validate_routes(config['routes'])
        if config.get('heal_facing') not in FACING.values():raise RuntimeError('Record a healing round trip to capture Nurse Joy facing')
        H.auto_start(t,policy=HoothootHP(),route_path=config_path(),heal_facing=config['heal_facing'])
        H.T.report('HP farming armed: Giratina uses DragonBreath on Hoothoot, heals and returns automatically, stops at 252 HP EVs. teach hp stop pauses it.')
        debugger.HandleCommand('continue')
    except Exception:
        H.T.report(traceback.format_exc())
