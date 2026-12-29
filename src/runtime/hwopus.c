/*
 * nn::codec's hardware Opus decoder with a manager (o2n/hwopus.h).
 *
 * Game threads: general registers only, no newlib (app/Makefile).
 */

#include <stdbool.h>

#include "o2n/hwopus.h"
#include "o2n/log.h"
#include "o2n/spin.h"
#include "o2n/util.h"

#define MAGIC 0x73756F70u
#define ALIGN 64u
/* A packet with its 8-byte header; one with 20 ms is at most 1275 bytes. */
#define PACKET_MAX 0x600u
#define HEADER 8u
#define COUNT_MAX 4096
/* Any value but 0: the game only asks whether a call worked. */
#define RC_FAILED 9u
#define RC_NO_DECODER 13u
#define EVENT_AUTO_CLEAR 1

typedef struct Packet {
    struct Packet *next;
    uint32_t size;
    bool reset; /* the decoder starts afresh with this packet */
    uint8_t data[PACKET_MAX];
} Packet;

typedef struct {
    Packet *head, *tail;
    int32_t count;
} Queue;

typedef struct {
    Queue waiting, done;
    bool used, reset;
} Inst;

typedef struct {
    uint32_t magic;
    O2nSpin lock;
    int32_t rate, channels, decoders, buffers;
    int64_t frame_ns;
    void *event;
    Queue free;
    Inst *inst;
} Manager;

static O2nHwopusSdk g_sdk;
static uint32_t g_first_packet, g_first_pcm, g_refused;

void o2n_hwopus_set_sdk(const O2nHwopusSdk *sdk)
{
    g_sdk = *sdk;
}

static void push(Queue *q, Packet *p)
{
    p->next = NULL;
    if (q->tail) {
        q->tail->next = p;
    } else {
        q->head = p;
    }
    q->tail = p;
    q->count++;
}

static Packet *pop(Queue *q)
{
    Packet *p = q->head;
    if (p) {
        q->head = p->next;
        if (!q->head) {
            q->tail = NULL;
        }
        q->count--;
    }
    return p;
}

static bool params_ok(int rate, int channels, int64_t frame_ns)
{
    return rate >= 8000 && rate <= 48000 && (channels == 1 || channels == 2) && frame_ns > 0 &&
           frame_ns <= 120000000;
}

static uint32_t frame_samples(int rate, int64_t frame_ns)
{
    return (uint32_t)((uint64_t)rate * (uint64_t)frame_ns / 1000000000u);
}

static size_t inst_bytes(int decoders)
{
    return O2N_ALIGN_UP(sizeof(Inst) * (size_t)decoders, ALIGN);
}

static Manager *manager_of(const O2nHwopusManager *m)
{
    Manager *g = m ? m->impl : NULL;
    return g && g->magic == MAGIC ? g : NULL;
}

size_t o2n_hwopus_work_size(int rate, int channels, int64_t frame_ns, int decoders, int buffers)
{
    (void)rate;
    (void)channels;
    (void)frame_ns;
    if (decoders <= 0 || decoders > COUNT_MAX || buffers <= 0 || buffers > COUNT_MAX) {
        return ALIGN;
    }
    return ALIGN + O2N_ALIGN_UP(sizeof(Manager), ALIGN) + inst_bytes(decoders) +
           O2N_ALIGN_UP(sizeof(Packet), ALIGN) * (size_t)buffers;
}

uint32_t o2n_hwopus_manager_init(O2nHwopusManager *m, void *event, int rate, int channels,
                                 int64_t frame_ns, int decoders, int buffers, void *work,
                                 size_t size)
{
    if (!m || !work || !params_ok(rate, channels, frame_ns) || decoders <= 0 ||
        decoders > COUNT_MAX || buffers <= 0 || buffers > COUNT_MAX ||
        size < o2n_hwopus_work_size(rate, channels, frame_ns, decoders, buffers)) {
        O2N_ERR("hwopus: a manager of %d Hz, %d channel(s), %d decoders, %d buffers in 0x%lx "
                "bytes is refused",
                rate, channels, decoders, buffers, (unsigned long)size);
        return RC_FAILED;
    }
    if (event) {
        typedef uint32_t (*CreateFn)(void *, int, bool);
        CreateFn create = (CreateFn)(uintptr_t)g_sdk.create_event;
        uint32_t rc = create ? create(event, EVENT_AUTO_CLEAR, false) : RC_FAILED;
        if (rc) {
            O2N_ERR("hwopus: no system event for the manager: 0x%x", rc);
            return RC_FAILED;
        }
    }
    uint8_t *at = (uint8_t *)(uintptr_t)O2N_ALIGN_UP((uint64_t)(uintptr_t)work, ALIGN);
    Manager *g = (Manager *)(void *)at;
    o2n_memset(g, 0, sizeof(*g));
    at += O2N_ALIGN_UP(sizeof(Manager), ALIGN);
    g->inst = (Inst *)(void *)at;
    o2n_memset(g->inst, 0, inst_bytes(decoders));
    at += inst_bytes(decoders);
    for (int i = 0; i < buffers; i++) {
        push(&g->free, (Packet *)(void *)at);
        at += O2N_ALIGN_UP(sizeof(Packet), ALIGN);
    }
    g->rate = rate;
    g->channels = channels;
    g->frame_ns = frame_ns;
    g->decoders = decoders;
    g->buffers = buffers;
    g->event = event;
    g->magic = MAGIC;
    m->impl = g;
    m->work = work;
    m->work_size = size;
    O2N_INFO("hwopus: manager for %d decoders, %d buffers, %d Hz, %d channel(s), %u samples a "
             "packet; the runtime answers it, with silence for now",
             decoders, buffers, rate, channels, frame_samples(rate, frame_ns));
    return 0;
}

/* The event stays: the game destroys it itself. */
void o2n_hwopus_manager_final(O2nHwopusManager *m)
{
    Manager *g = manager_of(m);
    if (g) {
        g->magic = 0;
    }
    if (m) {
        o2n_memset(m, 0, sizeof(*m));
    }
}

void o2n_hwopus_execute(O2nHwopusManager *m)
{
    Manager *g = manager_of(m);
    if (!g) {
        return;
    }
    bool any = false;
    o2n_spin_lock(&g->lock);
    for (int i = 0; i < g->decoders; i++) {
        Inst *s = &g->inst[i];
        Packet *p;
        while ((p = pop(&s->waiting)) != NULL) {
            push(&s->done, p);
            any = true;
        }
    }
    o2n_spin_unlock(&g->lock);
    if (any && g->event && g_sdk.signal_event) {
        ((void (*)(void *))(uintptr_t)g_sdk.signal_event)(g->event);
    }
}

int o2n_hwopus_free_buffers(const O2nHwopusManager *m)
{
    Manager *g = manager_of(m);
    return g ? __atomic_load_n(&g->free.count, __ATOMIC_RELAXED) : 0;
}

uint32_t o2n_hwopus_init(O2nHwopusDecoder *d, int rate, int channels, int64_t frame_ns,
                         O2nHwopusManager *m)
{
    Manager *g = manager_of(m);
    if (!d || !g || rate != g->rate || channels != g->channels || frame_ns != g->frame_ns) {
        return RC_FAILED;
    }
    Inst *s = NULL;
    o2n_spin_lock(&g->lock);
    for (int i = 0; i < g->decoders && !s; i++) {
        if (!g->inst[i].used) {
            s = &g->inst[i];
            o2n_memset(s, 0, sizeof(*s));
            s->used = true;
            s->reset = true;
        }
    }
    o2n_spin_unlock(&g->lock);
    if (!s) {
        return RC_NO_DECODER;
    }
    o2n_memset(d, 0, sizeof(*d));
    d->inst = s;
    d->mgr = m;
    d->rate = rate;
    d->channels = channels;
    return 0;
}

/* The decoder's instance, and its manager's state in *g; NULL if there is none. */
static Inst *inst_of(const O2nHwopusDecoder *d, Manager **g)
{
    *g = d && d->inst ? manager_of(d->mgr) : NULL;
    return *g ? d->inst : NULL;
}

void o2n_hwopus_final(O2nHwopusDecoder *d)
{
    Manager *g;
    Inst *s = inst_of(d, &g);
    if (s) {
        Packet *p;
        o2n_spin_lock(&g->lock);
        while ((p = pop(&s->waiting)) != NULL || (p = pop(&s->done)) != NULL) {
            push(&g->free, p);
        }
        s->used = false;
        o2n_spin_unlock(&g->lock);
    }
    if (d) {
        o2n_memset(d, 0, sizeof(*d));
    }
}

void o2n_hwopus_reset(O2nHwopusDecoder *d)
{
    Manager *g;
    Inst *s = inst_of(d, &g);
    if (s) {
        __atomic_store_n(&s->reset, true, __ATOMIC_RELEASE);
    }
}

/* A packet: its length (big endian), the encoder's final range, then the Opus
   data. *used gets the bytes taken. */
uint32_t o2n_hwopus_enqueue(O2nHwopusDecoder *d, size_t *used, const void *data, size_t size)
{
    Manager *g;
    Inst *s = inst_of(d, &g);
    if (!s || !data || size < HEADER) {
        return RC_FAILED;
    }
    const uint8_t *b = data;
    const uint64_t n = HEADER + ((uint64_t)b[0] << 24 | (uint64_t)b[1] << 16 |
                                 (uint64_t)b[2] << 8 | (uint64_t)b[3]);
    if (n > size || n > PACKET_MAX) {
        if (__atomic_fetch_add(&g_refused, 1, __ATOMIC_RELAXED) < 8) {
            O2N_ERR("hwopus: a packet of 0x%lx bytes in 0x%lx is refused", (unsigned long)n,
                    (unsigned long)size);
        }
        return RC_FAILED;
    }
    o2n_spin_lock(&g->lock);
    Packet *p = pop(&g->free);
    if (p) {
        o2n_memcpy(p->data, data, n);
        p->size = (uint32_t)n;
        p->reset = s->reset;
        s->reset = false;
        push(&s->waiting, p);
    }
    o2n_spin_unlock(&g->lock);
    if (!p) {
        return RC_FAILED;
    }
    if (used) {
        *used = n;
    }
    if (!__atomic_exchange_n(&g_first_packet, 1, __ATOMIC_RELAXED)) {
        O2N_INFO("hwopus: first packet, 0x%lx bytes, TOC byte 0x%02x", (unsigned long)n,
                 n > HEADER ? b[HEADER] : 0u);
    }
    return 0;
}

uint32_t o2n_hwopus_dequeue(O2nHwopusDecoder *d, int *samples, int16_t *pcm, size_t size)
{
    Manager *g;
    Inst *s = inst_of(d, &g);
    if (!s) {
        return RC_FAILED;
    }
    const uint32_t n = frame_samples(g->rate, g->frame_ns);
    const size_t bytes = (size_t)n * (size_t)g->channels * sizeof(int16_t);
    if (pcm && size < bytes) {
        return RC_FAILED;
    }
    o2n_spin_lock(&g->lock);
    Packet *p = pop(&s->done);
    if (p) {
        push(&g->free, p);
    }
    o2n_spin_unlock(&g->lock);
    if (!p) {
        return RC_FAILED;
    }
    if (pcm) {
        o2n_memset(pcm, 0, bytes);
    }
    if (samples) {
        *samples = (int)n;
    }
    if (!__atomic_exchange_n(&g_first_pcm, 1, __ATOMIC_RELAXED)) {
        O2N_INFO("hwopus: the game fetches samples (%u of them, silence)", n);
    }
    return 0;
}

int o2n_hwopus_waiting(const O2nHwopusDecoder *d)
{
    Manager *g;
    Inst *s = inst_of(d, &g);
    return s ? __atomic_load_n(&s->waiting.count, __ATOMIC_RELAXED) : 0;
}

/* Execute finishes what it starts. */
int o2n_hwopus_executing(const O2nHwopusDecoder *d)
{
    (void)d;
    return 0;
}

int o2n_hwopus_completed(const O2nHwopusDecoder *d)
{
    Manager *g;
    Inst *s = inst_of(d, &g);
    return s ? __atomic_load_n(&s->done.count, __ATOMIC_RELAXED) : 0;
}
