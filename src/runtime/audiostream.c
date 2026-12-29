/*
 * nn::audio's output streams over nn::audio::AudioOut (o2n/audiostream.h).
 *
 * Game threads, with FP registers (app/Makefile): no libnx and no newlib
 * other than memcpy / memset.
 *
 * A write is converted to 16-bit stereo in one of the stream's own buffers,
 * which is queued on the AudioOut. The AudioOut signals the game's event
 * each time a buffer has been played; the game then asks for the free frames
 * and writes that many. The queue holds twice what the game asks for: its
 * threads run late more often here.
 */
#include <arm_neon.h>
#include <string.h>

#include "o2n/audiostream.h"
#include "o2n/log.h"
#include "o2n/spin.h"
#include "o2n/util.h"

#define STREAMS 2
#define SLOTS 24
#define SLOT_BYTES 0x1000u /* an AudioOut buffer: aligned to this and a multiple of it */
#define SLOT_FRAMES ((int)(SLOT_BYTES / 4))
#define RC_NO_DEVICE 0x299u
#define EVENT_STATE_OFF 0x28 /* SystemEventType: 0 while it is not made */
#define PARAM_MAGIC 0xCAFE000000000000ull /* nn::audio::InitializeAudioOutParameter */
#define REPORT_WRITES 6000
#define LAYOUT_BLOCKS 64

enum { CLOSED, OPEN, STARTED };

/* nn::audio::AudioOutBuffer */
typedef struct {
    void *next;
    void *data;
    uint64_t size, used, offset;
} OutBuffer;
_Static_assert(sizeof(OutBuffer) == 0x28, "AudioOutBuffer is 0x28 bytes");

typedef struct {
    uint8_t out[0x200] __attribute__((aligned(16))); /* nn::audio::AudioOut, 0x168 bytes */
    OutBuffer buf[SLOTS];
    uint16_t frames[SLOTS]; /* 0: not queued */
    O2nSpin lock;
    int state;
    bool used;
    O2nAsFormat fmt;
    int capacity, filled, next;
    float gain;
    void *event;
    uint32_t writes, dry, refused;
    bool heard;
    int blocks; /* sampled for the layout line */
    float d1, d2, dn;
} Stream;

typedef uint32_t (*OpenFn)(void *out, const uint64_t *param);
typedef uint32_t (*OpenEventFn)(void *out, void *event, const uint64_t *param);
typedef uint32_t (*OutFn)(void *out);
typedef void (*VoidFn)(void *p);
typedef uint32_t (*AppendFn)(void *out, OutBuffer *b);
typedef OutBuffer *(*ReleasedFn)(void *out);

static O2nAsSdk g_sdk;
static Stream g_st[STREAMS];
static O2nSpin g_lock = O2N_SPIN_INIT;
static uint8_t g_mem[STREAMS][SLOTS][SLOT_BYTES] __attribute__((aligned(0x1000)));

void o2n_as_set_sdk(const O2nAsSdk *sdk)
{
    g_sdk = *sdk;
}

static Stream *of(void *const *type)
{
    return type ? *type : NULL;
}

/* s->lock held: takes back what has been played. */
static void reap(Stream *s)
{
    if (s->state == CLOSED) {
        return;
    }
    for (int n = 0; n < SLOTS; n++) {
        OutBuffer *b = ((ReleasedFn)g_sdk.released)(s->out);
        if (!b) {
            break;
        }
        if (b >= s->buf && b < s->buf + SLOTS) {
            int i = (int)(b - s->buf);
            s->filled -= s->frames[i];
            s->frames[i] = 0;
        }
    }
}

/* s->lock held: how many frames a write may bring now. */
static int room(const Stream *s)
{
    int slots = 0;
    for (int i = 0; i < SLOTS; i++) {
        slots += !s->frames[i];
    }
    int n = s->capacity - s->filled;
    return n < slots * SLOT_FRAMES ? n : slots * SLOT_FRAMES;
}

static uint32_t open_stream(void **type, void *event, const O2nAsFormat *f, int frames, int notify)
{
    if (!type || !f) {
        return RC_NO_DEVICE;
    }
    O2N_INFO("sound: the game opens an output stream: format %u, %u channel(s), %u Hz, buffer %d "
             "frames, notify %d, event %d",
             f->format, f->channels, f->rate, frames, notify, event != NULL);
    if ((f->format != 2 && f->format != 5) ||
        (f->channels != 1 && f->channels != 2 && f->channels != 6) || f->rate != 48000 ||
        frames <= 0 || frames > 0x10000) {
        O2N_ERR("sound: this stream's format is not served: no sound from it");
        return RC_NO_DEVICE;
    }
    const uint64_t *fn = (const uint64_t *)&g_sdk;
    for (size_t i = 0; i < sizeof(g_sdk) / 8; i++) {
        if (!fn[i]) {
            O2N_ERR("sound: the game's SDK lacks AudioOut function %lu: no sound", (unsigned long)i);
            return RC_NO_DEVICE;
        }
    }
    if (event && ((const uint8_t *)event)[EVENT_STATE_OFF]) {
        O2N_ERR("sound: the stream's event is in use already: no sound from it");
        return RC_NO_DEVICE;
    }
    Stream *s = NULL;
    int k = 0;
    o2n_spin_lock(&g_lock);
    for (; k < STREAMS && !s; k++) {
        if (!g_st[k].used) {
            s = &g_st[k];
        }
    }
    if (s) {
        s->used = true;
    }
    o2n_spin_unlock(&g_lock);
    if (!s) {
        O2N_ERR("sound: more than %d output streams at once: no sound from this one", STREAMS);
        return RC_NO_DEVICE;
    }
    memset(s->out, 0, sizeof(s->out));
    memset(s->buf, 0, sizeof(s->buf));
    memset(s->frames, 0, sizeof(s->frames));
    const uint64_t param = PARAM_MAGIC | 2ull << 32 | 48000u;
    uint32_t rc = event ? ((OpenEventFn)g_sdk.open_event)(s->out, event, &param)
                        : ((OpenFn)g_sdk.open)(s->out, &param);
    const uint32_t *o = (const uint32_t *)s->out;
    if (rc) {
        O2N_ERR("sound: OpenDefaultAudioOut failed: 0x%x: no sound", rc);
        o2n_spin_lock(&g_lock);
        s->used = false;
        o2n_spin_unlock(&g_lock);
        return RC_NO_DEVICE;
    }
    O2N_INFO("sound: AudioOut open: %u Hz, %u channel(s), format %u", o[0], o[1], o[2]);
    s->fmt = *f;
    s->capacity = frames * 2;
    if (s->capacity > SLOTS * SLOT_FRAMES) {
        s->capacity = SLOTS * SLOT_FRAMES;
    }
    s->filled = s->next = 0;
    s->gain = 1.0f;
    s->event = event;
    s->writes = s->dry = s->refused = 0;
    s->heard = false;
    s->blocks = 0;
    s->d1 = s->d2 = s->dn = 0;
    s->state = OPEN;
    *type = s;
    return 0;
}

uint32_t o2n_as_open_event(void **type, void *event, void *work, size_t size, const char *name,
                           const O2nAsFormat *format, int buffer_frames, int notify_frames)
{
    (void)work;
    (void)size;
    (void)name;
    return open_stream(type, event, format, buffer_frames, notify_frames);
}

uint32_t o2n_as_open(void **type, void *work, size_t size, const char *name,
                     const O2nAsFormat *format, int buffer_frames)
{
    (void)work;
    (void)size;
    (void)name;
    return open_stream(type, NULL, format, buffer_frames, 0);
}

static void report(const Stream *s, const char *when)
{
    O2N_INFO("sound: %u writes%s: the queue ran dry %u time(s), %u write(s) cut short; %d of %d "
             "frames queued",
             s->writes, when, s->dry, s->refused, s->filled, s->capacity);
}

void o2n_as_start(void **type)
{
    Stream *s = of(type);
    if (!s) {
        return;
    }
    o2n_spin_lock(&s->lock);
    if (s->state == OPEN) {
        uint32_t rc = ((OutFn)g_sdk.start)(s->out);
        if (rc) {
            O2N_ERR("sound: StartAudioOut failed: 0x%x", rc);
        }
        s->state = STARTED;
    }
    o2n_spin_unlock(&s->lock);
}

void o2n_as_stop(void **type)
{
    Stream *s = of(type);
    if (!s) {
        return;
    }
    o2n_spin_lock(&s->lock);
    if (s->state == STARTED) {
        ((VoidFn)g_sdk.stop)(s->out);
        s->state = OPEN;
        reap(s);
    }
    o2n_spin_unlock(&s->lock);
}

/* What is queued and not played is dropped; a stopped stream only. */
int o2n_as_purge(void **type)
{
    Stream *s = of(type);
    if (!s) {
        return 0;
    }
    o2n_spin_lock(&s->lock);
    reap(s);
    int n = 0;
    if (s->state == OPEN) {
        n = s->filled;
        s->filled = 0;
        memset(s->frames, 0, sizeof(s->frames));
    }
    o2n_spin_unlock(&s->lock);
    return n;
}

void o2n_as_close(void **type)
{
    Stream *s = of(type);
    if (!s) {
        return;
    }
    o2n_as_stop(type);
    o2n_spin_lock(&s->lock);
    report(s, " till it closed");
    s->state = CLOSED;
    ((VoidFn)g_sdk.close)(s->out);
    if (s->event) {
        ((VoidFn)g_sdk.destroy_event)(s->event);
        s->event = NULL;
    }
    *type = NULL;
    o2n_spin_unlock(&s->lock);
    o2n_spin_lock(&g_lock);
    s->used = false;
    o2n_spin_unlock(&g_lock);
}

int o2n_as_state(void *const *type)
{
    const Stream *s = of(type);
    return s ? s->state : CLOSED;
}

int o2n_as_free_frames(void *const *type)
{
    Stream *s = of(type);
    if (!s) {
        return 0;
    }
    o2n_spin_lock(&s->lock);
    reap(s);
    int n = room(s);
    o2n_spin_unlock(&s->lock);
    return n;
}

int o2n_as_filled_frames(void *const *type)
{
    Stream *s = of(type);
    if (!s) {
        return 0;
    }
    o2n_spin_lock(&s->lock);
    reap(s);
    int n = s->filled;
    o2n_spin_unlock(&s->lock);
    return n;
}

int o2n_as_capacity(void *const *type)
{
    const Stream *s = of(type);
    return s ? s->capacity : 0;
}

/* n floats to n int16, times mul. */
static void to_s16(int16_t *d, const float *p, int n, float mul)
{
    int i = 0;
    for (; i + 8 <= n; i += 8) {
        int32x4_t a = vcvtnq_s32_f32(vmulq_n_f32(vld1q_f32(p + i), mul));
        int32x4_t b = vcvtnq_s32_f32(vmulq_n_f32(vld1q_f32(p + i + 4), mul));
        vst1q_s16(d + i, vcombine_s16(vqmovn_s32(a), vqmovn_s32(b)));
    }
    for (; i < n; i++) {
        d[i] = vqmovns_s32(vcvtns_s32_f32(p[i] * mul));
    }
}

/* n frames of any served format to 16-bit stereo. */
static void convert(const Stream *s, int16_t *d, const uint8_t *src, int n)
{
    uint32_t ch = s->fmt.channels;
    if (s->fmt.format == 5 && ch == 2) {
        to_s16(d, (const float *)src, n * 2, s->gain * 32768.0f);
        return;
    }
    if (s->fmt.format == 2 && ch == 2 && s->gain == 1.0f) {
        memcpy(d, src, (size_t)n * 4);
        return;
    }
    for (int i = 0; i < n; i++) {
        float v[6], out[2];
        for (uint32_t c = 0; c < ch; c++) {
            size_t at = (size_t)i * ch + c;
            v[c] = s->fmt.format == 5 ? ((const float *)src)[at]
                                      : (float)((const int16_t *)src)[at] / 32768.0f;
        }
        if (ch == 1) {
            out[0] = out[1] = v[0];
        } else if (ch == 2) {
            out[0] = v[0];
            out[1] = v[1];
        } else { /* front, centre, bass, rear */
            float mid = v[2] * 0.7071f + v[3] * 0.5f;
            out[0] = v[0] + mid + v[4] * 0.7071f;
            out[1] = v[1] + mid + v[5] * 0.7071f;
        }
        to_s16(d + 2 * i, out, 2, s->gain * 32768.0f);
    }
}

/* The first sound, and whether its samples are interleaved as taken here:
   then samples two apart differ less than neighbours, and a planar block
   would have neighbours alike instead. One line. */
static void listen(Stream *s, const float *p, int n)
{
    float top = 0, d1 = 0, d2 = 0, dn = 0;
    for (int i = 0; i + 2 < 2 * n; i++) {
        float a = __builtin_fabsf(p[i]);
        top = a > top ? a : top;
        d1 += __builtin_fabsf(p[i + 1] - p[i]);
        d2 += __builtin_fabsf(p[i + 2] - p[i]);
        dn += i < n ? __builtin_fabsf(p[i + n] - p[i]) : 0;
    }
    if (top < 0.001f) {
        return;
    }
    if (!s->heard) {
        s->heard = true;
        O2N_INFO("sound: the first sound, in write %u of %d frames, peak %d of 1000", s->writes, n,
                 (int)(top * 1000));
    }
    s->d1 += d1;
    s->d2 += d2;
    s->dn += dn * 2;
    if (++s->blocks == LAYOUT_BLOCKS) {
        O2N_INFO("sound: sample layout: neighbours differ by %d, two apart %d, half a block apart "
                 "%d (interleaved: two apart is the least)",
                 (int)(s->d1 * 100), (int)(s->d2 * 100), (int)(s->dn * 100));
    }
}

static void clean(const void *p, size_t n)
{
    uintptr_t a = (uintptr_t)p, end = a + n;
    for (; a < end; a += 64) {
        __asm__ volatile("dc cvac, %0" ::"r"(a) : "memory");
    }
    __asm__ volatile("dsb ish" ::: "memory");
}

int o2n_as_write(void **type, const void *samples, int frames)
{
    Stream *s = of(type);
    if (!s || !samples || frames <= 0) {
        return 0;
    }
    int done = 0;
    o2n_spin_lock(&s->lock);
    if (s->state != CLOSED) {
        reap(s);
        if (s->state == STARTED && s->writes && !s->filled) {
            s->dry++;
        }
        int can = room(s);
        if (frames > can) {
            s->refused++;
            frames = can;
        }
        s->writes++;
        if (s->fmt.format == 5 && s->fmt.channels == 2 && s->blocks < LAYOUT_BLOCKS) {
            listen(s, samples, frames);
        }
        size_t step = (size_t)s->fmt.channels * (s->fmt.format == 5 ? 4 : 2);
        while (done < frames) {
            int i = s->next;
            while (s->frames[i]) { /* room() saw a free one */
                i = (i + 1) % SLOTS;
            }
            int n = frames - done < SLOT_FRAMES ? frames - done : SLOT_FRAMES;
            uint8_t *mem = g_mem[s - g_st][i];
            convert(s, (int16_t *)mem, (const uint8_t *)samples + (size_t)done * step, n);
            clean(mem, (size_t)n * 4);
            s->buf[i] = (OutBuffer){NULL, mem, SLOT_BYTES, (uint64_t)n * 4, 0};
            s->frames[i] = (uint16_t)n;
            if (!(((AppendFn)g_sdk.append)(s->out, &s->buf[i]) & 1)) {
                s->frames[i] = 0; /* the queue is full */
                s->refused++;
                break;
            }
            s->next = (i + 1) % SLOTS;
            s->filled += n;
            done += n;
        }
        if (s->writes % REPORT_WRITES == 0) {
            report(s, "");
        }
    }
    o2n_spin_unlock(&s->lock);
    return done;
}

void o2n_as_set_gain(void **type, float gain, int64_t ns)
{
    (void)ns; /* at once */
    Stream *s = of(type);
    if (s) {
        s->gain = gain;
    }
}

O2nAsFormat o2n_as_format(void *const *type)
{
    const Stream *s = of(type);
    return s ? s->fmt : (O2nAsFormat){0, 0, 0};
}

/* The third is read as the count of underruns; none are told, as the game
   only complains about them. */
O2nAsStats o2n_as_stats(void **type, bool reset)
{
    (void)type;
    (void)reset;
    return (O2nAsStats){{0, 0, 0}};
}
