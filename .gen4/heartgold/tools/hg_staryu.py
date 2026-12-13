"""Staryu/Starmie profiles for hg_teach; original engine getters and controller input only."""
import argparse
import hashlib
import json
from pathlib import Path
import shlex
import traceback

from hg_training_profiles import GameData,StaryuRules,STAGES,EV_KEYS,TARGET,identity,evs,check_target,verify_battle

H=None
DATA=GameData()
HELP='''teach staryu commands (run in a paused LLDB session):
  inspect [SLOT]                 read Pokemon details; default selected slot, or 1
  inventory                      read HM03, Good Rod, Water Stone, balls and braces
  select SLOT                    choose Staryu/Starmie by party slot (1..6); no training
  route STAGE record farm|heal    record farm strip or nurse round trip; auto-probes
  route STAGE save|show           save the recording or display its coordinates
  train STAGE [--switch-slot N] [--limit N]
  progress                       read current EVs and journal; no training
  stop                           clear automation hooks, retaining pending evidence
  resume                         reconcile pending evidence on the field, reuse last options
STAGE: speed, spatk, spatk-night, hp. Training requires selected Pokemon first.
--switch-slot: Giratina's party slot (2..6); switch to it after Staryu participates.
--limit: maximum verified KOs per invocation (1..10000; default 200).
Close menus before train/resume. Route record commands continue the game.
Interrupt externally with pkill -INT -x heartgold. No command edits Pokemon or saves.
'''


def journal_path():return H.T.ROOT/'local-runtime/staryu-training-profile.json'
def route_path(stage):return H.T.ROOT/f'local-runtime/teach_staryu_{stage}_routes.json'
def read_json(path,default):return json.loads(path.read_text()) if path.exists() else default
def write_json(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix('.tmp');temporary.write_text(json.dumps(data,indent=2)+'\n');temporary.replace(path)
def journal():
    data=read_json(journal_path(),{'version':1})
    if data.get('version')!=1:raise ValueError('Unknown Staryu profile journal version')
    return data


def party(t):
    save=H.T.call(t,'SaveData_Get','void *')
    ptr=H.T.call(t,'SaveArray_Party_Get','void *','void *',f'(void *){save:#x}')
    count=H.T.call(t,'Party_GetCount','int','void *',f'(void *){ptr:#x}')
    if not 1<=count<=6:raise ValueError('Invalid party count')
    return ptr,count


def slot_pointer(t,slot):
    ptr,count=party(t)
    if not 1<=slot<=count:raise ValueError(f'Party slot must be 1..{count}')
    return H.T.call(t,'Party_GetMonByIndex','void *','void *, int',f'(void *){ptr:#x}, {slot-1}')


def pokemon(t,slot=1,pointer=None):
    ptr=slot_pointer(t,slot) if pointer is None else pointer
    fs=H.T.fields()
    keys=['SPECIES','PERSONALITY','OT_ID','ABILITY','IS_EGG','EXPERIENCE','LEVEL',
          'HP','MAX_HP','STATUS','HELD_ITEM','POKERUS',*EV_KEYS,
          'HP_IV','ATK_IV','DEF_IV','SPEED_IV','SPATK_IV','SPDEF_IV']
    for i in range(1,5):keys.extend((f'MOVE{i}',f'MOVE{i}_PP',f'MOVE{i}_MAX_PP'))
    d={k:H.T.mondata(t,ptr,k,fs) for k in keys}
    d['pointer']=ptr;d['slot']=slot;d['NATURE']=d['PERSONALITY']%25
    return d


def describe(d):
    return {
        'party_slot':d['slot'],'species':{'id':d['SPECIES'],'name':DATA.stats[d['SPECIES']]['species']},
        'level':d['LEVEL'],'nature':DATA.natures.get(d['NATURE'],d['NATURE']),
        'ability':{'id':d['ABILITY'],'name':DATA.abilities.get(d['ABILITY'],'UNKNOWN')},
        'preferred_Timid':d['NATURE']==10,'preferred_Natural_Cure':d['ABILITY']==30,
        'identity':{'personality':d['PERSONALITY'],'original_trainer':d['OT_ID']},
        'IVs':{k:d[k+'_IV'] for k in ('HP','ATK','DEF','SPEED','SPATK','SPDEF')},
        'EVs':dict(zip(EV_KEYS,evs(d))),'EV_total':sum(evs(d)),'remaining_to_510':510-sum(evs(d)),
        'target':dict(zip(EV_KEYS,TARGET)),
        'HP':d['HP'],'max_HP':d['MAX_HP'],'status_bits':d['STATUS'],
        'held_item':{'id':d['HELD_ITEM'],'name':next((k for k,v in DATA.items.items() if v==d['HELD_ITEM']),'NONE')},
        'Pokerus':{'raw':d['POKERUS'],'infectious':bool(d['POKERUS']&15),
                   'EV_multiplier':2 if d['POKERUS'] else 1},
        'moves':[{'id':d[f'MOVE{i}'],'name':DATA.moves.get(d[f'MOVE{i}'],'NONE'),
                  'PP':d[f'MOVE{i}_PP'],'max_PP':d[f'MOVE{i}_MAX_PP']} for i in range(1,5)]}


def inventory(t):
    save=H.T.call(t,'SaveData_Get','void *')
    bag=H.T.call(t,'Save_Bag_Get','void *','void *',f'(void *){save:#x}')
    # HEAP_ID_FIELD2 == 11 in the pinned heap enum; quantity is a getter.
    names=['HM03','GOOD_ROD','WATER_STONE','MACHO_BRACE']
    names+=sorted({name for name,item in DATA.items.items() if DATA.item_data.get(item,{}).get('fieldPocket')=='POCKET_BALLS'})
    quantities={name:H.T.call(t,'Bag_GetQuantity','unsigned short','void *, unsigned short, int',
                    f'(void *){bag:#x}, {DATA.items[name]}, 11') for name in names}
    equipped=[];fs=H.T.fields();_,count=party(t)
    for slot in range(1,count+1):
        if H.T.mondata(t,slot_pointer(t,slot),'HELD_ITEM',fs)==215:equipped.append(slot)
    return {'bag_quantities':quantities,'Macho_Brace_equipped_slots':equipped,
            'note':'HM ownership does not teach Surf; use HM03 and evolve/catch through normal gameplay.'}


class Profile:
    generalized=True
    wait_out_sleep=True
    def __init__(self,stage,selection,helper_slot=None,limit=200):
        self.rules=StaryuRules(stage,DATA);self.stage=stage
        self.ev_key=self.rules.key;self.goal=self.rules.goal;self.label=self.ev_key.removesuffix('_EV')
        self.selection=selection;self.switch_training=helper_slot is not None
        self.helper_slot=helper_slot-1 if helper_slot else 1
        self.limit=limit;self.verified_kos=0;self.cancelled=0;self.pending=journal().get('pending')
        self.helper_identity=None

    def save(self,message=None):
        data=journal();data.update(stage=self.stage,helper_slot=self.helper_slot+1 if self.switch_training else None,
            limit=self.limit,pending=self.pending,verified_kos=self.verified_kos,cancelled=self.cancelled)
        if message:data['last_message']=message
        write_json(journal_path(),data)

    def paused(self,message):self.save(message)

    def snapshot(self,t):
        d=pokemon(t,1)
        if tuple(self.selection['identity'])!=identity(d):raise ValueError('Selected Pokemon is not leading; move it to slot 1 through the normal party menu')
        self.validate_mon(d)
        return d

    def validate_mon(self,d):
        if d['SPECIES'] not in (120,121) or d.get('IS_EGG'):raise ValueError('Expected a non-egg Staryu or Starmie')
        if identity(d)!=tuple(self.selection['identity']):raise ValueError('Selected Pokemon identity changed')
        check_target(evs(d))
        if not any(d[f'MOVE{i}']==57 for i in range(1,5)):raise ValueError('Teach Surf through HM03 before training')
        if d['HELD_ITEM'] not in (0,215):raise ValueError('Equip Macho Brace (215), or remove it for a smaller exact remainder')
        if d['HP']==0:raise ValueError('Selected Pokemon fainted; heal through normal gameplay before resuming')

    def gain(self,d):
        return min(DATA.gains(s,d['HELD_ITEM'],d['POKERUS'])[self.rules.index] for s in self.rules.spec['species'])

    @staticmethod
    def attack_slot(d):
        return next((i-1 for i in range(1,5) if d[f'MOVE{i}']==57 and d[f'MOVE{i}_PP']>0),None)

    @staticmethod
    def helper_attack_slot(d):
        # All these attacks can hit every supported target; no Ghost-immune
        # Normal/Fighting move or Levitate-blocked Ground move is guessed.
        return next((i-1 for move in (337,225,57) for i in range(1,5)
                     if d[f'MOVE{i}']==move and d[f'MOVE{i}_PP']>0),None)

    def need_heal(self,d):
        slot=self.attack_slot(d)
        return d['HP']*4<d['MAX_HP']*3 or bool(d['STATUS']) or slot is None or d[f'MOVE{slot+1}_PP']<3

    def helper_need_heal(self,d):
        slot=self.helper_attack_slot(d)
        return not d['HP'] or d['HP']*4<d['MAX_HP']*3 or bool(d['STATUS']) or slot is None or d[f'MOVE{slot+1}_PP']<3

    def helper(self,t):
        if not self.switch_training:return None
        d=pokemon(t,self.helper_slot+1)
        if d['SPECIES']!=487:raise ValueError('The switch-training helper must be Giratina')
        if self.helper_identity is None:self.helper_identity=identity(d)
        if identity(d)!=self.helper_identity:raise ValueError('Switch-training helper changed')
        if self.helper_attack_slot(d) is None:raise ValueError('Giratina needs Dragon Claw, DragonBreath or Surf with PP')
        return d

    def validate_active(self,t,ptr,d,slot):
        fs=H.T.fields()
        actual=(H.T.mondata(t,ptr,'PERSONALITY',fs),H.T.mondata(t,ptr,'OT_ID',fs))
        expected=tuple(self.selection['identity']) if slot==0 else self.helper_identity
        species=(120,121) if slot==0 else (487,)
        if d['SPECIES'] not in species or actual!=expected:raise ValueError('Unexpected active Pokemon or party slot')
        if slot==0 and self.pending:
            self.pending['participated']=True;self.save()
        if slot!=0 and not self.switch_training:raise ValueError('Unexpected switch during direct training')

    def environment(self,t):
        fs=H.S['verified'][1];p=H.raw_position(t,fs)[3]
        avatar=H.getter(t,'FieldSystem_GetPlayerAvatar',fs)
        surfing=H.getter(t,'PlayerAvatar_GetState',avatar,'int')==2
        time=H.T.call(t,'GF_RTC_GetTimeOfDayWildParam','int')
        return self.rules.environment(p[0],surfing,time)

    def field_ready(self,t,purpose):
        if purpose=='farm' and not self.environment(t):
            raise ValueError('Wrong map, Surf state or time of day for '+self.stage)

    def script_busy(self,t):
        return bool(H.T.call(t,'FieldSystem_TaskIsRunning','int','void *',f"(void *){H.S['verified'][1]:#x}"))

    def movement(self,t,row):
        if row.get('action')=='surf':
            avatar=H.getter(t,'FieldSystem_GetPlayerAvatar',H.S['verified'][1])
            if H.getter(t,'PlayerAvatar_GetState',avatar,'int')!=2:
                if not H.S.get('surf_action'):H.AUTO['budget']=0
                H.S.update(surf_action=True,surf_facing=row['key']);return
        H.S.pop('surf_action',None)

    def validate_routes(self,routes):
        import hg_hoothoot as HP
        HP.validate_bundle(routes)
        if any(row['p'][0] not in self.rules.spec['maps'] for row in routes['farm']):
            raise ValueError('Farm recording is not in the selected stage area')
        if any(row.get('action') for row in routes['farm']):
            raise ValueError('Keep the farm strip entirely in its initial walking/Surf state; record shore actions only on the healing trip')
        for rows in routes.values():
            for row in rows:
                if row.get('action') not in (None,'surf'):raise ValueError('Unknown recorded field action')

    def install(self,t):
        H.staryu_award=award
        bp=H.named(t,'BattleScript_CalcEffortValues',award)
        if bp.GetNumLocations()!=1:raise ValueError('Native EV-award hook is not uniquely resolved; training refused')

    def field_started(self,t):
        d=self.snapshot(t)
        self.helper(t)
        if self.pending:
            message=self.after_battle(t,d)
            if message:raise ValueError(message)

    def encounter(self,f):
        try:
            if H.AUTO['phase']!='field':raise ValueError('Unexpected encounter outside the field phase')
            t=H.cb_target(f);d=self.snapshot(t);setup=H.reg(f,'x1')
            if not setup or H.T.read(t,setup,4)!=0:raise ValueError('Only single wild encounters are supported')
            player_party=H.T.read(t,setup+8,8);enemy_party=H.T.read(t,setup+16,8)
            lead=pokemon(t,pointer=H.T.first_mon(t,player_party))
            if identity(lead)!=tuple(self.selection['identity']) or lead['SPECIES'] not in (120,121):
                raise ValueError('Selected Staryu/Starmie did not lead this encounter')
            foe_ptr=H.T.first_mon(t,enemy_party);fs=H.T.fields()
            enemy=H.T.mondata(t,foe_ptr,'SPECIES',fs)
            expected=self.rules.expected(lead,enemy)
            approved=any(expected) and H.S.get('purpose')=='farm' and self.environment(t)
            if not approved:expected=(0,)*6
            self.pending={'before':list(evs(d)),'expected':list(expected),'enemy':enemy,
                'approved':approved,'participated':False,'award_seen':False,'outcome':None,
                'item':lead['HELD_ITEM'],'pokerus':lead['POKERUS']}
            H.AUTO.update(phase='battle',approved=approved,lead_level=d['LEVEL'],turns=0,menu_ready=False,
                action=None,switch_pending=False,party_picked=False,budget=0,
                player_party=player_party,setup=setup)
            H.S['mask']=0;self.save()
            H.T.report(f"{DATA.stats[enemy]['species']}: {'train' if approved else 'flee (unwanted yield, environment, or overshoot)'}; expected EV delta {expected}")
            return False
        except Exception:return H.halt(f,traceback.format_exc())

    def exit_battle(self,f):
        t=H.cb_target(f)
        setup=H.T.call(t,'OverlayManager_GetArgs','void *','void *',f"(void *){H.reg(f,'x0'):#x}")
        if setup!=H.AUTO['setup']:raise ValueError('Battle setup identity changed')
        # Native prefix: u32 battleType, alignment, Party *party[4], int winFlag.
        outcome=H.T.read(t,setup+40,4)
        if outcome not in range(7):raise ValueError('Unsupported BattleSetup result/layout')
        self.pending['outcome']=outcome;self.save()

    def after_battle(self,t,d):
        if not self.pending:return None
        won=verify_battle(self.pending,evs(d))
        if won:self.verified_kos+=1
        else:self.cancelled+=1
        H.T.report(f"Verified {'KO/EV award' if won else 'no EV gain; no KO counted'}: {dict(zip(EV_KEYS,evs(d)))}")
        self.pending=None;self.save()
        if self.verified_kos>=self.limit:return 'Verified knockout limit reached; use teach staryu resume for another bounded session'
        return None


def award(f,bp,internal):
    """Observe the engine's EV award; do not change its arguments or result."""
    try:
        policy=H.AUTO.get('policy')
        if not isinstance(policy,Profile) or H.AUTO.get('phase')!='battle':raise ValueError('EV award outside tracked battle')
        if H.reg(f,'x0')!=H.AUTO['player_party'] or H.reg(f,'x1')!=0:return False
        pending=policy.pending
        if not pending or not pending['approved'] or not pending['participated']:
            raise ValueError('Unapproved EV award or Staryu participation was not observed')
        if pending['award_seen']:raise ValueError('More than one EV award for the selected Pokemon in one single wild battle')
        if H.reg(f,'x2')!=pending['enemy'] or H.reg(f,'x3')!=0:raise ValueError('Defeated species/form differs from approved encounter')
        t=H.cb_target(f)
        live=pokemon(t,pointer=H.T.first_mon(t,H.AUTO['player_party']))
        if identity(live)!=tuple(policy.selection['identity']) or evs(live)!=tuple(pending['before']):
            raise ValueError('Pokemon identity or EVs changed before award')
        if live['HELD_ITEM']!=pending['item'] or live['POKERUS']!=pending['pokerus']:
            raise ValueError('Held item/Pokerus changed before award; inspect the new EV gain')
        if policy.rules.expected(live,pending['enemy'])!=tuple(pending['expected']):raise ValueError('EV expectation changed')
        if not live['HP']:raise ValueError('Fainted Staryu cannot receive the intended participant EVs')
        pending['award_seen']=True;policy.save()
        return False
    except Exception:return H.halt(f,traceback.format_exc())


def record_surf(f,bp,internal):
    try:
        if H.S.get('mode')!='record':return False
        rows=H.S['rows']
        if not rows:raise ValueError('Surf started before a field coordinate was recorded')
        rows[-1]['action']='surf'
        return False
    except Exception:
        H.S['bad']=True;return H.stop(f,traceback.format_exc())


def record_start(f,bp,internal):
    try:
        import hg_hoothoot as HP
        t=H.cb_target(f);H.probe(t);kind=H.S['staryu_record_kind']
        if kind=='heal':HP.record(t,'heal',from_callback=True)
        else:
            p=list(H.position(f));profile=current_profile(H.S['staryu_record_stage'])
            profile.field_ready(t,'farm')
            H.T.clear(t,False)
            H.S.update(mode='record',name='staryu_farm',rows=[{'p':p,'key':0}],last_key=0,bad=False,mask=0)
            H.add(t,'FieldInput_Update',H.record_field)
        H.add(t,'ScrCmd_Surf',record_surf)
        H.T.report('Recording. Walk normally; for heal, use Nurse Joy once and return to the exact farm endpoint. Pause externally, then route STAGE save.')
        return False
    except Exception:
        H.T.clear(H.cb_target(f),True);H.S.update(mode=None,mask=0)
        H.T.report(traceback.format_exc());return True


def current_profile(stage,helper_slot=None,limit=200):
    selection=journal().get('selected')
    if not selection:raise ValueError('Select a legitimately obtained Staryu/Starmie first: teach staryu select SLOT')
    return Profile(stage,selection,helper_slot,limit)


class Parser(argparse.ArgumentParser):
    def error(self,message):raise ValueError(message+'; use teach staryu help')


def command_staryu(controller,debugger,command,result,internal):
    global H
    H=controller
    import hg_hoothoot as HP
    HP.H=H
    for callback in (record_start,record_surf,HP.hp_record_field,HP.hp_record_nurse):setattr(H,callback.__name__,callback)
    try:
        args=shlex.split(command);cmd=args.pop(0) if args else 'help'
        if cmd=='help':H.T.report(HELP);return
        t=H.T.target(debugger)
        if cmd=='inventory':
            if args:raise ValueError('inventory has no arguments')
            H.T.report(json.dumps(inventory(t),indent=2));return
        if cmd in ('inspect','select'):
            if len(args)>1:raise ValueError(cmd+' accepts one party slot')
            selected=journal().get('selected',{})
            slot=int(args[0]) if args else selected.get('slot',1)
            d=pokemon(t,slot)
            if cmd=='select':
                if H.AUTO.get('running') or H.S.get('mode') in ('record','hp_probe'):raise ValueError('Stop the active session before selecting another Pokemon')
                if d['SPECIES'] not in (120,121) or d['IS_EGG']:raise ValueError('Select a non-egg Staryu/Starmie')
                data=journal()
                if data.get('pending'):raise ValueError('Reconcile the previous pending battle through resume before changing selection')
                data['selected']={'slot':slot,'identity':list(identity(d))};write_json(journal_path(),data)
            H.T.report(json.dumps(describe(d),indent=2));return
        if cmd=='progress':
            if args:raise ValueError('progress has no arguments')
            data=journal();selection=data.get('selected')
            if not selection:raise ValueError('No selected Staryu/Starmie')
            d=pokemon(t,selection['slot'])
            if identity(d)!=tuple(selection['identity']):raise ValueError('Selected Pokemon moved; inspect the new slot, then select it explicitly')
            H.T.report(json.dumps({'Pokemon':describe(d),'journal':data,'controller_phase':H.AUTO.get('phase'),'running':H.AUTO.get('running',False)},indent=2));return
        if cmd=='stop':
            if args:raise ValueError('stop has no arguments')
            if H.AUTO.get('running') and not isinstance(H.AUTO.get('policy'),Profile):raise ValueError('Another trainer is active; use its stop command')
            policy=H.AUTO.get('policy')
            if isinstance(policy,Profile):policy.save('explicit stop; pending battle evidence retained')
            H.T.clear(t,True);H.AUTO['running']=False;H.S.update(mode=None,mask=0)
            H.S.pop('surf_action',None)
            H.T.report('Staryu training stopped. No battle or EV gain was assumed; pending evidence retained. Continue manually if needed, then resume on the field.');return
        if H.AUTO.get('running') or H.S.get('mode') in ('record','hp_probe'):
            if not (cmd=='route' and args and args[-1]=='save'):
                raise ValueError('Stop/save the active session before starting another')
        if cmd=='route':
            if len(args) not in (2,3) or args[0] not in STAGES:raise ValueError('route STAGE record farm|heal, or route STAGE save|show')
            stage,action=args[:2]
            if H.S.get('mode') in ('record','hp_probe') and H.S.get('staryu_record_stage')!=stage:
                raise ValueError('Save or stop the stage currently being recorded first')
            H.S.update(route_owner='staryu',route_path=route_path(stage))
            if action=='show' and len(args)==2:H.T.report(json.dumps(HP.read_config(),indent=2));return
            if action=='save' and len(args)==2:
                if H.S.get('staryu_record_stage')!=stage:raise ValueError('Save the stage currently being recorded')
                if H.S.get('name')=='staryu_farm':
                    if H.S.get('bad'):raise ValueError('Recording contains invalid movement')
                    rows=H.S['rows'];HP.validate_path(rows,'farm')
                    if any(r['p'][0] not in STAGES[stage]['maps'] for r in rows):raise ValueError('Farm route left the stage map')
                    if any(r.get('action') for r in rows):raise ValueError('Farm strip must not include shore/Surf transitions')
                    current_profile(stage).field_ready(t,'farm')
                    config={'version':1,'routes':{'farm':rows}};HP.write_config(config)
                    H.T.clear(t,True);H.S.update(mode=None,mask=0)
                    H.T.report(f'Saved farm route: {route_path(stage)}. Record the healing round trip next.')
                else:HP.save(t)
                return
            if action!='record' or len(args)!=3 or args[2] not in ('farm','heal'):raise ValueError('route STAGE record farm|heal')
            if journal().get('pending'):raise ValueError('Reconcile pending battle evidence before recording')
            H.T.clear(t,True);H.S.update(mode='hp_probe',staryu_record_kind=args[2],staryu_record_stage=stage)
            H.add(t,'FieldInput_Update',record_start)
            H.T.report('Awaiting field input to verify coordinates and begin recording. Close menus.');debugger.HandleCommand('continue');return
        if cmd in ('train','resume'):
            if cmd=='resume':
                if args:raise ValueError('resume has no arguments; it reuses the last stage/helper/limit')
                data=journal()
                if 'stage' not in data:raise ValueError('No previous training stage; use train STAGE')
                stage,helper_slot,limit=data['stage'],data.get('helper_slot'),data.get('limit',200)
            else:
                parser=Parser(add_help=False);parser.add_argument('stage',choices=tuple(STAGES))
                parser.add_argument('--switch-slot',type=int);parser.add_argument('--limit',type=int,default=200)
                options=parser.parse_args(args);stage,helper_slot,limit=options.stage,options.switch_slot,options.limit
                if journal().get('pending'):raise ValueError('Pending battle evidence exists; use resume instead of train')
            if helper_slot is not None and not 2<=helper_slot<=6:raise ValueError('--switch-slot must be 2..6')
            if not 1<=limit<=10000:raise ValueError('--limit must be 1..10000 verified KOs')
            f=H.T.frame(t)
            if any((f.GetThread().GetFrameAtIndex(i).GetFunctionName() or '').startswith('Battle') for i in range(f.GetThread().GetNumFrames())):
                raise ValueError('Finish the current battle manually, return to the field and resume; no battle-start guess is allowed')
            profile=current_profile(stage,helper_slot,limit);d=profile.snapshot(t);profile.helper(t)
            if profile.selection['slot']!=1:raise ValueError('Move selected Staryu/Starmie to lead, then select 1 before training')
            config=read_json(route_path(stage),{})
            profile.validate_routes(config.get('routes',{}))
            if config.get('heal_facing') not in (16,32,64,128):raise ValueError('Record and save a healing round trip first')
            H.S.update(route_owner='staryu',route_path=route_path(stage));H.S.pop('surf_action',None)
            profile.save('armed; awaiting verified field input')
            H.auto_start(t,profile,route_path(stage),config['heal_facing'])
            H.T.report(f'Armed Staryu/Starmie {stage}; Surf; '+('switching to Giratina' if helper_slot else 'direct battles')+f'; limit {limit} verified KOs. Close menus. Live correctness is not assumed.')
            debugger.HandleCommand('continue');return
        raise ValueError('Unknown Staryu command; use teach staryu help')
    except Exception:H.T.report(traceback.format_exc())
