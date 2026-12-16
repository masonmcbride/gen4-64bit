#include <nitro.h>
#include <simulator/sim.h>
#include <simulator/sim_audio.h>

#include <ntr_host.h>
#include <stdatomic.h>
#include "arm7.h"
#include "../audio/native_audio.h"
#include <time.h>

#ifdef SDK_TRACY_ENABLE
#include "tracy/TracyC.h"
#endif

static SIM_queue_t draw, arm7, arm9;
SIM_queue_t *drawQueuePtr, *pxiQueuePtr, *pxi7to9QueuePtr;
extern PXIFifoCallback FifoRecvCallbackTable7[PXI_MAX_FIFO_TAG];
static HG_Semaphore *pxiSemaphore, *pxi7to9Semaphore;

/* Optional original ARM7 hardware execution on the existing PXI owner. */
static int (*hg_arm7_start)(void);
static void (*hg_arm7_poll)(void);
static atomic_bool hg_arm7_ready;
static atomic_bool wm_acknowledged;

void WMi_PortAcknowledge(void)
{
    atomic_store(&wm_acknowledged, 1);
}

int HG_Arm7TakeAcknowledgement(void)
{
    return atomic_exchange(&wm_acknowledged, 0);
}

int HG_Arm7WirelessIsReady(void)
{
    return atomic_load(&hg_arm7_ready);
}

void HG_ConfigureArm7Runtime(int (*start)(void), void (*poll)(void))
{
    hg_arm7_start = start;
    hg_arm7_poll = poll;
}

void SIM_pxiInit(void)
{
    enum { capacity = 2048 };
    static void *storage[3][capacity];
    draw = (SIM_queue_t){.size = capacity, .data = storage[0]};
    arm7 = (SIM_queue_t){.size = capacity, .data = storage[1]};
    arm9 = (SIM_queue_t){.size = capacity, .data = storage[2]};
    drawQueuePtr = &draw;
    pxiQueuePtr = &arm7;
    pxi7to9QueuePtr = &arm9;
    pxiSemaphore = HG_CreateSemaphore(0);
    pxi7to9Semaphore = HG_CreateSemaphore(0);
}

static u32 milliseconds(u32 ticks)
{
    return (u32)((double)(ticks * 32.0f) / SND_TIMER_CLOCK * 1000.0);
}

void *SIM_sndAlarm(void *arg)
{
    WIN_snd_alarm_info *alarm = arg;
    u32 delay = milliseconds(alarm->time);
    u32 period = milliseconds(alarm->period);
    do {
        HG_Delay(delay);
        SNDi_CallAlarmHandler(alarm->alarmNo | (alarm->id << 8));
        delay = period;
    } while (alarm->period && __atomic_load_n(&alarm->isRunning, __ATOMIC_ACQUIRE));
    return NULL;
}

#ifdef _WIN32
static int sound_alarm_thread(void *argument)
{
    SIM_sndAlarm(argument);
    return 0;
}
#endif

static void sound_timers(const SNDCommand *command, BOOL start)
{
    for (unsigned i = 0; i < 16; ++i) {
        if (!(command->arg[0] & (1u << i))) continue;
        if (start) SND_StartChannel7(i);
        else SND_StopChannel7(i, command->arg[3]);
    }
    HG_SoundSetCaptureRunning(command->arg[1], start);
    for (unsigned i = 0; i < 32; ++i) {
        if (!(command->arg[2] & (1u << i))) continue;
        WIN_snd_alarm_info *alarm = &win_snd_alarms[i];
        if (__atomic_exchange_n(&alarm->isRunning, 0, __ATOMIC_ACQ_REL))
#ifdef _WIN32
            HG_WaitThread(alarm->thread, NULL);
#else
            pthread_join(alarm->thread, NULL);
#endif
        if (start) {
            __atomic_store_n(&alarm->isRunning, 1, __ATOMIC_RELEASE);
#ifdef _WIN32
            alarm->thread = HG_CreateThread(sound_alarm_thread, "sound alarm", alarm);
            if (!alarm->thread) abort();
#else
            if (pthread_create(&alarm->thread, NULL, SIM_sndAlarm, alarm)) abort();
#endif
        }
    }
}

static void sound_commands(const SNDCommand *command)
{
    if (!command) return;
    HG_SoundLock();
    for (; command; command = command->next) {
        switch (command->id) {
        case SND_COMMAND_START_TIMER:
        case SND_COMMAND_STOP_TIMER:
            sound_timers(command, command->id == SND_COMMAND_START_TIMER);
            break;
        case SND_COMMAND_SETUP_ALARM: {
            if (command->arg[0] >= 32) abort();
            WIN_snd_alarm_info *alarm = &win_snd_alarms[command->arg[0]];
            alarm->alarmNo = command->arg[0];
            alarm->time = command->arg[1];
            alarm->period = command->arg[2];
            alarm->id = command->arg[3];
            break;
        }
        default:
            HG_SoundCommand(command);
            break;
        }
    }
    if (win_SNDi_SharedWork) ++win_SNDi_SharedWork->finishCommandTag;
    HG_SoundUnlock();
}

static void receive_arm7(PXIFifoTag tag, uPtr word, BOOL error)
{
    switch (tag) {
    case PXI_FIFO_TAG_SOUND:
        sound_commands((SNDCommand *)word);
        break;
    case PXI_FIFO_TAG_OS:
        if (((u32)word >> 8) == 0x10) OS_Printf("Reset command received.\n");
        break;
    case PXI_FIFO_TAG_WM:
    case PXI_FIFO_TAG_NVRAM:
    case PXI_FIFO_TAG_WVR: {
        PXIFifoCallback receive = FifoRecvCallbackTable7[tag];
        if (receive) receive(tag, word, error);
        break;
    }
    default:
        break;
    }
}

static void drain(SIM_queue_t *queue, PXIFifoCallback receive)
{
    WIN_PXIFifoMessage *message;
    while ((message = SIM_queue_read(queue))) {
        PXIFifoCallback callback = receive ? receive : PXI_WIN_GetCallback(message->e.tag);
        if (callback) callback(message->e.tag, message->e.data, message->e.err);
        free(message);
    }
}

void SIM_procPXI(void) { drain(pxiQueuePtr, receive_arm7); }
void SIM_procPXI7to9(void) { drain(pxi7to9QueuePtr, NULL); }
void SIM_PostPxiThread(void) { HG_SemPost(pxiSemaphore); }
void SIM_PostPxi7to9Thread(void) { HG_SemPost(pxi7to9Semaphore); }

static int run_queue(HG_Semaphore *semaphore, void (*process)(void), void (*poll)(void))
{
    for (;;) {
        if (poll) {
            HG_SemWaitTimeout(semaphore, 1);
            poll();
        } else {
            HG_SemWait(semaphore);
        }
#ifdef SDK_TRACY_ENABLE
        TracyCZone(ctx, 1);
#endif
        process();
#ifdef SDK_TRACY_ENABLE
        TracyCZoneEnd(ctx);
#endif
    }
}

int SIM_procPxiThread(void *arg)
{
    if (hg_arm7_start) {
        if (hg_arm7_start() != 1) {
            fputs("Original ARM7 wireless initialization failed\n", stderr);
            abort();
        }
        atomic_store(&hg_arm7_ready, 1);
    }
    return run_queue(pxiSemaphore, SIM_procPXI, hg_arm7_poll);
}

int SIM_procPxi7to9Thread(void *arg)
{
    return run_queue(pxi7to9Semaphore, SIM_procPXI7to9, NULL);
}

#ifndef _WIN32
/* The wireless ARM7 uses the same clock for scanlines, hardware timers and frames.
 * The guest OS owns IRQ dispatch and thread selection. */
static uint64_t clock_ns(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}

static uint64_t timer_count(const HG_Arm7Timer *timer)
{
    static const unsigned prescale[] = {1, 64, 256, 1024};
    if (!(timer->control & 0x80)) return timer->count;
    uint64_t ticks = (clock_ns() - timer->epoch) * 33513982 / 1000000000;
    return timer->count + ticks / prescale[timer->control & 3];
}

uint32_t HG_Arm7Pending(HG_Arm7Bus *bus)
{
    if (bus->station_loaded) {
        uint64_t us = (clock_ns() - bus->epoch) / 1000;
        HG_StationTick(&bus->station, &bus->radio, us);
        HG_RadioFrame frame;
        while (HG_RadioReceive(&bus->radio, &frame)) {
            bus->mac.timestamp_us = us;
            HG_WifiMacReceive(&bus->mac, &frame);
        }
        if (HG_WifiMacIRQPending(&bus->mac)) bus->io[0x214 / 4] |= 1u << 24;
    }
    for (unsigned i = 0; i < 4; ++i) {
        HG_Arm7Timer *timer = &bus->timer[i];
        if ((timer->control & 0xc0) != 0xc0) continue;
        uint64_t overflows = timer_count(timer) >> 16;
        if (overflows > timer->delivered) {
            timer->delivered = overflows;
            bus->io[0x214 / 4] |= 1u << (3 + i);
        }
    }
    return (bus->io[0x208 / 4] & 1) ? bus->io[0x214 / 4] & bus->io[0x210 / 4] : 0;
}

static void *arm7_span(void *context, uint32_t address, uint32_t size)
{
    HG_Arm7Bus *bus = context;
    uint64_t end = (uint64_t)address + size;
    if (address >= 0x037f8000 && end <= 0x03810000) return bus->wram + (address - 0x037f8000);
    if (address >= 0x06000000 && end <= 0x06020000) return bus->ext + (address - 0x06000000);
    return bus->wifi.span(bus->wifi.context, address, size);
}

static int arm7_transfer(HG_Arm7Bus *bus, uint32_t address, uint32_t width, uint64_t *value, bool write)
{
    if (!width || width > sizeof(*value)) return 0;
    if (bus->poll) bus->poll(bus, bus->ram);
    /* ARM7 BIOS writes are ignored. Reads require BIOS protection semantics. */
    if (write && (uint64_t)address + width <= 0x4000) return 1;
    void *memory = arm7_span(bus, address, width);
    if (memory) {
        if (write) memcpy(memory, value, width);
        else {
            *value = 0;
            memcpy(value, memory, width);
        }
        return 1;
    }
    if (address >= HG_WIFI_REG_BASE && address < bus->wifi.end && width == 2) {
        if (write) return bus->wifi.write(bus->wifi.context, address, width, *value);
        bus->mac.timestamp_us = (clock_ns() - bus->epoch) / 1000;
        if (address == HG_WIFI_REG_BASE + 0x044) {
            *value = (uint16_t)clock_ns();
            return 1;
        }
        return bus->wifi.read(bus->wifi.context, address, width, value);
    }
    if (address >= 0x04000100 && address < 0x04000110 && width == 2) {
        HG_Arm7Timer *timer = &bus->timer[(address - 0x04000100) / 4];
        if (write) {
            if (address & 2) timer->control = *value;
            else timer->count = *value;
            timer->epoch = clock_ns();
            timer->delivered = 0;
        } else *value = (address & 2) ? timer->control : (uint16_t)timer_count(timer);
        return 1;
    }
    if (width <= 4 && address >= 0x04000204 && (uint64_t)address + width <= 0x04000218) {
        uint8_t *reg = (uint8_t *)bus->io + (address - 0x04000000);
        if (!write) {
            *value = 0;
            memcpy(value, reg, width);
        } else if (address == 0x04000214 && width == 4) bus->io[0x214 / 4] &= ~(uint32_t)*value;
        else memcpy(reg, value, width);
        return 1;
    }
    if (width == 2 && (address == 0x04000304 || address == 0x04000004)) {
        uint32_t *reg = &bus->io[(address - 0x04000000) / 4];
        if (write) *reg = *value;
        else *value = *reg;
        return 1;
    }
    if (!write && address == 0x04000006 && width == 2) {
        *value = ((clock_ns() - bus->epoch) / 1000 * 263 / 16743) % 263;
        return 1;
    }
    if (write) fprintf(stderr, "ARM7 unsupported write 0x%08x width=%u value=0x%llx\n",
                       address, width, (unsigned long long)*value);
    else fprintf(stderr, "ARM7 unsupported read 0x%08x width=%u\n", address, width);
    return 0;
}

static int arm7_read(void *context, uint32_t address, uint32_t width, uint64_t *value)
{
    return arm7_transfer(context, address, width, value, false);
}

static int arm7_write(void *context, uint32_t address, uint32_t width, uint64_t value)
{
    return arm7_transfer(context, address, width, &value, true);
}

G32_Device HG_Arm7Device(HG_Arm7Bus *bus, void *ram, const uint16_t *masks, void (*poll)(void *, void *))
{
    bus->ram = ram;
    bus->poll = poll;
    bus->epoch = clock_ns();
    if (!HG_RadioInit(&bus->radio)) return (G32_Device){0};
    HG_WifiMacReset(&bus->mac);
    bus->mac.radio = &bus->radio;
    bus->mac.masks = masks;
    bus->wifi = HG_WifiGuest32Device(&bus->mac);
    return (G32_Device){.context = bus, .begin = 0x037f8000, .end = 0x06020000, .low_end = 0x4000,
                        .read = arm7_read, .write = arm7_write, .span = arm7_span, .poll = poll};
}
#endif
