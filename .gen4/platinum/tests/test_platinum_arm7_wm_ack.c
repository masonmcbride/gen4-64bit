#include "guest32/guest32.h"
#include "guest32/guest32_device.h"
#include "wireless/arm7/wm_ack.h"
#include <assert.h>
#include <stdint.h>
#include <string.h>

static const uint32_t wmWork = 0x060188a0;
static const uint32_t callbackFlag = 0x027fff96;
static const uint32_t callbackAddress = 0x02000200;
static const uint32_t workBuffer = 0x02000100;
static unsigned sends, waits, locks;
static unsigned mailbox;
static uint8_t ext[0x2000];

extern uint32_t platinum_arm7_WMSP_GetBuffer4Callback2Wm9(void *arena);
extern void platinum_arm7_WMSP_ReturnResult2Wm9(void *arena, uint32_t callback);

static void *ExtSpan(void *context, uint32_t address, uint32_t size)
{
    (void)context;
    if (address < wmWork || (uint64_t)address + size > wmWork + sizeof(ext)) return NULL;
    return &ext[address - wmWork];
}

static int ReadExt(void *context, uint32_t address, uint32_t size, uint64_t *value)
{
    void *span = ExtSpan(context, address, size);
    if (!span || size > sizeof(*value)) return 0;
    *value = 0;
    memcpy(value, span, size);
    return 1;
}

static int WriteExt(void *context, uint32_t address, uint32_t size, uint64_t value)
{
    void *span = ExtSpan(context, address, size);
    if (!span || size > sizeof(value)) return 0;
    memcpy(span, &value, size);
    return 1;
}

void platinum_arm7_OS_LockMutex(void *arena, uint32_t mutex)
{
    (void)arena;
    assert(mutex == wmWork + 5416 && locks == 0);
    locks++;
}

void platinum_arm7_OS_UnlockMutex(void *arena, uint32_t mutex)
{
    (void)arena;
    assert(mutex == wmWork + 5416 && locks == 1);
    locks--;
}

int platinum_arm7_PXI_SendWordByFifo(void *arena, uint32_t tag, uint32_t data, uint32_t error)
{
    (void)arena;
    assert(tag == 10 && error == 0 && locks == 1 && data == callbackAddress);
    if (++sends == 1) return -1;
    mailbox = data;
    return 0;
}

void platinum_arm7_SVC_WaitByLoop(void *arena, uint32_t delay)
{
    assert(delay == 256);
    waits++;
    (void)HG_Arm7ConsumeWmAcknowledgement(arena);
}

int main(void)
{
    void *arena = g32_create_ds(G32_MAIN_RAM_BASE + 4096);
    G32_Device device = {.context = ext, .begin = wmWork, .end = wmWork + sizeof(ext), .span = ExtSpan,
                         .read = ReadExt, .write = WriteExt};
    assert(g32_bind_device(arena, &device));
    g32_write_bits(arena, callbackFlag, 2, 4, 0);
    g32_write_bits(arena, wmWork + 5452, 4, workBuffer, 0);
    g32_write_bits(arena, workBuffer + 8, 4, callbackAddress, 0);

    uint32_t result = platinum_arm7_WMSP_GetBuffer4Callback2Wm9(arena);
    assert(result == callbackAddress && locks == 1);
    assert(g32_read_bits(arena, callbackFlag, 2, 0) == 5);
    platinum_arm7_WMSP_ReturnResult2Wm9(arena, result);
    assert(mailbox == callbackAddress && sends == 2 && waits == 1 && locks == 0);

    WMi_PortAcknowledge();
    assert(g32_read_bits(arena, callbackFlag, 2, 0) == 5);
    result = platinum_arm7_WMSP_GetBuffer4Callback2Wm9(arena);
    assert(result == callbackAddress && waits == 2 && locks == 1);
    assert(g32_read_bits(arena, callbackFlag, 2, 0) == 5);
    platinum_arm7_WMSP_ReturnResult2Wm9(arena, result);
    WMi_PortAcknowledge();
    assert(HG_Arm7ConsumeWmAcknowledgement(arena) == 1);
    assert(HG_Arm7ConsumeWmAcknowledgement(arena) == 0);
    assert(g32_read_bits(arena, callbackFlag, 2, 0) == 4);
    g32_unbind_device(arena);
    g32_destroy(arena);
}
