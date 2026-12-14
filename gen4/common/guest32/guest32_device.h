#ifndef HG_GUEST32_DEVICE_H
#define HG_GUEST32_DEVICE_H

#include <stdint.h>

typedef struct G32_Device {
    void *context;

    uint32_t begin;
    uint32_t end;

    int (*read)(
        void *, uint32_t, uint32_t, uint64_t *
    );

    int (*write)(
        void *, uint32_t, uint32_t, uint64_t
    );

    void *(*span)(
        void *, uint32_t, uint32_t
    );
    /* CPU memory-access safe point for clocked devices and real IRQ delivery. */
    void (*poll)(void *, void *ram);
    /* Optional low CPU ROM aperture, disjoint from allocator-backed RAM.
     * Device callbacks own access semantics; span must not expose ROM as RAM. */
    uint32_t low_end;
} G32_Device;

int g32_bind_device(void *ram, const G32_Device *device);
void g32_unbind_device(void *ram);

#endif
