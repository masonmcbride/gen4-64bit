"""Read-only Generation IV training rules backed by the pinned game source."""
import csv
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EV_KEYS = ('HP_EV','ATK_EV','DEF_EV','SPEED_EV','SPATK_EV','SPDEF_EV')
TARGET = (4,0,0,252,252,0)
YIELD_KEYS = ('hp','atk','def','speed','spatk','spdef')
STAGES = {
    'speed': dict(key='SPEED_EV',goal=252,species=(19,),maps=(155,156),surf=False,times=(0,1)),
    'spatk': dict(key='SPATK_EV',goal=252,species=(54,55),maps=(39,),surf=True,times=(0,1,2)),
    'spatk-night': dict(key='SPATK_EV',goal=252,species=(92,),maps=(155,156),surf=False,times=(2,)),
    'hp': dict(key='HP_EV',goal=4,species=(79,),maps=(177,181),surf=True,times=(0,1,2)),
}


def constants(name,prefix,root=ROOT):
    text=(root/'upstream/pokeheartgold/include/constants'/name).read_text()
    return {key:int(value,0) for key,value in re.findall(
        r'^\s*#define\s+'+re.escape(prefix)+r'(\w+)\s+(0x[0-9a-fA-F]+|\d+)\b',text,re.M)}


class GameData:
    def __init__(self,root=ROOT):
        self.root=Path(root)
        self.stats=json.loads((self.root/'upstream/pokeheartgold/files/poketool/personal/personal.json').read_text())['baseStats']
        self.items=constants('items.h','ITEM_',self.root)
        self.item_data={}
        with (self.root/'upstream/pokeheartgold/files/itemtool/itemdata/item_data.csv').open() as stream:
            for row in csv.DictReader(stream):
                item=self.items.get(row['item'].removeprefix('ITEM_'))
                if item is not None:self.item_data[item]=row
        # Attribute-field constants later in moves.h also start with MOVE_.
        # Actual move IDs occur first; preserve those names on collisions.
        self.moves={}
        for name,value in constants('moves.h','MOVE_',self.root).items():self.moves.setdefault(value,name)
        self.abilities={v:k for k,v in constants('abilities.h','ABILITY_',self.root).items()}
        self.natures={v:k for k,v in constants('pokemon.h','NATURE_',self.root).items()}

    def yield_vector(self,species):
        if not 0<species<len(self.stats):raise ValueError('Unknown enemy species')
        return tuple(int(self.stats[species][key+'_yield']) for key in YIELD_KEYS)

    def gains(self,species,item,pokerus):
        """Uncapped gains, before the original engine applies its 255/510 caps.

        BattleScript_CalcEffortValues adds Power-item points, doubles for ANY
        nonzero Pokerus byte (including cured), then doubles for Macho Brace.
        """
        gain=list(self.yield_vector(species))
        if item:
            if item not in self.item_data:raise ValueError('Unknown held item')
            row=self.item_data[item];effect=row['holdEffect']
            powers={f'HOLD_EFFECT_LVLUP_{key.upper()}_EV_UP':i for i,key in enumerate(YIELD_KEYS)}
            if effect in powers:gain[powers[effect]]+=int(row['holdEffectParam'])
            if effect=='HOLD_EFFECT_EVS_UP_SPEED_DOWN':gain=[v*2 for v in gain]
        if pokerus:gain=[v*2 for v in gain]
        return tuple(gain)


def identity(mon):return (mon['PERSONALITY'],mon['OT_ID'])
def evs(mon):return tuple(mon[key] for key in EV_KEYS)


def check_target(current):
    if len(current)!=6 or any(type(v) is not int or not 0<=v<=255 for v in current) or sum(current)>510:
        raise ValueError('Invalid Generation IV EV totals')
    if any(v>goal for v,goal in zip(current,TARGET)):
        raise ValueError(f'Existing EVs conflict with the target {TARGET}: {current}; correct them through normal gameplay first')


class StaryuRules:
    allowed_species=frozenset({120,121})
    def __init__(self,stage,data=None):
        if stage not in STAGES:raise ValueError('Stage must be speed, spatk, spatk-night or hp')
        self.stage=stage;self.spec=STAGES[stage];self.data=data or GameData()
        self.key=self.spec['key'];self.index=EV_KEYS.index(self.key);self.goal=self.spec['goal']

    def expected(self,mon,enemy):
        current=evs(mon);check_target(current)
        zero=(0,)*6
        if enemy not in self.spec['species']:return zero
        gain=self.data.gains(enemy,mon['HELD_ITEM'],mon['POKERUS'])
        if not gain[self.index] or any(v for i,v in enumerate(gain) if i!=self.index):return zero
        # Deliberately reject overflow rather than rely on engine caps, which
        # would allow 253..255 or truncate a mixed yield at the total cap.
        if sum(current)+sum(gain)>510 or any(a+b>255 or a+b>goal for a,b,goal in zip(current,gain,TARGET)):
            return zero
        return gain

    def environment(self,map_id,surf,wild_time):
        return map_id in self.spec['maps'] and surf==self.spec['surf'] and wild_time in self.spec['times']


def verify_battle(pending,after):
    """Return True only for a source-observed KO and exactly verified EV award.

    A stopped session may miss Battle_Exit; an already-observed native EV-award
    call plus an exact field delta still proves its KO/award. With no award and
    no delta it is cancelled, never counted as a win.
    """
    before=tuple(pending['before']);after=tuple(after);check_target(after)
    delta=tuple(b-a for a,b in zip(before,after))
    expected=tuple(pending['expected']);outcome=pending.get('outcome')
    if any(delta):
        if not pending['approved'] or delta!=expected:
            raise ValueError(f'Unintended EV change: expected {expected}, observed {delta}')
        if not pending.get('participated') or not pending.get('award_seen') or outcome not in (None,1):
            raise ValueError('EV delta lacks matching participation/KO evidence or has an unexpected outcome')
        return True
    if pending.get('award_seen') or (pending['approved'] and outcome==1):
        raise ValueError('KO/award was observed but the expected EV gain was not committed')
    if outcome not in (None,5,6):raise ValueError(f'Unexpected battle outcome {outcome}; inspect game')
    return False
