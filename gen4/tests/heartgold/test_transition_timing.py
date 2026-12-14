"""Exercise host timing and the original brightness update/cleanup lifecycle."""
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2] / 'heartgold'
sys.path.insert(0, str(ROOT / 'compiler'))
from native_sources import adapt


class TransitionTiming(unittest.TestCase):
    def test_original_brightness_lifecycle(self):
        game = ROOT.parents[1] / 'upstream/pokeheartgold'
        original = (game / 'src/screen_fade.c').read_text()
        native = adapt('src/screen_fade.c', original, game)
        self.assertEqual(native.count('HG_TransitionTiming(type, &steps, &framesPerStep);'), 1)
        with self.assertRaisesRegex(ValueError, 'source drift'):
            adapt('src/screen_fade.c', original + '\n', game)
        effects = (game / 'src/screen_fade_effects.c').read_text()
        funcs = '\n'.join(re.search(r'static BOOL ' + name + r'\([^;]*?\) \{.*?\n\}', effects, re.S).group(0)
                          for name in ('BrightnessTransition_Step', 'BrightnessTransition_Run'))
        struct = re.search(r'typedef struct BrightnessTransition \{.*?\} BrightnessTransition;', effects, re.S).group(0)
        code = r'''
#include <assert.h>
#include <stdlib.h>
#include "POLICY"
typedef int BOOL;
enum { FALSE, TRUE };
enum { SCREEN_FADE_STATE_RUN=1, SCREEN_FADE_STATE_CLEANUP, SCREEN_FADE_STATE_DONE };
typedef struct { int state; void *effect; } ScreenFade;
static int lastBrightness, frees;
static void SetMasterBrightness(int screen, int value) { assert(screen==0); lastBrightness=value; }
static void Heap_Free(void *p) { ++frees; free(p); }
STRUCT
FUNCTIONS
int main(void) {
    const char *settings[]={NULL,"0","1","invalid","10"};
    for(unsigned s=0;s<5;++s) {
        if(settings[s]) setenv("HEARTGOLD_FAST_TRANSITIONS",settings[s],1); else unsetenv("HEARTGOLD_FAST_TRANSITIONS");
        int steps=6, period=2;
        HG_TransitionTiming(0,&steps,&period);
        assert(steps==(s==2?4:6)); assert(period==(s==2?1:2));
        for(int direction=0;direction<2;++direction) {
            int start=direction?16:0, end=direction?0:16;
            BrightnessTransition *t=calloc(1,sizeof(*t));
            *t=(BrightnessTransition){steps,period,0,start*128,end*128,((end-start)*128)/steps,0};
            ScreenFade fade={SCREEN_FADE_STATE_RUN,t};
            int calls=0, before=frees;
            while(!BrightnessTransition_Run(&fade)) { assert(++calls<100); }
            assert(calls==steps*period);
            assert(lastBrightness==end && frees==before+1 && !fade.effect);
            assert(fade.state==SCREEN_FADE_STATE_DONE);
            assert(BrightnessTransition_Run(&fade)); assert(frees==before+1);
        }
    }
    setenv("HEARTGOLD_FAST_TRANSITIONS","1",1);
    for(unsigned type=0;type<=43;++type) {
        int steps=6,period=3; HG_TransitionTiming(type,&steps,&period);
        if(type==43) { assert(steps==6 && period==3); }
        else if(type==40 || type==41) {
            assert(steps==4 && period==1);
            int rectangleSteps=(steps*0xB33)/4096;
            assert(rectangleSteps==2 && steps-rectangleSteps==2);
        } else { assert(steps==4 && period==1); }
    }
    for(int original=1;original<=4;++original) {
        int steps=original,period=1; HG_TransitionTiming(0,&steps,&period);
        assert(steps==original && period==1);
    }
    int bad=0,period=2; HG_TransitionTiming(0,&bad,&period); assert(bad==0 && period==2);
}
'''.replace('POLICY', str(ROOT / 'os/transition_policy.h')).replace('STRUCT', struct).replace('FUNCTIONS', funcs)
        with tempfile.TemporaryDirectory(prefix='hg-transition-') as temp:
            source=Path(temp)/'test.c'; source.write_text(code)
            binary=Path(temp)/'test'
            subprocess.run(['xcrun','clang','-std=c11','-O2','-fsanitize=address,undefined',str(source),'-o',str(binary)],check=True)
            subprocess.run([str(binary)],check=True)


if __name__ == '__main__':
    unittest.main()
