#ifndef HG_LOCAL_PLAZA_JOIN_H
#define HG_LOCAL_PLAZA_JOIN_H
#ifdef __cplusplus
extern "C" {
#endif
/* Poll returns 0 pending, 1 authorized, -1 denied/error. Authorization never
 * substitutes for the original NAS, GameSpy, or Plaza lobby callbacks. */
int HG_LocalPlazaJoinPoll(void);
void HG_LocalPlazaJoinReset(void);
int HG_LocalPlazaJoinIsPending(void);
/* Optional native integration for the general-inquiries counter. */
const char *HG_LocalPlazaCaseSignalMessage(int bank, int message);
#ifdef __cplusplus
}
#endif
#endif
