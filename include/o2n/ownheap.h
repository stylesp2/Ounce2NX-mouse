#pragma once

/*
 * The game's own memory in the lazy heap's range (own_memory_lazy = on).
 *
 * A Switch 2 game may map all of its memory itself (svcMapPhysicalMemory in
 * its alias region) and never set a heap. Lazy memory, its reclaim and RAM
 * compression then have nothing to work on. With own_memory_lazy the game is
 * told that the lazy heap's range is its alias region. Its maps there only
 * note pages here: the memory comes at the first touch, as for a heap
 * (o2n/commit.h), and goes when the game unmaps every page of a chunk.
 *
 * One bit a page: the game has it mapped. This file is portable, without
 * libc; bits are read without a lock and written under the caller's
 * (src/runtime/gate.c).
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define O2N_OWN_PAGE 0x1000ull
/* The address space the game gets for it: it never takes an address back
   soon, so far more than its memory. */
#define O2N_OWN_MEMORY_ROOM (24ull << 30)

typedef struct {
    uint64_t base, size; /* 0: off */
    uint64_t *bits;
} O2nOwnHeap;

/* Words of bits for size bytes. */
size_t o2n_own_words(uint64_t size);
/* base and size: multiples of 64 pages; bits: o2n_own_words(size) zeroed
   words. False if not. */
bool o2n_own_init(O2nOwnHeap *o, uint64_t base, uint64_t size, uint64_t *bits);
/* [addr, addr + size) lies whole in the range (size not 0). */
bool o2n_own_inside(const O2nOwnHeap *o, uint64_t addr, uint64_t size);
/* Whether the game has addr's page mapped. addr is inside. */
bool o2n_own_has(const O2nOwnHeap *o, uint64_t addr);
/* The first page from addr (page aligned) on, below end, that is mapped (on)
   or not (!on); end if none. The range is inside. */
uint64_t o2n_own_next(const O2nOwnHeap *o, uint64_t addr, uint64_t end, bool on);
/* The pages around addr in the same state: [*lo, *hi). */
void o2n_own_run(const O2nOwnHeap *o, uint64_t addr, uint64_t *lo, uint64_t *hi);
/* Marks [addr, addr + size) (page aligned, inside). Returns the bytes that
   changed. */
uint64_t o2n_own_set(O2nOwnHeap *o, uint64_t addr, uint64_t size, bool on);
/* [addr, addr + size), just unmapped: grown at either end to the whole chunk
   (1 << shift bytes) if the game has no page left in it, else cut to the
   next whole one. False if no chunk is left. */
bool o2n_own_empty(const O2nOwnHeap *o, uint64_t addr, uint64_t size, uint32_t shift,
                   uint64_t *lo, uint64_t *hi);
