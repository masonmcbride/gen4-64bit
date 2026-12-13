#ifndef PLATINUM_ARM7_WM_ACK_H
#define PLATINUM_ARM7_WM_ACK_H

/* The ARM9 FIFO receiver requests the acknowledgement. The ARM7 owner
   consumes it at a guest execution safe point. */
void WMi_PortAcknowledge(void);
int HG_Arm7ConsumeWmAcknowledgement(void *arena);

#endif
