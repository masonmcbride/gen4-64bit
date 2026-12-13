"""Offline source/policy/controller tests. No process attachment or save writes."""
import importlib
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from hg_training_profiles import GameData,StaryuRules,EV_KEYS,TARGET,check_target,verify_battle
import hg_staryu as R


def mon(**updates):
    d=dict(SPECIES=120,PERSONALITY=1235,OT_ID=7,ABILITY=30,IS_EGG=0,EXPERIENCE=8000,
           LEVEL=20,HP=60,MAX_HP=60,STATUS=0,HELD_ITEM=215,POKERUS=0,pointer=99,slot=1,NATURE=10)
    d.update({key:0 for key in EV_KEYS})
    d.update({key+'_IV':31 for key in ('HP','ATK','DEF','SPEED','SPATK','SPDEF')})
    for i in range(1,5):d.update({f'MOVE{i}':57 if i==1 else 0,f'MOVE{i}_PP':15 if i==1 else 0,f'MOVE{i}_MAX_PP':15 if i==1 else 0})
    d.update(updates);return d


def pending(**updates):
    d=dict(before=[0]*6,expected=[0,0,0,2,0,0],enemy=19,approved=True,
           participated=True,award_seen=True,outcome=1,item=215,pokerus=0)
    d.update(updates);return d


def row(p,key=0,**extra):return dict(p=list(p),key=key,**extra)
def routes():
    return {'farm':[row((39,4,4),16),row((39,5,4))],
            'heal':[row((39,5,4),16),row((39,6,4),64),row((200,1,5),64),row((200,1,4))],
            'return':[row((200,1,4),128),row((200,1,5),128),row((39,6,4),32,action='surf'),row((39,5,4))]}


class RulesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.data=GameData()

    def test_authoritative_species_yields(self):
        for species,index,value in ((19,3,1),(54,4,1),(55,4,2),(92,4,1),(79,0,1)):
            expected=[0]*6;expected[index]=value
            self.assertEqual(self.data.yield_vector(species),tuple(expected))

    def test_brace_active_cured_and_no_pokerus(self):
        for item,virus,expected in ((0,0,1),(215,0,2),(0,0x10,2),(215,0x10,4),(215,0x13,4),(215,1,4)):
            self.assertEqual(self.data.gains(19,item,virus)[3],expected)
        self.assertEqual(self.data.gains(55,215,0)[4],4)
        self.assertEqual(self.data.gains(55,215,0x10)[4],8)

    def test_power_item_gain_is_sourced_but_mixed_yields_rejected(self):
        weight=self.data.items['POWER_WEIGHT']
        self.assertEqual(self.data.gains(19,weight,0),(4,0,0,1,0,0))
        self.assertEqual(StaryuRules('speed',self.data).expected(mon(HELD_ITEM=weight),19),(0,)*6)

    def test_mixed_psyduck_golduck_yields_and_overshoot(self):
        rules=StaryuRules('spatk',self.data)
        self.assertEqual(rules.expected(mon(SPATK_EV=250),54),(0,0,0,0,2,0))
        self.assertEqual(rules.expected(mon(SPATK_EV=250),55),(0,)*6)
        self.assertEqual(rules.expected(mon(SPATK_EV=248),55),(0,0,0,0,4,0))
        self.assertEqual(rules.expected(mon(SPATK_EV=248,POKERUS=16),55),(0,)*6)
        self.assertEqual(rules.expected(mon(SPATK_EV=248,POKERUS=16),54),(0,0,0,0,4,0))

    def test_final_hp_exact_four_and_odd_remainders(self):
        rules=StaryuRules('hp',self.data)
        self.assertEqual(rules.expected(mon(SPEED_EV=252,SPATK_EV=252,HP_EV=2),79),(2,0,0,0,0,0))
        self.assertEqual(rules.expected(mon(HP_EV=3),79),(0,)*6)
        self.assertEqual(rules.expected(mon(HP_EV=3,HELD_ITEM=0),79),(1,0,0,0,0,0))
        self.assertEqual(rules.expected(mon(POKERUS=16),79),(4,0,0,0,0,0))
        self.assertEqual(rules.expected(mon(HP_EV=4),79),(0,)*6)

    def test_unwanted_encounters_always_zero(self):
        for stage,enemy in (('speed',92),('spatk',19),('hp',80),('spatk-night',19)):
            self.assertEqual(StaryuRules(stage,self.data).expected(mon(),enemy),(0,)*6)

    def test_generation_four_limits_and_exact_target(self):
        check_target(TARGET)
        for current in ((256,0,0,0,0,0),(255,255,255,0,0,0),(4,1,0,252,252,0),(4,0,0,253,252,0)):
            with self.assertRaises(ValueError):check_target(current)
        self.assertEqual(sum(TARGET),508)

    def test_time_surf_and_map_guards(self):
        speed=StaryuRules('speed');night=StaryuRules('spatk-night')
        self.assertTrue(speed.environment(155,False,0));self.assertTrue(speed.environment(156,False,1))
        self.assertFalse(speed.environment(155,False,2));self.assertFalse(speed.environment(110,False,0))
        self.assertTrue(night.environment(155,False,2));self.assertFalse(night.environment(155,False,1))
        self.assertTrue(StaryuRules('spatk').environment(39,True,1))
        self.assertFalse(StaryuRules('spatk').environment(39,False,1))
        self.assertTrue(StaryuRules('hp').environment(177,True,1))

    def test_source_encounter_tables_match_training_locations(self):
        data=json.loads((self.data.root/'upstream/pokeheartgold/files/fielddata/encountdata/gs_enc_data.json').read_text())
        entries={}
        def visit(node):
            if isinstance(node,dict):
                if 'map' in node:entries[node['map']]=node
                for value in node.values():visit(value)
            elif isinstance(node,list):
                for value in node:visit(value)
        visit(data)
        self.assertEqual({m['species'] for m in entries['R35']['surf']['mons']},{'SPECIES_PSYDUCK','SPECIES_GOLDUCK'})
        self.assertEqual({m['species'] for m in entries['D26R0102']['surf']['mons']},{'SPECIES_SLOWPOKE'})
        for key in ('D15R0102','D15R0103'):
            self.assertTrue(any(m['species']['day']=='SPECIES_RATTATA' for m in entries[key]['land']['mons']))
            self.assertTrue(any(m['species']['nite']=='SPECIES_GASTLY' for m in entries[key]['land']['mons']))

    def test_exact_delta_requires_participation_and_award(self):
        after=(0,0,0,2,0,0)
        self.assertTrue(verify_battle(pending(),after))
        for kwargs in ({'participated':False},{'award_seen':False},{'approved':False},{'outcome':2}):
            with self.assertRaises(ValueError):verify_battle(pending(**kwargs),after)
        with self.assertRaises(ValueError):verify_battle(pending(),(0,1,0,2,0,0))
        with self.assertRaises(ValueError):verify_battle(pending(),(0,0,0,4,0,0))
        with self.assertRaises(ValueError):verify_battle(pending(),(0,)*6)

    def test_cancelled_battle_is_not_a_knockout(self):
        self.assertFalse(verify_battle(pending(award_seen=False,outcome=5),(0,)*6))
        self.assertFalse(verify_battle(pending(award_seen=False,approved=False,expected=[0]*6,outcome=6),(0,)*6))
        with self.assertRaises(ValueError):verify_battle(pending(award_seen=False,outcome=2),(0,)*6)

    def test_interruption_can_only_reconcile_actual_evidence(self):
        self.assertTrue(verify_battle(pending(outcome=None),(0,0,0,2,0,0)))
        self.assertFalse(verify_battle(pending(award_seen=False,outcome=None),(0,)*6))
        with self.assertRaises(ValueError):verify_battle(pending(award_seen=False,outcome=None),(0,0,0,2,0,0))


class ControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.previous_lldb=sys.modules.get('lldb')
        sys.modules.setdefault('lldb',types.ModuleType('lldb'))
        cls.h=importlib.import_module('hg_teach')

    @classmethod
    def tearDownClass(cls):
        if cls.previous_lldb is None:sys.modules.pop('lldb',None)

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        patcher=patch.object(self.h.T,'ROOT',Path(self.tmp.name));patcher.start();self.addCleanup(patcher.stop)
        self.h.AUTO.clear();self.h.S.clear();R.H=self.h
        self.selection={'slot':1,'identity':[1235,7]}
        R.write_json(R.journal_path(),{'version':1,'selected':self.selection})
        self.profile=R.Profile('speed',self.selection)
        self.h.AUTO.update(policy=self.profile,phase='field')

    def test_evolution_preserves_profile_identity(self):
        self.profile.validate_mon(mon());self.profile.validate_mon(mon(SPECIES=121))
        for updates in ({'SPECIES':119},{'PERSONALITY':1236},{'IS_EGG':1},{'MOVE1':33},{'ATK_EV':1}):
            with self.assertRaises(ValueError):self.profile.validate_mon(mon(**updates))

    def test_read_only_inspection_includes_all_requested_fields(self):
        values=mon();fs={key:i for i,key in enumerate(values)}
        with patch.object(R,'slot_pointer',return_value=99),patch.object(self.h.T,'fields',return_value=fs),\
             patch.object(self.h.T,'mondata',side_effect=lambda t,p,key,fields:values[key]) as getter:
            description=R.describe(R.pokemon(Mock(),1))
        self.assertEqual(description['nature'],'TIMID');self.assertEqual(description['ability']['name'],'NATURAL_CURE')
        self.assertEqual(len(description['IVs']),6);self.assertEqual(len(description['EVs']),6)
        self.assertEqual(len(description['moves']),4);self.assertEqual(description['moves'][0]['name'],'SURF')
        self.assertEqual(description['Pokerus']['EV_multiplier'],1)
        self.assertTrue(all(call.args[1]==99 for call in getter.call_args_list))

    def test_inventory_uses_only_getters_and_counts_equipped_brace(self):
        ids=R.DATA.items
        quantities={ids['HM03']:1,ids['GOOD_ROD']:1,ids['WATER_STONE']:0,ids['POKE_BALL']:12}
        def call(t,name,ret,*args):
            if name=='SaveData_Get':return 100
            if name=='Save_Bag_Get':return 200
            if name=='Bag_GetQuantity':return quantities.get(int(args[-1].split(',')[1]),0)
            raise AssertionError(name)
        with patch.object(self.h.T,'call',side_effect=call) as getter,patch.object(R,'party',return_value=(300,2)),\
             patch.object(R,'slot_pointer',side_effect=lambda t,slot:1000+slot),patch.object(self.h.T,'fields'),\
             patch.object(self.h.T,'mondata',side_effect=lambda t,p,key,fs:215 if p==1002 else 0):
            result=R.inventory(Mock())
        self.assertEqual(result['bag_quantities']['POKE_BALL'],12)
        self.assertEqual(result['bag_quantities']['WATER_STONE'],0)
        self.assertEqual(result['Macho_Brace_equipped_slots'],[2])
        self.assertEqual({call.args[1] for call in getter.call_args_list},{'SaveData_Get','Save_Bag_Get','Bag_GetQuantity'})

    def test_diagnostics_and_errors_copy_to_clipboard(self):
        debugger=Mock()
        with patch.object(self.h.T,'target',return_value=Mock()),patch.object(R,'pokemon',return_value=mon()),\
             patch.object(self.h.T.subprocess,'run') as pbcopy,patch('builtins.print'):
            R.command_staryu(self.h,debugger,'inspect 1',None,None)
            self.assertEqual(pbcopy.call_args.args[0],['pbcopy'])
            self.assertIn(b'EV_total',pbcopy.call_args.kwargs['input'])
            R.command_staryu(self.h,debugger,'nonsense',None,None)
            self.assertIn(b'Unknown Staryu command',pbcopy.call_args.kwargs['input'])
        debugger.HandleCommand.assert_not_called()

    def test_select_is_metadata_only_and_never_starts_training(self):
        with patch.object(self.h.T,'target',return_value=Mock()),patch.object(R,'pokemon',return_value=mon()),\
             patch.object(self.h.T,'report'),patch.object(self.h,'auto_start') as start:
            debugger=Mock();R.command_staryu(self.h,debugger,'select 1',None,None)
        start.assert_not_called();debugger.HandleCommand.assert_not_called()
        self.assertEqual(R.journal()['selected'],self.selection)

    def test_missing_routes_cannot_start_training(self):
        target=Mock();frame=Mock();frame.GetThread.return_value.GetNumFrames.return_value=0
        with patch.object(self.h.T,'target',return_value=target),patch.object(self.h.T,'frame',return_value=frame),\
             patch.object(R,'pokemon',return_value=mon()),patch.object(self.h.T,'report') as report,\
             patch.object(self.h,'auto_start') as start:
            debugger=Mock();R.command_staryu(self.h,debugger,'train speed',None,None)
        start.assert_not_called();debugger.HandleCommand.assert_not_called()
        self.assertIn('Record',report.call_args.args[0])

    def test_switch_training_uses_selected_giratina_slot(self):
        p=R.Profile('speed',self.selection,helper_slot=3)
        p.pending=pending(award_seen=False,outcome=None,participated=False);p.helper_identity=(99,7)
        self.h.AUTO.update(policy=p,phase='battle',turns=0,approved=True,lead_level=20,switch_pending=False)
        for slot,species,pid,expected in ((0,120,1235,'switch'),(2,487,99,'attack')):
            regs={'x0':100,'x2':0,'x3':slot}
            active=mon(SPECIES=species,MOVE1=225 if slot else 57)
            with patch.object(self.h,'reg',side_effect=lambda f,k:regs[k]),patch.object(self.h,'cb_target'),\
                 patch.object(self.h,'auto_call',return_value=88),patch.object(self.h,'mon_info',return_value=active),\
                 patch.object(self.h.T,'fields'),patch.object(self.h.T,'mondata',side_effect=lambda t,ptr,key,fs:pid if key=='PERSONALITY' else 7):
                self.assertFalse(self.h.auto_command_menu(Mock(),None,None))
            self.assertEqual(self.h.AUTO['action'],expected)
        self.assertTrue(p.pending['participated'])
        self.h.AUTO.update(switch_pending=True,party_picked=False)
        frame=Mock();frame.GetThread.return_value.GetFrameAtIndex.return_value.GetFunctionName.return_value='BattlePartyMenu_HandlePartyListSelection'
        with patch.object(self.h,'choose_return') as choose:
            self.assertFalse(self.h.auto_party_touch(frame,None,None))
        choose.assert_called_once_with(frame,2)

    def test_award_observation_is_not_itself_success(self):
        p=self.profile;p.pending=pending(award_seen=False,outcome=None)
        self.h.AUTO.update(phase='battle',player_party=1000)
        regs={'x0':1000,'x1':0,'x2':19,'x3':0}
        with patch.object(self.h,'reg',side_effect=lambda f,k:regs[k]),patch.object(self.h,'cb_target'),\
             patch.object(R,'pokemon',return_value=mon()),patch.object(self.h.T,'first_mon',return_value=99):
            self.assertFalse(R.award(Mock(),None,None))
        self.assertTrue(p.pending['award_seen']);self.assertEqual(p.verified_kos,0)
        with patch.object(self.h.T,'report'):
            p.after_battle(Mock(),mon(SPEED_EV=2))
        self.assertEqual(p.verified_kos,1);self.assertIsNone(p.pending)

    def test_live_encounter_policy_uses_enemy_specific_yield(self):
        for enemy,approved,gain in ((54,True,2),(55,False,0),(19,False,0)):
            with self.subTest(enemy=enemy):
                p=R.Profile('spatk',self.selection)
                self.h.AUTO.update(policy=p,phase='field');self.h.S['purpose']='farm'
                def read(target,address,size):return {9000:0,9008:1000,9016:2000}[address]
                with patch.object(self.h,'cb_target'),patch.object(self.h,'reg',return_value=9000),\
                     patch.object(p,'snapshot',return_value=mon(SPATK_EV=250)),\
                     patch.object(R,'pokemon',return_value=mon(SPATK_EV=250)),\
                     patch.object(self.h.T,'read',side_effect=read),patch.object(self.h.T,'first_mon',return_value=99),\
                     patch.object(self.h.T,'fields'),patch.object(self.h.T,'mondata',return_value=enemy),\
                     patch.object(p,'environment',return_value=True),patch.object(self.h.T,'report'):
                    self.assertFalse(p.encounter(Mock()))
                self.assertEqual(p.pending['approved'],approved)
                self.assertEqual(p.pending['expected'][4],gain)

    def test_award_requires_actual_participation_and_correct_enemy(self):
        for updates,enemy in (({'participated':False},19),({},92)):
            self.profile.pending=pending(award_seen=False,**updates)
            self.h.AUTO.update(phase='battle',player_party=1000)
            regs={'x0':1000,'x1':0,'x2':enemy,'x3':0}
            with patch.object(self.h,'reg',side_effect=lambda f,k:regs[k]),patch.object(self.h,'halt',return_value=True) as halt:
                self.assertTrue(R.award(Mock(),None,None))
            self.assertTrue(halt.called)

    def test_exit_reads_only_validated_setup_result(self):
        self.profile.pending=pending();self.h.AUTO['setup']=2000
        with patch.object(self.h,'cb_target'),patch.object(self.h,'reg',return_value=1000),\
             patch.object(self.h.T,'call',return_value=2000),patch.object(self.h.T,'read',return_value=1) as read:
            self.profile.exit_battle(Mock())
        self.assertEqual(read.call_args.args[1:],(2040,4))
        self.assertEqual(self.profile.pending['outcome'],1)

    def test_stop_and_resume_preserve_and_reconcile_pending_evidence(self):
        self.profile.pending=pending(outcome=None);self.profile.paused('move learning')
        self.assertIsNotNone(R.journal()['pending'])
        resumed=R.Profile('speed',self.selection)
        with patch.object(resumed,'snapshot',return_value=mon(SPEED_EV=2)),patch.object(self.h.T,'report'):
            resumed.field_started(Mock())
        self.assertEqual(resumed.verified_kos,1);self.assertIsNone(R.journal()['pending'])
        resumed.pending=pending(award_seen=False,outcome=None);resumed.save()
        again=R.Profile('speed',self.selection)
        with patch.object(again,'snapshot',return_value=mon()),patch.object(self.h.T,'report'):
            again.field_started(Mock())
        self.assertEqual(again.verified_kos,0);self.assertEqual(again.cancelled,1)

    def test_recorded_surf_actions_survive_nurse_round_trip_split(self):
        import hg_hoothoot as HP
        r=routes();out,back=HP.split_healing_trip(r['heal'][:-1]+r['return'],3)
        self.assertEqual(back[2]['action'],'surf')
        profile=R.Profile('spatk',self.selection)
        profile.validate_routes(dict(farm=r['farm'],heal=out,**{'return':back}))

    def test_movement_sends_surf_prompt_input_before_walking(self):
        self.h.S['verified']=(1,2);self.h.AUTO.update(phase='field',budget=50)
        with patch.object(self.h,'getter',side_effect=[100,0]):
            self.profile.movement(Mock(),row((39,6,4),32,action='surf'))
        self.assertTrue(self.h.S['surf_action']);self.assertEqual(self.h.AUTO['budget'],0)
        self.h.T.RUN['field']=0x1088
        process=Mock();process.WriteMemory.side_effect=lambda address,data,error:len(data)
        target=Mock();target.GetProcess.return_value=process
        with patch.object(self.h,'cb_target',return_value=target),patch.object(self.h,'reg',return_value=0x1000),\
             patch.object(self.h.T,'read',return_value=0),patch.object(self.h.lldb,'SBError',return_value=types.SimpleNamespace(Success=lambda:True),create=True):
            for _ in range(19):self.assertFalse(self.h.auto_input(Mock(),None,None))
        keys=[int.from_bytes(call.args[1],'little') for call in process.WriteMemory.call_args_list]
        self.assertEqual(keys[:12],[32]*12);self.assertEqual(keys[18],1)
        with patch.object(self.h,'getter',side_effect=[100,2]):
            self.profile.movement(Mock(),row((39,6,4),32,action='surf'))
        self.assertNotIn('surf_action',self.h.S)

    def test_audited_profiles_require_entry_breakpoints(self):
        target=Mock();target.BreakpointCreateByAddress.return_value.GetID.return_value=10
        with patch.object(self.h.T,'address',return_value=1000),patch.object(self.h,'set_callback'):
            self.h.named(target,'BattleController_EmitSelectCommand',Mock())
        target.BreakpointCreateByAddress.assert_called_once_with(1000)
        target.BreakpointCreateByName.assert_not_called()


if __name__=='__main__':unittest.main()
