#pragma once

/*
 * nn::audio's output streams (nn::audio::OpenOutputStream and its calls),
 * which the Switch 2 SDK mixes in the game's process with services a Switch 1
 * lacks. Here each stream plays through the SDK's own nn::audio::AudioOut,
 * whose service a Switch 1 has (ipc.c hands audout:u out).
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* The SDK functions used here, by name; 0 when the game's SDK lacks one. Boot. */
#define O2N_AS_SYMS(X)                                                                             \
    X(open, "_ZN2nn5audio19OpenDefaultAudioOutEPNS0_8AudioOutERKNS0_17AudioOutParameterE")         \
    X(open_event, "_ZN2nn5audio19OpenDefaultAudioOutEPNS0_8AudioOutEPNS_2os11SystemEventERKNS0_"   \
                  "17AudioOutParameterE")                                                          \
    X(close, "_ZN2nn5audio13CloseAudioOutEPNS0_8AudioOutE")                                        \
    X(start, "_ZN2nn5audio13StartAudioOutEPNS0_8AudioOutE")                                        \
    X(stop, "_ZN2nn5audio12StopAudioOutEPNS0_8AudioOutE")                                          \
    X(append, "_ZN2nn5audio20AppendAudioOutBufferEPNS0_8AudioOutEPNS0_14AudioOutBufferE")          \
    X(released, "_ZN2nn5audio25GetReleasedAudioOutBufferEPNS0_8AudioOutE")                         \
    X(destroy_event, "_ZN2nn2os18DestroySystemEventEPNS0_15SystemEventTypeE")
typedef struct {
#define O2N_AS_FIELD(f, n) uint64_t f;
    O2N_AS_SYMS(O2N_AS_FIELD)
#undef O2N_AS_FIELD
} O2nAsSdk;
void o2n_as_set_sdk(const O2nAsSdk *sdk);

/* nn::audio::StreamFormat: a sample format (2 int16, 5 float), the channels
   and the rate; samples are interleaved. */
typedef struct {
    uint32_t format, channels, rate;
} O2nAsFormat;
typedef struct {
    int64_t v[3];
} O2nAsStats;

/* Hook targets. type: the game's OutputStreamType, whose first word points to
   the stream. The gain is a float, so these keep FP registers. */
uint32_t o2n_as_open_event(void **type, void *event, void *work, size_t size, const char *name,
                           const O2nAsFormat *format, int buffer_frames, int notify_frames);
uint32_t o2n_as_open(void **type, void *work, size_t size, const char *name,
                     const O2nAsFormat *format, int buffer_frames);
void o2n_as_close(void **type);
void o2n_as_start(void **type);
void o2n_as_stop(void **type);
int o2n_as_state(void *const *type);
int o2n_as_free_frames(void *const *type);
int o2n_as_filled_frames(void *const *type);
int o2n_as_capacity(void *const *type);
int o2n_as_write(void **type, const void *samples, int frames);
void o2n_as_set_gain(void **type, float gain, int64_t ns);
O2nAsFormat o2n_as_format(void *const *type);
O2nAsStats o2n_as_stats(void **type, bool reset);
int o2n_as_purge(void **type);
