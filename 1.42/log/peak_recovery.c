#include <stddef.h>
#include <stdint.h>

enum { RING_SLOTS = 300, SLOT_BYTES = 0x9f0, PEAK_CHECK = 0x10e, WINDOW = 24 };

struct history {
    uint32_t reserved;
    uint32_t head;
    uint32_t count;
    uint32_t last;
};

struct sample {
    int32_t z;
    int32_t current_z;
    uint32_t state;
    uint32_t flags;
    uint32_t roi_flags;
    uint32_t iir1;
    uint32_t iir2;
    uint32_t fir3;
    uint32_t y;
};

_Static_assert(offsetof(struct history, last) == 0x0c, "native ring header layout");
_Static_assert(offsetof(struct sample, iir1) + 0x18 == 0x2c, "native ROI 0 layout");

static inline const volatile struct sample *sample_at(const volatile struct history *h, unsigned slot)
{
    /* 0x80355d78 records lens_z before copying the ROI 0 evaluation at +0x2c. */
    return (const volatile struct sample *)((uintptr_t)h + slot * SLOT_BYTES + 0x18);
}

static inline uint32_t max(uint32_t a, uint32_t b)
{
    return a > b ? a : b;
}

static inline __attribute__((always_inline)) uint32_t mean(uint32_t a, uint32_t b)
{
    return (a >> 1) + (b >> 1) + (a & b & 1);
}

static inline __attribute__((always_inline)) int rose(uint32_t peak, uint32_t flank, uint32_t min_rise)
{
    return peak >= flank && peak - flank >= min_rise;
}

/* Return a measured lens position for native fine confirmation, or zero. */
__attribute__((section(".ext.peak")))
uint32_t slog_recover_peak(const volatile struct history *h, unsigned frames,
                           int32_t lo, int32_t hi)
{
    const volatile struct sample *points[WINDOW];
    unsigned head = h->head, count = h->count;
    if (head >= RING_SLOTS || h->last != head || lo < 0 || hi > UINT16_MAX || hi <= lo)
        return 0;
    if (frames > count)
        frames = count;
    if (frames > WINDOW)
        frames = WINDOW;

    unsigned n = 0, best = 0;
    int32_t previous_z = 0;
    int direction = 0;
    uint32_t ymin = UINT32_MAX, ymax = 0, best_iir2 = 0;
    for (unsigned i = 0, slot = head; i < frames; ++i, slot = slot ? slot - 1 : RING_SLOTS - 1) {
        const volatile struct sample *f = sample_at(h, slot);
        if (f->state != PEAK_CHECK)
            break;
        int32_t z = f->z;
        if (z < lo || z > hi)
            return 0;
        uint32_t y = f->y;
        if (y < 4096 || y > 0x1fffffff)
            return 0;
        ymin = y < ymin ? y : ymin;
        ymax = max(y, ymax);
        if (ymax - ymin > (ymin >> 3))
            return 0;
        if (n) {
            if (z == previous_z)
                continue;
            int sign = z > previous_z ? 1 : -1;
            if (direction && sign != direction)
                break;
            direction = sign;
        }
        previous_z = z;
        points[n] = f;
        uint32_t iir2 = f->iir2;
        if (iir2 > best_iir2) {
            best_iir2 = iir2;
            best = n;
        }
        ++n;
    }

    if (n < 7 || best < 2 || best + 2 >= n)
        return 0;
    const volatile struct sample *p = points[best];
    int32_t target = p->z;
    if (target <= lo || target >= hi)
        return 0;
    const volatile struct sample *a = points[0], *b = points[1];
    const volatile struct sample *c = points[n - 1], *d = points[n - 2];
    uint32_t iir1 = p->iir1, iir2 = p->iir2;
    uint32_t flank1 = max(mean(a->iir1, b->iir1), mean(c->iir1, d->iir1));
    uint32_t flank2 = max(mean(a->iir2, b->iir2), mean(c->iir2, d->iir2));
    if (iir1 < 600 || iir2 < 600 || !rose(iir1, flank1, max(96, iir1 >> 5)) ||
        !rose(iir2, flank2, max(160, iir2 >> 4)))
        return 0;

    if ((iir2 >> 1) >= flank2) {
        /* A narrow, strong IIR peak must also be present in FIR3. */
        uint32_t fir = p->fir3;
        uint32_t flank = max(mean(a->fir3, b->fir3), mean(c->fir3, d->fir3));
        if (!rose(fir, flank, max(256, fir >> 3)))
            return 0;
    } else {
        /* A weak dark peak needs support at distinct positions on both sides. */
        uint32_t shoulder = iir2 - (iir2 >> 4);
        if (ymax > 160000 || points[best - 1]->iir2 < shoulder || points[best + 1]->iir2 < shoulder)
            return 0;
    }
    return h->count == count && h->head == head && h->last == head ? (uint32_t)target : 0;
}

enum { DRIVE_WAIT = 0x608, MIN_WEAK_POINTS = 10, MAX_TURN_FRAMES = 4 };

struct sweep_cursor {
    const volatile struct history *h;
    unsigned slot, slots_left, frames_left;
    int32_t lo, hi;
    uint32_t ymin, ymax;
};

struct peak_band {
    const volatile struct sample *left, *center, *right;
    int32_t start, end;
};

static inline __attribute__((always_inline)) void advance(struct sweep_cursor *c)
{
    c->slot = c->slot ? c->slot - 1 : RING_SLOTS - 1;
    --c->slots_left;
}

static __attribute__((section(".ext.peak"), noinline)) int
stable_sample(struct sweep_cursor *c, const volatile struct sample *f)
{
    uint32_t y = f->y;
    if (f->z < c->lo || f->z > c->hi || y < 4096 || y > 64000)
        return 0;
    if (y < c->ymin)
        c->ymin = y;
    c->ymax = max(c->ymax, y);
    return c->ymax - c->ymin <= (c->ymin >> 3);
}

static __attribute__((section(".ext.peak"), noinline)) int
read_weak_sweep(struct sweep_cursor *c, struct peak_band *out, int is_older)
{
    const volatile struct sample *p[WINDOW];
    unsigned n = 0;
    for (unsigned i = 0; i < WINDOW && c->slots_left && c->frames_left; ++i) {
        const volatile struct sample *f = sample_at(c->h, c->slot);
        if (f->state != PEAK_CHECK)
            break;
        if (!stable_sample(c, f) || f->iir1 > 0x01ffffff || f->iir2 > 0x01ffffff)
            return 0;
        --c->frames_left;
        advance(c);
        if (n && f->z == p[n - 1]->z)
            continue;
        if (n >= 2 && ((f->z > p[n - 1]->z) != (p[n - 1]->z > p[n - 2]->z)))
            return 0;
        p[n++] = f;
    }

    if (n < (is_older ? 7u : MIN_WEAK_POINTS))
        return 0;
    uint32_t f1_new = p[0]->iir1 + p[1]->iir1 + p[2]->iir1;
    uint32_t f2_new = p[0]->iir2 + p[1]->iir2 + p[2]->iir2;
    uint32_t f1_old3 = p[n-3]->iir1 + p[n-2]->iir1 + p[n-1]->iir1;
    uint32_t f2_old3 = p[n-3]->iir2 + p[n-2]->iir2 + p[n-1]->iir2;
    unsigned best = 0, limit = is_older ? (n - 1) : (n - 4);
    uint32_t best2 = 0;
    for (unsigned i = 4; i < limit; ++i) {
        /* Pass 1 starts at Z_start (p[n-1]), which may lie 2..3 steps from focus;
         * Pass 2 sweeps end-to-end and enforces 3-sample flanks on both ends. */
        uint32_t f1 = max(f1_new, (is_older && i >= n - 4) ? 3 * p[n - 1]->iir1 : f1_old3);
        uint32_t f2 = max(f2_new, (is_older && i >= n - 4) ? 3 * p[n - 1]->iir2 : f2_old3);
        uint32_t i1 = 0, i2 = 0;
        unsigned elevated = 0;
        for (unsigned j = i - 1; j <= i + 1; ++j) {
            uint32_t s1 = p[j]->iir1, s2 = p[j]->iir2;
            i1 += s1;
            i2 += s2;
            elevated += 3 * s1 > f1 && 3 * s2 > f2;
        }
        /* Sums over three distinct positions; reject isolated spikes in either channel. */
        if (i2 > best2 && elevated >= 2 && i1 >= 1800 && i2 >= 1800 &&
            rose(i1, f1, max(96, i1 >> 5)) && rose(i2, f2, max(96, i2 >> 5))) {
            best2 = i2;
            best = i;
        }
    }
    if (!best)
        return 0;
    out->start = p[0]->z;
    out->end = p[n - 1]->z;
    out->center = p[best];
    if (out->start < out->end) {
        out->left = p[best - 1];
        out->right = p[best + 1];
    } else {
        out->left = p[best + 1];
        out->right = p[best - 1];
    }
    return 1;
}

/* R18 misses the ISO-6400 weak peak in clip_371. Demand a native reversal and
 * overlapping IIR peak bands; the noisy FIR3 alone must never recover it. */
__attribute__((section(".ext.peak")))
uint32_t slog_recover_weak_peak(const volatile struct history *h, unsigned frames,
                                int32_t lo, int32_t hi)
{
    unsigned head = h->head, count = h->count;
    if (head >= RING_SLOTS || h->last != head || lo < 0 || hi > UINT16_MAX || hi <= lo)
        return 0;
    struct sweep_cursor c = {h, head, count, frames, lo, hi, UINT32_MAX, 0};
    struct peak_band newest, older;
    if (!read_weak_sweep(&c, &newest, 0))
        return 0;

    /* No crossing another AF state or attempt. The drive-wait positions must
     * remain near the endpoints shared by the two opposing passes. */
    unsigned wait = 0;
    int32_t turn_lo = newest.end, turn_hi = newest.end;
    /* Native +0xd4 counts PeakCheck evaluations, not DRIVE_WAIT records. */
    while (c.slots_left && c.frames_left) {
        const volatile struct sample *f = sample_at(h, c.slot);
        if (f->state != DRIVE_WAIT)
            break;
        if (++wait > MAX_TURN_FRAMES || !stable_sample(&c, f))
            return 0;
        int32_t z = f->z;
        if (z < turn_lo)
            turn_lo = z;
        if (z > turn_hi)
            turn_hi = z;
        advance(&c);
    }
    if (!wait || !read_weak_sweep(&c, &older, 1) ||
        (newest.start < newest.end) == (older.start < older.end))
        return 0;
    if (older.start < turn_lo)
        turn_lo = older.start;
    if (older.start > turn_hi)
        turn_hi = older.start;

    /* Require true adjacent passes and spatial agreement within a measured
     * peak band, not agreement within a fixed focus-distance tolerance. */
    int32_t band_width = newest.right->z - newest.left->z;
    if (band_width <= 0 || turn_hi - turn_lo > band_width)
        return 0;
    const volatile struct sample *candidate = newest.center;
    uint32_t best = 0, z = 0;
    for (unsigned i = 0; i < 3; ++i) {
        int32_t x = candidate->z;
        uint32_t v = candidate->iir2;
        if (x >= older.left->z && x <= older.right->z && x > lo && x < hi && v > best) {
            best = v;
            z = (uint32_t)x;
        }
        candidate = i == 0 ? newest.left : newest.right;
    }
    return h->count == count && h->head == head && h->last == head ? z : 0;
}
