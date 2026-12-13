"""Offline policy/recording/controller checks; never attach to the game."""
import importlib
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock,patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from hg_hoothoot import HoothootHP,validate_path,validate_bundle,split_healing_trip
import hg_hoothoot as HP


def mon(**updates):
    d=dict(SPECIES=487,LEVEL=50,HP=100,MAX_HP=100,STATUS=0,HELD_ITEM=112,POKERUS=0,
        MOVE1=425,MOVE1_PP=20,MOVE2=225,MOVE2_PP=20,MOVE3=0,MOVE3_PP=0,MOVE4=0,MOVE4_PP=0,
        HP_EV=0,ATK_EV=0,DEF_EV=252,SPEED_EV=0,SPATK_EV=0,SPDEF_EV=0,PERSONALITY=123)
    d.update(updates);return d


def row(p,key=0):return dict(p=list(p),key=key)


def routes():
    return {
        'farm':[row((96,4,4),16),row((96,5,4),16),row((96,6,4))],
        'heal':[row((96,6,4),16),row((96,7,4),64),row((200,1,5),64),row((200,1,4))],
        'return':[row((200,1,4),128),row((200,1,5),128),row((96,7,4),32),row((96,6,4))],
    }


class PolicyTests(unittest.TestCase):
    def test_ecruteak_headbutt_targets_have_only_hp_yield(self):
        root=Path(__file__).resolve().parents[1]/'upstream/pokeheartgold/files'
        stats=json.loads((root/'poketool/personal/personal.json').read_text())['baseStats']
        table=next(t for t in json.loads((root/'arc/headbutt.json').read_text())['tables'] if t['Map']=='T27')
        self.assertEqual(HP.EcruteakHeadbuttHP.species,{163})
        for species in HP.EcruteakHeadbuttHP.species:
            self.assertEqual([stats[species][k+'_yield'] for k in ('hp','atk','def','speed','spatk','spdef')],[1,0,0,0,0,0])
            self.assertTrue(any(row['species']=='SPECIES_'+stats[species]['species'] for row in table['CommonMons']))
        policy=HP.EcruteakHeadbuttHP()
        policy.validate_mon(mon())
        self.assertEqual(policy.attack_slot(mon()),1)
        self.assertEqual(policy.gain(mon(HELD_ITEM=215)),2)
        self.assertTrue(policy.need_heal(mon(MOVE2_PP=2)))

    def test_tree_controller_checks_position_goal_and_healing(self):
        root=Path(__file__).resolve().parents[1]
        for position,data,message in [((78,414,168),mon(HP_EV=252),'HP training complete'),
                                      ((78,414,168),mon(MOVE2_PP=2),'Heal Giratina'),
                                      ((78,1,1),mon(),'Face a Headbutt tree')]:
            controller=types.SimpleNamespace(
                AUTO={'phase':'starting'},S={'verified':(123,456)},
                T=types.SimpleNamespace(ROOT=root),cb_target=Mock(return_value='target'),
                probe=Mock(),position=Mock(return_value=position),
                getter=Mock(side_effect=[100,0]),auto_snapshot=Mock(return_value=data),
                halt=Mock(return_value=True))
            with patch.object(HP,'H',controller):
                self.assertTrue(HP.tree_field(None,None,None))
            self.assertIn(message,controller.halt.call_args.args[1])

    def test_actual_cartridge_yield_and_night_encounters(self):
        root=Path(__file__).resolve().parents[1]/'upstream/pokeheartgold/files'
        stats=json.loads((root/'poketool/personal/personal.json').read_text())['baseStats'][163]
        self.assertEqual(stats['species'],'HOOTHOOT')
        self.assertEqual([stats[k+'_yield'] for k in ('hp','atk','def','speed','spatk','spdef')],[1,0,0,0,0,0])
        encounters=json.loads((root/'fielddata/encountdata/gs_enc_data.json').read_text())
        def find(node):
            if isinstance(node,dict):
                if node.get('map')=='D22R0101':return node
                for value in node.values():
                    result=find(value)
                    if result:return result
            elif isinstance(node,list):
                for value in node:
                    result=find(value)
                    if result:return result
        park=find(encounters);self.assertIsNotNone(park)
        self.assertTrue(all(m['species']['nite']=='SPECIES_HOOTHOOT' for m in park['land']['mons']))

    def test_ev_boosters_and_wrong_power_items(self):
        for item,pokerus,gain in [(0,0,1),(112,0,1),(215,0,2),(0,16,2),(215,16,4),(294,0,5),(294,16,10)]:
            self.assertEqual(HoothootHP.gain(mon(HELD_ITEM=item,POKERUS=pokerus)),gain)
        for item in range(289,294):
            with self.assertRaises(RuntimeError):HoothootHP.gain(mon(HELD_ITEM=item))

    def test_dragon_breath_slot_pp_and_health(self):
        self.assertEqual(HoothootHP.attack_slot(mon()),1)
        self.assertFalse(HoothootHP.need_heal(mon()))
        self.assertTrue(HoothootHP.need_heal(mon(MOVE2_PP=2)))
        self.assertIsNone(HoothootHP.attack_slot(mon(MOVE2_PP=0)))
        self.assertTrue(HoothootHP.need_heal(mon(HP=74)))
        self.assertTrue(HoothootHP.need_heal(mon(STATUS=1)))
        with self.assertRaises(RuntimeError):HoothootHP.validate_mon(mon(SPECIES=214))
        with self.assertRaises(RuntimeError):HoothootHP.validate_mon(mon(MOVE2=425))

    def test_hp_only_ev_verification(self):
        before=(12,0,252,0,0,0)
        HoothootHP.verify_evs(before,(14,0,252,0,0,0),2)
        HoothootHP.verify_evs(before,before,0)
        for after,expected in [((14,1,252,0,0,0),2),((13,0,252,0,0,0),0),((15,0,252,0,0,0),2)]:
            with self.assertRaises(RuntimeError):HoothootHP.verify_evs(before,after,expected)


class RouteTests(unittest.TestCase):
    def test_tree_round_trip_and_facing_validation(self):
        r=routes()
        r['farm']=[row((78,414,168))]
        r['heal'][0]=row((78,414,168),16)
        r['return'][-1]=row((78,414,168))
        config={'tree':{'p':[78,414,168],'facing':64},'heal_facing':64,'routes':r}
        HP.validate_tree_config(config)
        config['tree']['facing']=0
        with self.assertRaises(RuntimeError):HP.validate_tree_config(config)
        config['tree']['facing']=64
        config['routes']['return'][-1]=row((78,415,168))
        with self.assertRaises(RuntimeError):HP.validate_tree_config(config)

    def test_two_recordings_preserve_explicit_warps_both_ways(self):
        r=routes();trip=r['heal'][:-1]+r['return']
        outward,back=split_healing_trip(trip,3)
        self.assertEqual(outward,r['heal']);self.assertEqual(back,r['return'])
        HoothootHP.validate_routes(dict(farm=r['farm'],heal=outward,**{'return':back}))
        self.assertEqual(trip[3]['key'],128)  # splitting never mutates the recording

    def test_reject_wrong_map_missing_nurse_and_bad_routes(self):
        r=routes();r['farm'][0]['p'][0]=487
        with self.assertRaises(RuntimeError):HoothootHP.validate_routes(r)
        for nurse in (None,0,99):
            with self.assertRaises(RuntimeError):split_healing_trip(routes()['heal'],nurse)
        with self.assertRaises(RuntimeError):validate_path([row((96,1,1),16),row((96,3,1))],'farm')
        with self.assertRaises(RuntimeError):validate_path([row((96,1,1),16),row((96,2,1),32),row((96,1,1))],'farm')
        r=routes();r['return'][-1]['p']=[96,8,4]
        with self.assertRaises(RuntimeError):validate_bundle(r)


class ControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original_lldb=sys.modules.get('lldb')
        sys.modules['lldb']=types.ModuleType('lldb')
        cls.h=importlib.import_module('hg_teach')
        HP.H=cls.h

    @classmethod
    def tearDownClass(cls):
        if cls.original_lldb is None:sys.modules.pop('lldb',None)
        else:sys.modules['lldb']=cls.original_lldb

    def setUp(self):
        self.h.AUTO.clear();self.h.AUTO.update(policy=HoothootHP(),phase='field')
        self.h.S.clear();self.h.S.update(mode=None,mask=0,purpose='farm')

    def test_encounter_approval_is_hoothoot_hp_only(self):
        for enemy,purpose,hp,held,approved in [(163,'farm',0,112,True),(19,'farm',0,112,False),
                (163,'heal',0,112,False),(163,'farm',250,294,False)]:
            self.h.AUTO['phase']='field';self.h.S['purpose']=purpose
            d=mon(enemy=enemy,enemy_level=10,battle_type=0,battle_lead=487,HP_EV=hp,HELD_ITEM=held)
            with patch.object(self.h,'auto_snapshot',return_value=d),patch.object(self.h,'cb_target'),patch.object(self.h,'log'):
                self.assertFalse(self.h.auto_encounter(Mock(),None,None))
            self.assertEqual(self.h.AUTO['approved'],approved)
            self.assertEqual(self.h.AUTO['before'],hp)

    def test_native_tree_hooks_omit_per_frame_input_breakpoint(self):
        self.h.T.ACTIVE.clear()
        def add(target,name,callback):self.h.T.ACTIVE.append(len(self.h.T.ACTIVE)+1)
        with patch.object(self.h.T,'clear'),patch.object(self.h.T,'arm') as arm,\
             patch.object(self.h,'add',side_effect=add) as hooks,patch.object(self.h,'named'):
            self.h.install_auto_hooks(Mock(),HP.tree_field,native_input=True)
        arm.assert_not_called()
        self.assertEqual([call.args[1] for call in hooks.call_args_list],['Battle_LaunchApp','FieldInput_Update','Battle_Exit'])
        self.assertEqual(self.h.AUTO['field_hook'],2)

    def test_native_resume_disables_field_hook_until_battle_exit(self):
        self.h.AUTO.update(native_input=True,native_configured=True,field_hook=7)
        target=Mock()
        with patch.object(self.h.T,'call',return_value=0) as call:
            self.assertFalse(HP.native_resume(target,mon()))
        self.assertEqual(call.call_args.args[1],'HG_TrainerSetMode')
        target.FindBreakpointByID.return_value.SetEnabled.assert_called_with(False)
        self.h.AUTO['phase']='battle'
        with patch.object(self.h,'cb_target',return_value=target):
            self.assertFalse(self.h.auto_exit(Mock(),None,None))
        target.FindBreakpointByID.return_value.SetEnabled.assert_called_with(True)

    def test_native_tree_rejects_unexpected_travel_encounters(self):
        self.h.AUTO.update(native_input=True)
        with patch.object(self.h.T,'call',return_value=0xffffffff),patch.object(self.h,'cb_target'),\
             patch.object(self.h,'halt',return_value=True) as halt,patch.object(self.h,'auto_snapshot') as snapshot:
            self.assertTrue(self.h.auto_encounter(Mock(),None,None))
        snapshot.assert_not_called()
        self.assertIn('travelling',halt.call_args.args[1])

    def test_tree_healing_recording_saved_separately(self):
        r=routes();r['farm']=[row((78,414,168))]
        r['heal'][0]=row((78,414,168),16);r['return'][-1]=row((78,414,168))
        with tempfile.TemporaryDirectory() as temporary,patch.object(self.h.T,'ROOT',Path(temporary)),\
             patch.object(self.h.T,'clear'),patch.object(self.h.T,'report'):
            self.h.S['hp_tree_mode']=True
            HP.write_config({'version':1,'tree':{'p':[78,414,168],'facing':64},'routes':{'farm':r['farm']}})
            self.h.S.update(mode='record',name='hp_heal',bad=False,rows=r['heal'][:-1]+r['return'],hp_nurse=3,hp_nurse_facing=64)
            HP.save(Mock());config=HP.read_config()
            HP.validate_tree_config(config)
            self.assertEqual(config['routes'],r)
            self.assertEqual(HP.config_path().name,HP.TREE_ROUTE_NAME)
            self.assertFalse((Path(temporary)/'local-runtime'/HP.HP_ROUTE_NAME).exists())

    def test_tree_needing_heal_starts_recorded_outbound_leg(self):
        self.h.S['verified']=(1,2)
        r=routes();r['farm']=[row((78,414,168))]
        r['heal'][0]=row((78,414,168),16);r['return'][-1]=row((78,414,168))
        config={'tree':{'p':[78,414,168],'facing':64},'heal_facing':64,'routes':r}
        self.h.AUTO.update(phase='after_battle',tree_position=(78,414,168),before_evs=(0,0,252,0,0,0),expected=1,approved=True)
        with patch.object(self.h,'position',return_value=(78,414,168)),patch.object(self.h,'cb_target'),\
             patch.object(self.h,'auto_snapshot',return_value=mon(HP_EV=1,MOVE2_PP=2)),\
             patch.object(HP,'read_config',return_value=config),patch.object(self.h,'choose_path') as choose,\
             patch.object(self.h,'log'):
            self.assertFalse(HP.tree_field(Mock(),None,None))
        choose.assert_called_once_with((78,414,168),'heal')
        self.assertEqual(self.h.AUTO['phase'],'field')

    def test_resume_current_battle_checks_enemy_before_fighting(self):
        config={'tree':{'p':[78,403,183],'facing':16},'heal_facing':64}
        for enemy in (163,102,204):
            with self.subTest(enemy=enemy):
                frame=Mock();frame.GetPC.return_value=100
                with patch.object(self.h.T,'frame',return_value=frame),patch.object(self.h.T,'address',return_value=100),\
                     patch.object(self.h,'reg',side_effect=lambda f,n:{'x0':1000,'x2':0,'x3':0}[n]),\
                     patch.object(self.h,'auto_call',side_effect=[0,111,222]),\
                     patch.object(self.h,'mon_info',side_effect=[mon(),mon(SPECIES=enemy)]),\
                     patch.object(HP,'read_config',return_value=config),patch.object(HP,'validate_tree_config'),\
                     patch.object(self.h,'auto_snapshot',return_value=mon()),patch.object(self.h.T,'call',return_value=0),\
                     patch.object(self.h,'install_auto_hooks'),patch.object(self.h,'auto_command_menu',return_value=False),\
                     patch.object(self.h.T,'report'):
                    HP.resume_tree_battle(Mock())
                self.assertEqual(self.h.AUTO['phase'],'battle')
                self.assertEqual(self.h.AUTO['approved'],enemy==163)
                self.assertEqual(self.h.AUTO['expected'],1 if enemy==163 else 0)
                self.assertFalse(self.h.AUTO['native_input'])
                self.assertEqual(self.h.AUTO['tree_position'],(78,403,183))

    def test_resume_rejects_other_stack_locations(self):
        frame=Mock();frame.GetPC.return_value=200
        with patch.object(self.h.T,'frame',return_value=frame),patch.object(self.h.T,'address',return_value=100),\
             patch.object(self.h,'auto_call') as call:
            with self.assertRaisesRegex(RuntimeError,'entry stop'):HP.resume_tree_battle(Mock())
        call.assert_not_called()

    def test_tree_return_arrival_resumes_stationary_farming(self):
        self.h.AUTO.update(headbutt=True,phase='field',budget=100)
        self.h.S.update(verified=(1,2),purpose='return',path=[row((78,414,168))],index=0,stalled=0)
        with patch.object(self.h,'position',return_value=(78,414,168)),patch.object(self.h,'cb_target'):
            self.assertFalse(self.h.auto_field(Mock(),None,None))
        self.assertEqual(self.h.S['purpose'],'farm')
        self.assertEqual(self.h.AUTO['budget'],0)
        self.assertIsNone(self.h.S['path'])

    def test_headbutt_does_not_override_walking_input(self):
        self.h.AUTO.update(headbutt=True,tree_facing=64,budget=0)
        self.h.T.RUN['field']=0x1088
        process=Mock();process.WriteMemory.side_effect=lambda address,data,error:len(data)
        target=Mock();target.GetProcess.return_value=process
        error=types.SimpleNamespace(Success=lambda:True)
        with patch.object(self.h,'cb_target',return_value=target),patch.object(self.h,'reg',return_value=0x1000),\
             patch.object(self.h.T,'read',return_value=0),patch.object(self.h.lldb,'SBError',return_value=error,create=True):
            self.h.S.update(purpose='heal',mask=16,age=0)
            self.assertFalse(self.h.auto_input(Mock(),None,None))
            self.assertEqual(int.from_bytes(process.WriteMemory.call_args.args[1],'little'),16)
            self.h.S['purpose']='farm';self.h.AUTO['budget']=0
            self.assertFalse(self.h.auto_input(Mock(),None,None))
            self.assertEqual(int.from_bytes(process.WriteMemory.call_args.args[1],'little'),64)

    def test_direct_attack_even_when_giratina_is_below_level_five(self):
        self.h.AUTO.update(phase='battle',turns=0,approved=True,lead_level=1,switch_pending=False)
        registers={'x0':1234,'x2':0,'x3':0}
        with patch.object(self.h,'reg',side_effect=lambda f,n:registers[n]),patch.object(self.h,'cb_target'),\
             patch.object(self.h,'auto_call',return_value=88),patch.object(self.h,'mon_info',return_value=mon(LEVEL=1)):
            self.assertFalse(self.h.auto_command_menu(Mock(),None,None))
        self.assertEqual(self.h.AUTO['action'],'attack');self.assertEqual(self.h.AUTO['move_slot'],1)

    def test_sleep_waits_but_low_hp_other_status_and_wrong_species_flee(self):
        for status,hp,approved,action in [(3,100,True,'attack'),(7,100,True,'attack'),
                (3,20,True,'flee'),(8,100,True,'flee'),(3,100,False,'flee')]:
            with self.subTest(status=status,hp=hp,approved=approved):
                self.h.AUTO.update(phase='battle',turns=0,approved=approved,lead_level=50,switch_pending=False,need_heal=False)
                registers={'x0':1234,'x2':0,'x3':0}
                with patch.object(self.h,'reg',side_effect=lambda f,n:registers[n]),patch.object(self.h,'cb_target'),\
                     patch.object(self.h,'auto_call',return_value=88),patch.object(self.h,'mon_info',return_value=mon(STATUS=status,HP=hp)):
                    self.assertFalse(self.h.auto_command_menu(Mock(),None,None))
                self.assertEqual(self.h.AUTO['action'],action)
                if action=='attack':self.assertFalse(self.h.AUTO['need_heal'])

    def test_goal_stops_before_more_walking_or_battles(self):
        self.h.AUTO.update(refresh=True);self.h.S['verified']=(1,2)
        with patch.object(self.h,'position',return_value=(96,6,4)),patch.object(self.h,'cb_target'),\
             patch.object(self.h,'auto_snapshot',return_value=mon(HP_EV=252)),patch.object(self.h,'halt',return_value=True) as halt:
            self.assertTrue(self.h.auto_field(Mock(),None,None))
        self.assertIn('HP training complete',halt.call_args.args[1])

    def test_boosted_gain_stops_before_overshooting(self):
        self.h.AUTO.update(refresh=True);self.h.S['verified']=(1,2)
        with patch.object(self.h,'position',return_value=(96,6,4)),patch.object(self.h,'cb_target'),\
             patch.object(self.h,'auto_snapshot',return_value=mon(HP_EV=250,HELD_ITEM=294)),patch.object(self.h,'halt',return_value=True) as halt:
            self.assertTrue(self.h.auto_field(Mock(),None,None))
        self.assertIn('overshoot',halt.call_args.args[1])

    def test_original_defense_policy_remains_default(self):
        self.h.AUTO['policy']=None
        self.assertEqual(self.h.auto_ev_key(),'DEF_EV')
        self.assertEqual(self.h.auto_goal(),252)
        self.assertEqual(self.h.auto_gain(mon(HELD_ITEM=215,POKERUS=16)),4)

    def test_nurse_facing_then_a_pulses(self):
        self.h.AUTO.update(phase='healing',budget=0,heal_facing=64)
        self.h.T.RUN['field']=0x1088
        process=Mock();process.WriteMemory.side_effect=lambda address,data,error:len(data)
        target=Mock();target.GetProcess.return_value=process
        error=types.SimpleNamespace(Success=lambda:True)
        with patch.object(self.h,'cb_target',return_value=target),patch.object(self.h,'reg',return_value=0x1000),\
             patch.object(self.h.T,'read',return_value=0),patch.object(self.h.lldb,'SBError',return_value=error,create=True):
            for _ in range(19):self.assertFalse(self.h.auto_input(Mock(),None,None))
        keys=[int.from_bytes(c.args[1],'little') for c in process.WriteMemory.call_args_list]
        self.assertEqual(keys[:12],[64]*12);self.assertEqual(keys[12],0);self.assertEqual(keys[18],1)

    def test_nurse_event_marks_tile_and_facing(self):
        self.h.S.update(mode='record',name='hp_heal',verified=(77,1234),rows=routes()['heal'])
        with patch.object(self.h,'cb_target'),patch.object(self.h,'raw_position',return_value=(0,0,0,(200,1,4))),\
             patch.object(self.h,'getter',side_effect=[9000,0]),patch.object(self.h,'log'):
            self.assertFalse(HP.hp_record_nurse(Mock(),None,None))
        self.assertEqual(self.h.S['hp_nurse'],3);self.assertEqual(self.h.S['hp_nurse_facing'],64)

    def test_recording_saves_separate_hp_file_and_both_legs(self):
        with tempfile.TemporaryDirectory() as temporary,patch.object(self.h.T,'ROOT',Path(temporary)),\
             patch.object(self.h.T,'clear'),patch.object(self.h.T,'report'):
            original=Path(temporary)/'local-runtime/teach_routes.json'
            original.parent.mkdir();original.write_text('{"old":"defense routes"}')
            r=routes();HP.write_config({'version':1,'routes':{'farm':r['farm']}})
            self.h.S.update(mode='record',name='hp_heal',bad=False,rows=r['heal'][:-1]+r['return'],hp_nurse=3,hp_nurse_facing=64)
            HP.save(Mock())
            saved=HP.read_config();self.assertEqual(saved['routes'],r);self.assertEqual(saved['heal_facing'],64)
            self.assertEqual(original.read_text(),'{"old":"defense routes"}')

    def test_recording_keeps_start_anchor_and_allows_manual_battles(self):
        with tempfile.TemporaryDirectory() as temporary,patch.object(self.h.T,'ROOT',Path(temporary)),\
             patch.object(self.h.T,'clear'),patch.object(self.h,'add') as add,\
             patch.object(self.h,'raw_position',return_value=(0,0,0,(96,6,4))):
            HP.write_config({'version':1,'routes':{'farm':routes()['farm']}})
            self.h.S['verified']=(77,1234)
            target=Mock();target.GetProcess.return_value.GetProcessID.return_value=77
            HP.record(target,'heal')
            self.assertEqual(self.h.S['rows'],[row((96,6,4))])
            self.assertEqual([c.args[1] for c in add.call_args_list],['FieldInput_Update','ScrCmd_HealParty'])


if __name__=='__main__':unittest.main()
