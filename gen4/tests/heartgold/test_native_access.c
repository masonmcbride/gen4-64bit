/* State-machine regression with explicit HTTP-test spies. No spy is linked
 * into the game; real TCP/UDP transport is tested by native_network. */
#include "native_access.h"
#include <nitro.h>
#include <dwc/auth_internal.h>
#include <nitrowifi/socl_internal.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#define CHECK(e) do { if (!(e)) { fprintf(stderr, "FAIL native access line %d: %s\n", __LINE__, #e); abort(); } } while (0)
#ifndef assert
#define assert(e) CHECK(e)
#endif

NetCheckState gDwcNetCheckState;
static NetCheckWork work;
static int started, route, checkState, checkError, starts, aborts, destroys;
static int joinAuthorization=1, busy;
int HG_LocalPlazaJoinPoll(void) { return joinAuthorization; }
void HG_LocalPlazaJoinReset(void) {}
int HG_NetIsStarted(void) { return started; }
uint32_t HG_NetHostAddress(void) { return route; }
static void *allocate(uintptr_t name, uint32_t size) { return malloc(size); }
static void release(uintptr_t name, void *p, uint32_t size) { free(p); }
int DWCi_NetCheck_Start(NetCheckCallbacks *callbacks) {
    assert(callbacks->alloc == allocate && callbacks->free == release);
    if (busy) {
        assert(gDwcNetCheckState.work == &work);
        return 4;
    }
    assert(!gDwcNetCheckState.work);
    assert(!gDwcNetCheckState.http);
    gDwcNetCheckState.work = &work;
    starts++; return 0;
}
int DWCi_NetCheck_GetState(void) { return checkState; }
int DWCi_NetCheck_GetError(void) { return checkError; }
void DWCi_NetCheck_Abort(void) { aborts++; }
void DWCi_NetCheck_Destroy(void) { gDwcNetCheckState.work = NULL; destroys++; }
int main(void) {
    /* The original ABI stores addrList at offset 12; the native SDK type
     * places it after two full pointers. Read the actual type and wire bytes. */
    uint32_t address = 0x04030201;
    char *addresses[] = {(char *)&address, NULL};
    SocHostEnt host = {"test.invalid", NULL, 2, 4, addresses};
    assert(HG_NativeSocHostAddress(&host) == address);
    assert(!HG_NativeACCreate(allocate, release));
    started = 1;
    assert(HG_NativeACCreate(allocate, release));
    assert(HG_NativeACProcess() < 0 && HG_NativeACStatus() < 0 && starts == 0);
    assert(HG_NativeACDestroy());
    route = 1;
    assert(HG_NativeACCreate(allocate, release));
    assert(!HG_NativeACCreate(allocate, release));
    assert(!HG_NativeACProcess() && starts == 1);
    assert(HG_NativeACStatus() != 5 && HG_NativeACPhase() != 9);
    assert(!HG_NativeACProcess());
    checkState = 5; checkError = -52000;
    assert(HG_NativeACProcess() == -1 && HG_NativeACStatus() == -52000);
    assert(HG_NativeACPhase() != 9);
    assert(HG_NativeACDestroy() && destroys == 1 && aborts == 0);
    checkState = 0;
    assert(HG_NativeACCreate(allocate, release));
    assert(!HG_NativeACProcess());
    checkState = 11; checkError = 0;
    assert(HG_NativeACProcess() == 1 && HG_NativeACStatus() == 5);
    assert(HG_NativeACPhase() == 9);
    route = 0;
    assert(HG_NativeACPhase() != 9);
    assert(HG_NativeACDestroy() && destroys == 2);
    route = 1; checkState = 0;
    assert(HG_NativeACCreate(allocate, release));
    assert(!HG_NativeACProcess());
    assert(HG_NativeACDestroy() && aborts == 1 && destroys == 3);
    assert(!HG_NativeACIsActive());
    int previousStarts=starts;
    joinAuthorization=0;
    assert(HG_NativeACCreate(allocate, release));
    assert(!HG_NativeACProcess() && starts==previousStarts && HG_NativeACStatus()!=5);
    joinAuthorization=-1;
    assert(HG_NativeACProcess()<0 && starts==previousStarts && HG_NativeACStatus()<0);
    assert(HG_NativeACDestroy());
    joinAuthorization=0;
    assert(HG_NativeACCreate(allocate, release));
    assert(!HG_NativeACProcess() && starts==previousStarts);
    joinAuthorization=1;
    assert(!HG_NativeACProcess() && starts==previousStarts+1);
    assert(HG_NativeACStatus()!=5); // JWT authorization is not network/lobby success.
    assert(HG_NativeACDestroy());
    /* Another user of the SDK may already own the connection test. */
    int releases = destroys;
    busy = 1;
    gDwcNetCheckState.work = &work;
    assert(HG_NativeACCreate(allocate, release));
    assert(HG_NativeACProcess() == -1);
    assert(HG_NativeACDestroy() && destroys == releases && gDwcNetCheckState.work == &work);
    gDwcNetCheckState.work = NULL;
    busy = 0;
    assert(HG_NativeACCreate(allocate, release) && !HG_NativeACProcess());
    NetCheckWork replacement;
    gDwcNetCheckState.work = &replacement;
    assert(HG_NativeACProcess() == -1 && HG_NativeACPhase() != 9);
    assert(HG_NativeACDestroy() && destroys == releases && gDwcNetCheckState.work == &replacement);
    gDwcNetCheckState.work = NULL;
    puts("PASS native host attachment: route alone cannot report connected; HTTP success, failure, cancellation and disconnect");
    return 0;
}
