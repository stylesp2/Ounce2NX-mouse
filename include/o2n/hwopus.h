#pragma once

/*
 * nn::codec's hardware Opus decoder with a manager, as Switch 2 SDKs have it:
 * packets are queued on a decoder, a manager call runs what is queued, and the
 * samples are fetched later. The SDK does this with a service interface that a
 * Switch 1's hwopus does not have (command 100), so the SDK's functions are
 * replaced here. Decoding is not done yet: every packet gives silence of its
 * decoder's frame length.
 *
 * All state is in the work buffer the game gives the manager.
 */

#include <stddef.h>
#include <stdint.h>

#define O2N_HWOPUS_CREATE_EVENT                                                                    \
    "_ZN2nn2os17CreateSystemEventEPNS0_15SystemEventTypeENS0_14EventClearModeEb"
#define O2N_HWOPUS_SIGNAL_EVENT "_ZN2nn2os17SignalSystemEventEPNS0_15SystemEventTypeE"

/* The SDK functions used here; 0 when the game's SDK lacks one. Boot. */
typedef struct {
    uint64_t create_event;
    uint64_t signal_event;
} O2nHwopusSdk;
void o2n_hwopus_set_sdk(const O2nHwopusSdk *sdk);

/* The SDK's two public types, of these sizes. */
typedef struct {
    void *impl;
    void *work;
    size_t work_size;
} O2nHwopusManager;

typedef struct {
    void *inst;
    O2nHwopusManager *mgr;
    uint64_t zero;
    int32_t rate, channels;
    int64_t time_us;
    uint64_t flags;
} O2nHwopusDecoder;

/* Durations are nn::TimeSpan: nanoseconds, by value. Results: 0 is success. */
size_t o2n_hwopus_work_size(int rate, int channels, int64_t frame_ns, int decoders, int buffers);
uint32_t o2n_hwopus_manager_init(O2nHwopusManager *m, void *event, int rate, int channels,
                                 int64_t frame_ns, int decoders, int buffers, void *work,
                                 size_t size);
void o2n_hwopus_manager_final(O2nHwopusManager *m);
void o2n_hwopus_execute(O2nHwopusManager *m);
int o2n_hwopus_free_buffers(const O2nHwopusManager *m);
uint32_t o2n_hwopus_init(O2nHwopusDecoder *d, int rate, int channels, int64_t frame_ns,
                         O2nHwopusManager *m);
void o2n_hwopus_final(O2nHwopusDecoder *d);
void o2n_hwopus_reset(O2nHwopusDecoder *d);
uint32_t o2n_hwopus_enqueue(O2nHwopusDecoder *d, size_t *used, const void *data, size_t size);
uint32_t o2n_hwopus_dequeue(O2nHwopusDecoder *d, int *samples, int16_t *pcm, size_t size);
int o2n_hwopus_waiting(const O2nHwopusDecoder *d);
int o2n_hwopus_executing(const O2nHwopusDecoder *d);
int o2n_hwopus_completed(const O2nHwopusDecoder *d);
