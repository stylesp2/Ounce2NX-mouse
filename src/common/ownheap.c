/* The game's own memory in the lazy heap's range. See o2n/ownheap.h. */

#include "o2n/ownheap.h"

#define WORD_BYTES (64 * O2N_OWN_PAGE)

size_t o2n_own_words(uint64_t size)
{
    return (size_t)(size / WORD_BYTES);
}

bool o2n_own_init(O2nOwnHeap *o, uint64_t base, uint64_t size, uint64_t *bits)
{
    if (!bits || !size || (base | size) % WORD_BYTES || base + size < base) {
        return false;
    }
    o->bits = bits;
    o->base = base;
    __atomic_store_n(&o->size, size, __ATOMIC_RELEASE);
    return true;
}

bool o2n_own_inside(const O2nOwnHeap *o, uint64_t addr, uint64_t size)
{
    const uint64_t all = __atomic_load_n(&o->size, __ATOMIC_ACQUIRE);
    return all && size && addr >= o->base && addr - o->base < all &&
           size <= all - (addr - o->base);
}

static uint64_t word(const O2nOwnHeap *o, uint64_t w)
{
    return __atomic_load_n(&o->bits[w], __ATOMIC_ACQUIRE);
}

bool o2n_own_has(const O2nOwnHeap *o, uint64_t addr)
{
    const uint64_t p = (addr - o->base) / O2N_OWN_PAGE;
    return (word(o, p / 64) >> (p % 64)) & 1;
}

uint64_t o2n_own_next(const O2nOwnHeap *o, uint64_t addr, uint64_t end, bool on)
{
    uint64_t p = (addr - o->base) / O2N_OWN_PAGE;
    const uint64_t last = (end - o->base) / O2N_OWN_PAGE;
    while (p < last) {
        uint64_t v = word(o, p / 64);
        v = (on ? v : ~v) >> (p % 64);
        if (v) {
            p += (uint64_t)__builtin_ctzll(v);
            break;
        }
        p = (p / 64 + 1) * 64;
    }
    return p < last ? o->base + p * O2N_OWN_PAGE : end;
}

void o2n_own_run(const O2nOwnHeap *o, uint64_t addr, uint64_t *lo, uint64_t *hi)
{
    addr &= ~(O2N_OWN_PAGE - 1);
    const bool on = o2n_own_has(o, addr);
    *hi = o2n_own_next(o, addr, o->base + o->size, !on);
    if (*hi <= addr) { /* changed meanwhile */
        *hi = addr + O2N_OWN_PAGE;
    }
    /* The last page below addr in the other state. */
    uint64_t p = (addr - o->base) / O2N_OWN_PAGE;
    while (p) {
        const uint64_t q = p - 1, n = q % 64;
        uint64_t v = word(o, q / 64);
        v = (on ? ~v : v) << (63 - n);
        if (v) {
            p -= (uint64_t)__builtin_clzll(v);
            break;
        }
        p -= n + 1;
    }
    *lo = o->base + p * O2N_OWN_PAGE;
}

uint64_t o2n_own_set(O2nOwnHeap *o, uint64_t addr, uint64_t size, bool on)
{
    uint64_t p = (addr - o->base) / O2N_OWN_PAGE, changed = 0;
    const uint64_t last = p + size / O2N_OWN_PAGE;
    while (p < last) {
        const uint64_t n = p % 64, left = last - p, k = left < 64 - n ? left : 64 - n;
        const uint64_t mask = (~0ull >> (64 - k)) << n;
        uint64_t *w = &o->bits[p / 64];
        const uint64_t was = on ? __atomic_fetch_or(w, mask, __ATOMIC_ACQ_REL)
                                : __atomic_fetch_and(w, ~mask, __ATOMIC_ACQ_REL);
        uint64_t v = (on ? ~was : was) & mask;
        for (; v; v &= v - 1) {
            changed += O2N_OWN_PAGE;
        }
        p += k;
    }
    return changed;
}

bool o2n_own_empty(const O2nOwnHeap *o, uint64_t addr, uint64_t size, uint32_t shift,
                   uint64_t *lo, uint64_t *hi)
{
    const uint64_t chunk = 1ull << shift, end = addr + size;
    uint64_t a = addr & ~(chunk - 1), b = (end + chunk - 1) & ~(chunk - 1);
    if (o2n_own_next(o, a, addr, true) != addr) {
        a += chunk;
    }
    if (a < b && b != end && o2n_own_next(o, end, b, true) != b) {
        b -= chunk;
    }
    *lo = a;
    *hi = b;
    return a < b;
}
