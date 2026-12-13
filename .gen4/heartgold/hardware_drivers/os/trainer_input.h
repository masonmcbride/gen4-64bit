#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Debugger commands configure the controller once; the normal input poll
 * replays buttons without a debugger stop. Never writes game/save data. */
int HG_TrainerConfigure(const char *path);
int HG_TrainerSetMode(int mode); /* 0 stop, 1 field, 2 battle */
int HG_TrainerPhase(void);      /* 0 stopped, 1 tree, 2 battle, 3 out, 4 nurse, 5 back */
const char *HG_TrainerStatus(void);
uint16_t HG_TrainerPollInput(uint16_t physical);
#ifdef __cplusplus
}
#endif
