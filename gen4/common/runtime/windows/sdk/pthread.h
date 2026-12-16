/* Only the three static SDK locks and the alarm handle use these POSIX names.
 * Keep Windows headers out of the original Nitro headers. */
#pragma once
#include <ntr_host.h>
#include <stdlib.h>

typedef HG_Thread *pthread_t;
typedef HG_Mutex *pthread_mutex_t;
#define PTHREAD_MUTEX_INITIALIZER NULL

static inline int pthread_mutex_lock(pthread_mutex_t *slot)
{
    HG_Mutex *lock = __atomic_load_n(slot, __ATOMIC_ACQUIRE);
    if (!lock) {
        HG_Mutex *created = HG_CreateMutex();
        if (!created) abort();
        if (__atomic_compare_exchange_n(slot, &lock, created, 0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
            lock = created;
        else
            HG_DestroyMutex(created);
    }
    return HG_LockMutex(lock);
}

static inline int pthread_mutex_unlock(pthread_mutex_t *slot)
{
    return HG_UnlockMutex(__atomic_load_n(slot, __ATOMIC_ACQUIRE));
}
