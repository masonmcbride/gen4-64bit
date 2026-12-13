#include <nitro.h>
#include <nitro/wm/wm_internal.h>
#include <assert.h>
#include <stddef.h>
#include <stdint.h>

_Static_assert(sizeof(WMDataSet) == 512 && offsetof(WMDataSet, data) == 4, "DS MP data set");
_Static_assert(offsetof(WMDataSharingInfo, dataLength) == 0x810, "DS data-length offset");

static WmStatus status;
static WmSystemWork work = {.status = &status};

static void CheckChild(void)
{
    status.state = WM_STATE_MP_CHILD;
    work.aid = 2;
    WMDataSharingInfo info;
    const u16 port = 3;
    assert(WM_StartDataSharing(&info, port, 1, 4, TRUE) == WM_ERRCODE_SUCCESS);
    assert(info.aidBitmap == 5 && info.stationNumber == 2 && info.dataSetLength == 12);
    assert(work.portCallbacks[port] && work.portCallbackArgs[port] == &info);
    assert((uintptr_t)work.portCallbackArgs[port] > UINT32_MAX);

    WMDataSet packet = {.aidBitmap = 1, .receivedBitmap = 1, .data = {10, 11, 20, 21}};
    WmPortEvent event = {.state = WM_EVENT_PORT_RECEIVE, .port = port,
                         .data = &packet, .arg = &info, .length = 12, .seqNo = 42};
    work.portCallbacks[port](&event);
    assert(info.writeIndex == 0);

    packet.aidBitmap = 5;
    packet.receivedBitmap = 5;
    work.portCallbacks[port](&event);
    assert(info.writeIndex == 1 && info.seqNum[0] == 21);
    u16 *parent = WM_GetSharedDataAddress(&info, &info.ds[0], 0);
    u16 *child = WM_GetSharedDataAddress(&info, &info.ds[0], 2);
    assert(parent && child == parent + 2 && parent[0] == 10 && child[1] == 21);
    assert(!WM_GetSharedDataAddress(&info, &info.ds[0], 1));
    info.ds[0].receivedBitmap = 1;
    assert(!WM_GetSharedDataAddress(&info, &info.ds[0], 2));

    assert(WM_EndDataSharing(&info) == WM_ERRCODE_SUCCESS);
    assert(!work.portCallbacks[port] && !work.portCallbackArgs[port]);
    assert(WM_EndDataSharing(&info) == WM_ERRCODE_ILLEGAL_STATE);
}

static void CheckParentWithoutChildren(void)
{
    status.state = WM_STATE_MP_PARENT;
    work.aid = 0;
    WMDataSharingInfo info;
    const u16 port = 1;
    assert(WM_StartDataSharing(&info, port, 3, 256, FALSE) == WM_ERRCODE_INVALID_PARAM);
    assert(info.aidBitmap == 0);
    assert(WM_StartDataSharing(&info, port, 1, 4, FALSE) == WM_ERRCODE_SUCCESS);
    assert(info.seqNum[0] == 0xffff && info.sendIndex == 1);
    assert(info.stationNumber == 1 && info.writeIndex == 1);
    WMDataSet received;
    u16 local[] = {42, 43};
    assert(WM_StepDataSharing(&info, local, &received) == WM_ERRCODE_SUCCESS);
    assert(WM_StepDataSharing(&info, local, &received) == WM_ERRCODE_SUCCESS);
    u16 *shared = WM_GetSharedDataAddress(&info, &received, 0);
    assert(shared && shared[0] == 42 && shared[1] == 43);
    assert(WM_EndDataSharing(&info) == WM_ERRCODE_SUCCESS);
}

int main(void)
{
    gWmWork.sys = &work;
    gWmWork.initialized = TRUE;
    CheckChild();
    CheckParentWithoutChildren();
}
