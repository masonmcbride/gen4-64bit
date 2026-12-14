/* Host preference: keep fade state machines and cleanup, shorten visual steps. */
#ifndef HG_TRANSITION_POLICY_H
#define HG_TRANSITION_POLICY_H
#include <stdlib.h>
#include <string.h>
static inline void HG_TransitionTiming(unsigned type, int *steps, int *framesPerStep)
{
    const char *fast = getenv("HEARTGOLD_FAST_TRANSITIONS");
    if (fast && strcmp(fast, "1") == 0 && type <= 42 && *steps > 0 && *framesPerStep > 0) {
        /* Keep a short ramp instead of a one-frame flash. Do not lengthen
         * effects that already request fewer steps. Compound effects 40/41
         * retain both phases for valid original durations (at least two). */
        if (*steps > 4) *steps = 4;
        *framesPerStep = 1;
    }
}
#endif
