#define _GNU_SOURCE
#ifndef _FILE_OFFSET_BITS
#define _FILE_OFFSET_BITS 64
#endif

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <limits.h>
#include <linux/fs.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "bias_cal_abi.h"

_Static_assert(sizeof(off_t) == 8, "64-bit off_t required for physical addresses >= 0x80000000");

/* Exact DRIMe5 SMA ioctl definitions from kernel include/media/drime5/sma/d5_sma_ioctl.h */
struct sma_buf_info {
    unsigned int addr;
    unsigned int size;
};
#define SMA_MAGIC               's'
#define SMA_GET_REGION_SIZE     _IOR(SMA_MAGIC, 1, unsigned int)
#define SMA_SET_CACHE           _IOWR(SMA_MAGIC, 3, int)
#define SMA_ALLOC               _IOWR(SMA_MAGIC, 5, struct sma_buf_info)
#define SMA_FREE_PHYS           _IOW(SMA_MAGIC, 7, unsigned int)
#define SMA_GET_ALLOCATED_SIZE  _IOR(SMA_MAGIC, 8, unsigned int)
#define SMA_CACHE_FLUSH         _IOWR(SMA_MAGIC, 9, struct sma_buf_info)

/* Minimum free SMA headroom to preserve for browser/DRM before using SMA */
#define SMA_MIN_HEADROOM_BYTES  (16U * 1024U * 1024U)

static volatile sig_atomic_t g_stop = 0;

static void on_sig(int sig) {
    (void)sig;
    g_stop = 1;
}

/* Runtime-configurable paths (defaults match production NX1; env overrides enable QEMU testing) */
static const char *cfg_path(const char *env_name, const char *def_val) {
    const char *v = getenv(env_name);
    return (v && v[0] != '\0') ? v : def_val;
}

static const char *g_mem_dev(void)     { return cfg_path("NX1_BIAS_MEM_DEV",     "/dev/mem"); }
static const char *g_sma_dev(void)     { return cfg_path("NX1_BIAS_SMA_DEV",     "/dev/d5_sma"); }
static const char *g_data_dir(void)    { return cfg_path("NX1_BIAS_DATA_DIR",    BIAS_DATA_DIR); }
static const char *g_file_path(void)   { return cfg_path("NX1_BIAS_FILE_PATH",   BIAS_FILE_PATH); }
static const char *g_tmp_path(void)    { return cfg_path("NX1_BIAS_TMP_PATH",    BIAS_FILE_TMP_PATH); }
static const char *g_enable_flag(void) { return cfg_path("NX1_BIAS_ENABLE_FLAG", BIAS_ENABLE_FLAG_PATH); }
static const char *g_log_path(void)    { return cfg_path("NX1_BIAS_LOG_PATH",    "none"); }
static const char *g_sock_path(void)   { return cfg_path("NX1_BIAS_SOCK_PATH",   "/tmp/nx1-bias-daemon.sock"); }
static const char *g_dfmsd_bin(void)   { return cfg_path("NX1_BIAS_DFMSD",       "/usr/bin/dfmsd"); }
static const char *g_prefman_bin(void) { return cfg_path("NX1_BIAS_PREFMAN",     "/usr/bin/prefman"); }
static const char *g_vconftool(void)   { return cfg_path("NX1_BIAS_VCONFTOOL",   "/usr/bin/vconftool"); }

static off_t g_mbox_pa(void) {
    const char *v = getenv("NX1_BIAS_MBOX_PA");
    if (v && v[0] != '\0') {
        return (off_t)strtoull(v, NULL, 0);
    }
    return (off_t)BIAS_MAILBOX_VA;
}

/* ============================================================================
 * Logging & File Helpers
 * ============================================================================ */
static int write_all(int fd, const void *buf, size_t len);

static int log_enabled(void) {
    const char *p = g_log_path();
    return (p != NULL && p[0] != '\0' && strcmp(p, "none") != 0);
}

static void append_log_line(const char *path, const char *buf, size_t len) {
    int fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_NONBLOCK, 0644);
    if (fd < 0) return;
    (void)write_all(fd, buf, len);
    close(fd);
}

/* Production v1.43: debug logging is DISABLED by default (g_log_path() == "none"),
 * producing zero file I/O on both SD card and internal eMMC. Only writes when
 * explicitly opted in via NX1_BIAS_LOG_PATH (e.g. QEMU test harness). */
static void log_msg(const char *fmt, ...) {
    if (!log_enabled()) return;
    const char *path = g_log_path();
    char buf[512];
    time_t now = time(NULL);
    struct tm tmv;
    memset(&tmv, 0, sizeof(tmv));
    if (localtime_r(&now, &tmv) == NULL) {
        memset(&tmv, 0, sizeof(tmv));
    }
    int n = snprintf(buf, sizeof(buf), "%04d%02d%02d %02d:%02d:%02d ",
                     tmv.tm_year + 1900, tmv.tm_mon + 1, tmv.tm_mday,
                     tmv.tm_hour, tmv.tm_min, tmv.tm_sec);
    if (n < 0) n = 0;
    else if ((size_t)n >= sizeof(buf) - 2U) n = (int)(sizeof(buf) - 2U);
    size_t rem = sizeof(buf) - (size_t)n - 1U;
    va_list ap;
    va_start(ap, fmt);
    int m = vsnprintf(buf + n, rem, fmt, ap);
    va_end(ap);
    if (m < 0) m = 0;
    else if ((size_t)m >= rem) m = (int)(rem - 1U);
    size_t tot = (size_t)n + (size_t)m;
    buf[tot++] = '\n';

    append_log_line(path, buf, tot);
}

static int fsync_dir(const char *dir) {
    int dfd = open(dir, O_RDONLY | O_DIRECTORY);
    if (dfd < 0) return -1;
    int rc = fsync(dfd);
    int saved = errno;
    if (close(dfd) != 0 && rc == 0) {
        rc = -1;
        saved = errno;
    }
    if (rc != 0) errno = saved;
    return rc;
}

static int flag_exists_checked(const char *p, int *out_exists) {
    struct stat st;
    if (stat(p, &st) == 0) {
        *out_exists = S_ISREG(st.st_mode) ? 1 : 0;
        return 0;
    }
    if (errno == ENOENT || errno == ENOTDIR) {
        *out_exists = 0;
        return 0;
    }
    return -1;
}

static int fsync_parent_of(const char *path) {
    char dir[PATH_MAX];
    int n = snprintf(dir, sizeof(dir), "%s", path);
    if (n < 0 || (size_t)n >= sizeof(dir)) {
        errno = ENAMETOOLONG;
        return -1;
    }
    char *sl = strrchr(dir, '/');
    if (!sl) return fsync_dir(".");
    if (sl == dir) return fsync_dir("/");
    *sl = '\0';
    return fsync_dir(dir);
}

static int cmd_write_file_sync(const char *path, const char *text) {
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) return 1;
    size_t len = strlen(text);
    int failed = (len > 0U && write_all(fd, text, len) != 0) ||
                 write_all(fd, "\n", 1U) != 0 ||
                 fsync(fd) != 0;
    if (close(fd) != 0) failed = 1;
    if (failed || fsync_parent_of(path) != 0) return 1;
    return 0;
}

static int cmd_unlink_sync(const char *path) {
    if (unlink(path) != 0 && errno != ENOENT) return 1;
    if (fsync_parent_of(path) != 0) return 1;
    return 0;
}

static int write_all(int fd, const void *buf, size_t len) {
    const uint8_t *p = (const uint8_t *)buf;
    while (len > 0) {
        ssize_t n = write(fd, p, len);
        if (n < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (n == 0) return -1;
        p += (size_t)n;
        len -= (size_t)n;
    }
    return 0;
}

static int read_all(int fd, void *buf, size_t len) {
    uint8_t *p = (uint8_t *)buf;
    while (len > 0) {
        ssize_t n = read(fd, p, len);
        if (n < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (n == 0) return -1;
        p += (size_t)n;
        len -= (size_t)n;
    }
    return 0;
}

static int pwrite_all(int fd, const void *buf, size_t len, off_t off) {
    const uint8_t *bytes = buf;
    while (len > 0) {
        ssize_t written = pwrite(fd, bytes, len, off);
        if (written < 0 && errno == EINTR) continue;
        if (written <= 0) {
            if (written == 0) errno = EIO;
            return -1;
        }
        bytes += (size_t)written;
        len -= (size_t)written;
        off += written;
    }
    return 0;
}

static int pread_all(int fd, void *buf, size_t len, off_t off) {
    uint8_t *bytes = buf;
    while (len > 0) {
        ssize_t received = pread(fd, bytes, len, off);
        if (received < 0 && errno == EINTR) continue;
        if (received <= 0) {
            if (received == 0) errno = EIO;
            return -1;
        }
        bytes += (size_t)received;
        len -= (size_t)received;
        off += received;
    }
    return 0;
}

static uint64_t monotonic_ms(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (uint64_t)now.tv_sec * 1000U + (uint64_t)now.tv_nsec / 1000000U;
}

static void burst_copy_64(void *dst, const void *src, size_t len) {
#if defined(__arm__) && (defined(__ARM_NEON__) || defined(__VFP_FP__))
    if ((((uintptr_t)dst | (uintptr_t)src) & 7U) == 0U) {
        size_t blocks = len >> 6U;
        if (blocks != 0U) {
            __asm__ volatile(
                "1:\n\t"
                "vldmia %[s]!, {d0-d7}\n\t"
                "vstmia %[d]!, {d0-d7}\n\t"
                "subs %[blocks], %[blocks], #1\n\t"
                "bne 1b"
                : [s] "+&r"(src), [d] "+&r"(dst), [blocks] "+&r"(blocks)
                :
                : "d0", "d1", "d2", "d3", "d4", "d5", "d6", "d7", "cc", "memory");
            len &= 63U;
        }
    }
#endif
    if (len != 0U) memcpy(dst, src, len);
}

/* ============================================================================
 * Standard IEEE 802.3 CRC32
 * ============================================================================ */
static uint32_t g_crc_tab[8][256];
static pthread_once_t g_crc_once = PTHREAD_ONCE_INIT;

static uint32_t read_le32(const uint8_t *data) {
    return (uint32_t)data[0] | ((uint32_t)data[1] << 8) |
           ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24);
}

static void crc32_init(void) {
    for (uint32_t i = 0; i < 256U; i++) {
        uint32_t c = i;
        for (int k = 0; k < 8; k++) {
            c = (c & 1U) ? (0xEDB88320U ^ (c >> 1)) : (c >> 1);
        }
        g_crc_tab[0][i] = c;
    }
    for (size_t slice = 1U; slice < 8U; slice++) {
        for (size_t index = 0U; index < 256U; index++) {
            uint32_t c = g_crc_tab[slice - 1U][index];
            g_crc_tab[slice][index] = g_crc_tab[0][c & 0xffU] ^ (c >> 8);
        }
    }
}

static uint32_t crc32_update(uint32_t crc, const uint8_t *data, size_t len) {
    (void)pthread_once(&g_crc_once, crc32_init);
    uint32_t c = ~crc;
    while (len >= 8U) {
        uint32_t lo = c ^ read_le32(data);
        uint32_t hi = read_le32(data + 4U);
        c = g_crc_tab[7][lo & 0xffU] ^ g_crc_tab[6][(lo >> 8) & 0xffU] ^
            g_crc_tab[5][(lo >> 16) & 0xffU] ^ g_crc_tab[4][lo >> 24] ^
            g_crc_tab[3][hi & 0xffU] ^ g_crc_tab[2][(hi >> 8) & 0xffU] ^
            g_crc_tab[1][(hi >> 16) & 0xffU] ^ g_crc_tab[0][hi >> 24];
        data += 8U;
        len -= 8U;
    }
    if (len >= 4U) {
        uint32_t word = c ^ read_le32(data);
        c = g_crc_tab[3][word & 0xffU] ^ g_crc_tab[2][(word >> 8) & 0xffU] ^
            g_crc_tab[1][(word >> 16) & 0xffU] ^ g_crc_tab[0][word >> 24];
        data += 4U;
        len -= 4U;
    }
    while (len != 0U) {
        c = g_crc_tab[0][(c ^ *data++) & 0xffU] ^ (c >> 8);
        len--;
    }
    return ~c;
}

static uint32_t gf2_matrix_times(const uint32_t *mat, uint32_t vec) {
    uint32_t sum = 0U;
    while (vec != 0U) {
        if (vec & 1U) sum ^= *mat;
        vec >>= 1U;
        mat++;
    }
    return sum;
}

static void gf2_matrix_square(uint32_t *square, const uint32_t *mat) {
    for (int n = 0; n < 32; n++) {
        square[n] = gf2_matrix_times(mat, mat[n]);
    }
}

/* Exact IEEE 802.3 CRC32 combination: crc32(0, A||B) == crc32_combine(crc32(0, A), crc32(0, B), lenB). */
static uint32_t crc32_combine(uint32_t crc1, uint32_t crc2, size_t len2) {
    if (len2 == 0U) return crc1;
    uint32_t even[32], odd[32];
    odd[0] = 0xEDB88320U;
    uint32_t row = 1U;
    for (int n = 1; n < 32; n++) {
        odd[n] = row;
        row <<= 1U;
    }
    gf2_matrix_square(even, odd);
    gf2_matrix_square(odd, even);
    do {
        gf2_matrix_square(even, odd);
        if (len2 & 1U) crc1 = gf2_matrix_times(even, crc1);
        len2 >>= 1U;
        if (len2 == 0U) break;
        gf2_matrix_square(odd, even);
        if (len2 & 1U) crc1 = gf2_matrix_times(odd, crc1);
        len2 >>= 1U;
    } while (len2 != 0U);
    return crc1 ^ crc2;
}

static uint32_t bias_hdr_crc(const bias_file_hdr_t *h) {
    /* CRC32 over bytes 0..55 (everything before hdr_crc32) */
    return crc32_update(0U, (const uint8_t *)h, 56U);
}

enum { MD5_DIGEST_BYTES = 16, MD5_HEX_LEN = 32 };

typedef struct {
    uint32_t state[4];
    uint64_t bytes;
    uint8_t block[64];
} md5_ctx_t;

static void md5_transform(md5_ctx_t *ctx, const uint8_t *block) {
    static const uint32_t constants[64] = {
        0xd76aa478U, 0xe8c7b756U, 0x242070dbU, 0xc1bdceeeU, 0xf57c0fafU, 0x4787c62aU, 0xa8304613U, 0xfd469501U,
        0x698098d8U, 0x8b44f7afU, 0xffff5bb1U, 0x895cd7beU, 0x6b901122U, 0xfd987193U, 0xa679438eU, 0x49b40821U,
        0xf61e2562U, 0xc040b340U, 0x265e5a51U, 0xe9b6c7aaU, 0xd62f105dU, 0x02441453U, 0xd8a1e681U, 0xe7d3fbc8U,
        0x21e1cde6U, 0xc33707d6U, 0xf4d50d87U, 0x455a14edU, 0xa9e3e905U, 0xfcefa3f8U, 0x676f02d9U, 0x8d2a4c8aU,
        0xfffa3942U, 0x8771f681U, 0x6d9d6122U, 0xfde5380cU, 0xa4beea44U, 0x4bdecfa9U, 0xf6bb4b60U, 0xbebfbc70U,
        0x289b7ec6U, 0xeaa127faU, 0xd4ef3085U, 0x04881d05U, 0xd9d4d039U, 0xe6db99e5U, 0x1fa27cf8U, 0xc4ac5665U,
        0xf4292244U, 0x432aff97U, 0xab9423a7U, 0xfc93a039U, 0x655b59c3U, 0x8f0ccc92U, 0xffeff47dU, 0x85845dd1U,
        0x6fa87e4fU, 0xfe2ce6e0U, 0xa3014314U, 0x4e0811a1U, 0xf7537e82U, 0xbd3af235U, 0x2ad7d2bbU, 0xeb86d391U,
    };
    static const uint8_t shifts[16] = { 7, 12, 17, 22, 5, 9, 14, 20, 4, 11, 16, 23, 6, 10, 15, 21 };
    uint32_t words[16];
    for (unsigned index = 0U; index < 16U; index++) {
        const uint8_t *bytes = block + 4U * index;
        words[index] = (uint32_t)bytes[0] | ((uint32_t)bytes[1] << 8U) |
                       ((uint32_t)bytes[2] << 16U) | ((uint32_t)bytes[3] << 24U);
    }
    uint32_t state_a = ctx->state[0], state_b = ctx->state[1];
    uint32_t state_c = ctx->state[2], state_d = ctx->state[3];
    for (unsigned step = 0U; step < 64U; step++) {
        uint32_t mix;
        unsigned word;
        if (step < 16U) { mix = (state_b & state_c) | (~state_b & state_d); word = step; }
        else if (step < 32U) { mix = (state_d & state_b) | (~state_d & state_c); word = (5U * step + 1U) & 15U; }
        else if (step < 48U) { mix = state_b ^ state_c ^ state_d; word = (3U * step + 5U) & 15U; }
        else { mix = state_c ^ (state_b | ~state_d); word = (7U * step) & 15U; }
        unsigned shift = shifts[(step / 16U) * 4U + step % 4U];
        uint32_t sum = state_a + mix + constants[step] + words[word];
        state_a = state_d;
        state_d = state_c;
        state_c = state_b;
        state_b += (sum << shift) | (sum >> (32U - shift));
    }
    ctx->state[0] += state_a;
    ctx->state[1] += state_b;
    ctx->state[2] += state_c;
    ctx->state[3] += state_d;
}

static void md5_init(md5_ctx_t *ctx) {
    *ctx = (md5_ctx_t){ .state = { 0x67452301U, 0xefcdab89U, 0x98badcfeU, 0x10325476U } };
}

static void md5_update(md5_ctx_t *ctx, const uint8_t *data, size_t len) {
    size_t used = (size_t)(ctx->bytes % sizeof(ctx->block));
    ctx->bytes += len;
    if (used != 0U) {
        size_t take = sizeof(ctx->block) - used;
        if (take > len) take = len;
        memcpy(ctx->block + used, data, take);
        if (used + take < sizeof(ctx->block)) return;
        md5_transform(ctx, ctx->block);
        data += take;
        len -= take;
    }
    while (len >= sizeof(ctx->block)) {
        md5_transform(ctx, data);
        data += sizeof(ctx->block);
        len -= sizeof(ctx->block);
    }
    if (len != 0U) memcpy(ctx->block, data, len);
}

static void md5_final(md5_ctx_t *ctx, uint8_t digest[MD5_DIGEST_BYTES]) {
    uint64_t bits = ctx->bytes * 8U;
    size_t used = (size_t)(ctx->bytes % sizeof(ctx->block));
    uint8_t pad[64] = { 0x80U }, length[8];
    for (unsigned byte = 0U; byte < sizeof(length); byte++) length[byte] = (uint8_t)(bits >> (8U * byte));
    md5_update(ctx, pad, (used < 56U ? 56U : 120U) - used);
    md5_update(ctx, length, sizeof(length));
    for (unsigned byte = 0U; byte < MD5_DIGEST_BYTES; byte++) {
        digest[byte] = (uint8_t)(ctx->state[byte / 4U] >> (8U * (byte % 4U)));
    }
}

static void md5_hex(const uint8_t digest[MD5_DIGEST_BYTES], char hex[MD5_HEX_LEN + 1]) {
    static const char digits[] = "0123456789abcdef";
    for (unsigned byte = 0U; byte < MD5_DIGEST_BYTES; byte++) {
        hex[2U * byte] = digits[digest[byte] >> 4U];
        hex[2U * byte + 1U] = digits[digest[byte] & 15U];
    }
    hex[MD5_HEX_LEN] = '\0';
}

typedef struct {
    uint32_t id;
    const char *filename;
    uint32_t ddr_pa;
    uint32_t size;
    uint32_t dev_off;
} pref_dom_spec_t;

static const pref_dom_spec_t kPrefDoms[3] = {
    {  8U, "adj_vfpn.bin", 0x85603000U, 0x00005e00U, 0x00003000U },
    { 10U, "adj_dpc.bin",  0x85619000U, 0x00501000U, 0x00019000U },
    { 11U, "adj_dpc2.bin", 0x85b1a000U, 0x00100400U, 0x0051a000U },
};

enum {
    PREF_ALIGN = 4096,
    PREF_IO_BYTES = 524288,
    PREF_HDR_BYTES = 0x200,
    PREF_DOM_COUNT = sizeof(kPrefDoms) / sizeof(kPrefDoms[0])
};

static int prefman_error(const char *fmt, ...) {
    char msg[384];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(msg, sizeof(msg), fmt, ap);
    va_end(ap);
    log_msg("PREFMAN SWITCH ERR: %s", msg);
    fprintf(stderr, "PREFMAN SWITCH ERR: %s\n", msg);
    return -1;
}

static void pref_normalize_header(uint8_t *buf, uint32_t size) {
    for (unsigned byte = 0U; byte < 4U; byte++) {
        buf[8U + byte] = (uint8_t)(size >> (8U * byte));
    }
}

static int pref_validate_domain(int fd, const char *path, const pref_dom_spec_t *dom,
                                uint8_t *image, uint8_t *scratch, const char *expected_md5) {
    struct stat st;
    if (fstat(fd, &st) != 0) {
        return prefman_error("fstat %s: %s", path, strerror(errno));
    }
    if (!S_ISREG(st.st_mode) || st.st_size != (off_t)dom->size) {
        return prefman_error("%s: expected regular file of %u bytes, got size=%jd mode=0%o",
                             path, dom->size, (intmax_t)st.st_size, (unsigned)st.st_mode);
    }

    md5_ctx_t md5;
    if (expected_md5) md5_init(&md5);
    uint32_t hdr_crc = 0U, payload_crc = 0U;
    for (size_t off = 0U; off < dom->size;) {
        size_t want = dom->size - off;
        if (!image && want > PREF_IO_BYTES) want = PREF_IO_BYTES;
        uint8_t *buf = image ? image + off : scratch;
        if (pread_all(fd, buf, want, (off_t)off) != 0) {
            return prefman_error("read %s at 0x%zx: %s", path, off, strerror(errno));
        }
        size_t payload_off = 0U;
        if (off == 0U) {
            if (memcmp(buf, "\x33\x00\x33\x00", 4U) != 0) {
                return prefman_error("%s: bad header magic (expected 33 00 33 00)", path);
            }
            hdr_crc = read_le32(buf + 4U);
            payload_off = PREF_HDR_BYTES;
        }
        payload_crc = crc32_update(payload_crc, buf + payload_off, want - payload_off);
        if (expected_md5) md5_update(&md5, buf, want);
        off += want;
    }
    if (payload_crc != hdr_crc) {
        return prefman_error("%s: payload CRC got=0x%08x expected=0x%08x", path, payload_crc, hdr_crc);
    }
    if (expected_md5) {
        uint8_t digest[MD5_DIGEST_BYTES];
        char raw_md5[MD5_HEX_LEN + 1];
        md5_final(&md5, digest);
        md5_hex(digest, raw_md5);
        if (strncasecmp(raw_md5, expected_md5, MD5_HEX_LEN) != 0) {
            return prefman_error("%s: MD5 mismatch", path);
        }
    }
    return 0;
}

static int pref_read_md5(const char *dir, char checksums[PREF_DOM_COUNT][MD5_HEX_LEN + 1]) {
    char path[PATH_MAX];
    int path_len = snprintf(path, sizeof(path), "%s/checksums.md5", dir);
    if (path_len < 0 || (size_t)path_len >= sizeof(path)) return prefman_error("checksums.md5 path too long");

    struct stat st;
    int fd = open(path, O_RDONLY | O_NONBLOCK);
    if (fd < 0) {
        int open_err = errno;
        if (open_err == ENOENT && lstat(path, &st) != 0 && errno == ENOENT) return 0;
        return prefman_error("open %s: %s", path, strerror(open_err));
    }
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        close(fd);
        return prefman_error("%s: expected readable regular file", path);
    }
    FILE *manifest = fdopen(fd, "r");
    if (!manifest) {
        prefman_error("read %s: %s", path, strerror(errno));
        close(fd);
        return -1;
    }

    int rc = -1;
    char *line = NULL;
    size_t capacity = 0U, line_no = 0U;
    unsigned seen = 0U;
    ssize_t received;
    while ((received = getline(&line, &capacity, manifest)) >= 0) {
        size_t len = (size_t)received;
        line_no++;
        if (len != 0U && line[len - 1U] == '\n') {
            len--;
            if (len != 0U && line[len - 1U] == '\r') len--;
        }
        line[len] = '\0';
        if (line_no > PREF_DOM_COUNT || len < MD5_HEX_LEN + 2U || memchr(line, '\0', len) ||
            strspn(line, "0123456789abcdefABCDEF") != MD5_HEX_LEN ||
            !isspace((unsigned char)line[MD5_HEX_LEN])) {
            prefman_error("%s:%zu: malformed checksum entry", path, line_no);
            goto done;
        }
        const char *name = line + MD5_HEX_LEN;
        while (isspace((unsigned char)*name)) name++;
        if (*name == '*') name++;
        if (strncmp(name, "./", 2U) == 0) name += 2U;
        size_t index = 0U;
        while (index < PREF_DOM_COUNT && strcmp(name, kPrefDoms[index].filename) != 0) index++;
        if (index == PREF_DOM_COUNT || (seen & (1U << index)) != 0U) {
            prefman_error("%s:%zu: unknown or duplicate filename", path, line_no);
            goto done;
        }
        memcpy(checksums[index], line, MD5_HEX_LEN);
        checksums[index][MD5_HEX_LEN] = '\0';
        seen |= 1U << index;
    }
    if (ferror(manifest) || !feof(manifest)) {
        prefman_error("read %s: %s", path, strerror(errno));
    } else if (seen != (1U << PREF_DOM_COUNT) - 1U) {
        prefman_error("%s: expected checksums for all three domains", path);
    } else {
        rc = 1;
    }

done:
    free(line);
    if (fclose(manifest) != 0 && rc > 0) rc = prefman_error("close %s: %s", path, strerror(errno));
    return rc;
}

static void *map_pref_domain(int fd, const pref_dom_spec_t *dom, off_t base,
                             int prot, size_t *len, size_t *delta) {
    off_t pa_off = (off_t)dom->ddr_pa - base;
    off_t page_off = pa_off & ~(off_t)(PREF_ALIGN - 1);
    *delta = (size_t)(pa_off - page_off);
    *len = (*delta + dom->size + PREF_ALIGN - 1U) & ~(size_t)(PREF_ALIGN - 1);
    return mmap(NULL, *len, prot, MAP_SHARED, fd, page_off);
}

static int verify_block_dev_domains(const char *dev_path, uint8_t *const dom_buf[PREF_DOM_COUNT],
                                     void *scratch) {
    int fd = open(dev_path, O_RDONLY | O_DIRECT);
    int direct = fd >= 0;
    if (!direct && errno != EINVAL) {
        return prefman_error("open %s for O_DIRECT verification: %s", dev_path, strerror(errno));
    }
    int rc = -1;
    int sect = 512;

retry:
    if (!direct) {
        fd = open(dev_path, O_RDONLY);
        if (fd < 0) return prefman_error("open %s for verification: %s", dev_path, strerror(errno));
        (void)posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED);
    } else {
        if (ioctl(fd, BLKSSZGET, &sect) != 0 || sect < 512 || (sect & (sect - 1)) != 0) sect = 512;
        if (sect > PREF_ALIGN) sect = PREF_ALIGN;
    }

    for (size_t index = 0U; index < PREF_DOM_COUNT; index++) {
        const pref_dom_spec_t *dom = &kPrefDoms[index];
        for (size_t off = 0U; off < dom->size;) {
            size_t want = dom->size - off;
            if (want > PREF_IO_BYTES) want = PREF_IO_BYTES;
            off_t dev_off = (off_t)dom->dev_off + (off_t)off;
            if (direct) {
                size_t read_len = (want + (size_t)sect - 1U) & ~((size_t)sect - 1U);
                ssize_t received;
                do {
                    received = pread(fd, scratch, read_len, dev_off);
                } while (received < 0 && errno == EINTR);
                if (received < 0 && errno == EINVAL) {
                    close(fd);
                    direct = 0;
                    goto retry;
                }
                if (received < 0) {
                    prefman_error("verify %s domain %u O_DIRECT read at 0x%jx: %s",
                                  dev_path, dom->id, (uintmax_t)dev_off, strerror(errno));
                    goto done;
                }
                if ((size_t)received < want) {
                    prefman_error("verify %s domain %u short read at 0x%jx: got=%zd need=%zu",
                                  dev_path, dom->id, (uintmax_t)dev_off, received, want);
                    goto done;
                }
            } else if (pread_all(fd, scratch, want, dev_off) != 0) {
                prefman_error("verify %s domain %u read at 0x%jx: %s",
                              dev_path, dom->id, (uintmax_t)dev_off, strerror(errno));
                goto done;
            }
            if (memcmp(scratch, dom_buf[index] + off, want) != 0) {
                prefman_error("verify %s domain %u mismatch at 0x%jx",
                              dev_path, dom->id, (uintmax_t)dev_off);
                goto done;
            }
            off += want;
        }
    }
    rc = 0;

done:
    if (!direct) (void)posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED);
    if (close(fd) != 0 && rc == 0) rc = prefman_error("close %s: %s", dev_path, strerror(errno));
    return rc;
}

static int write_pref_block_dev(const char *dev_path, uint8_t *const dom_buf[PREF_DOM_COUNT]) {
    int fd = open(dev_path, O_RDWR);
    if (fd < 0) return prefman_error("open %s for writing: %s", dev_path, strerror(errno));

    int rc = 0;
    for (size_t index = 0U; index < PREF_DOM_COUNT && rc == 0; index++) {
        const pref_dom_spec_t *dom = &kPrefDoms[index];
        if (pwrite_all(fd, dom_buf[index], dom->size, (off_t)dom->dev_off) != 0) {
            rc = prefman_error("write %s domain %u at 0x%x: %s",
                               dev_path, dom->id, dom->dev_off, strerror(errno));
        }
    }
    if (rc == 0 && fsync(fd) != 0) rc = prefman_error("fsync %s: %s", dev_path, strerror(errno));
    if (close(fd) != 0 && rc == 0) rc = prefman_error("close %s: %s", dev_path, strerror(errno));
    return rc;
}

static int cmd_prefman(const char *dir, int switch_slots) {
    uint64_t start_ms = monotonic_ms();
    void *scratch = NULL;
    int alloc_err = posix_memalign(&scratch, PREF_ALIGN, PREF_IO_BYTES);
    if (alloc_err != 0) {
        prefman_error("allocate %u-byte buffer: %s", (unsigned)PREF_IO_BYTES, strerror(alloc_err));
        return 1;
    }

    int rc = 1, mem_fd = -1;
    void *images = NULL;
    uint8_t *dom_buf[PREF_DOM_COUNT];
    int input_fd[PREF_DOM_COUNT] = { -1, -1, -1 };
    char input_path[PREF_DOM_COUNT][PATH_MAX];
    void *ddr_map[PREF_DOM_COUNT] = { MAP_FAILED, MAP_FAILED, MAP_FAILED };
    size_t ddr_len[PREF_DOM_COUNT] = { 0U, 0U, 0U };
    size_t ddr_delta[PREF_DOM_COUNT] = { 0U, 0U, 0U };
    char checksums[PREF_DOM_COUNT][MD5_HEX_LEN + 1];
    int has_md5 = pref_read_md5(dir, checksums);
    if (has_md5 < 0) goto done;

    size_t image_bytes = 0U, image_off[PREF_DOM_COUNT];
    for (size_t index = 0U; index < PREF_DOM_COUNT; index++) {
        const pref_dom_spec_t *dom = &kPrefDoms[index];
        image_off[index] = image_bytes;
        image_bytes = (image_bytes + dom->size + PREF_ALIGN - 1U) & ~(size_t)(PREF_ALIGN - 1U);
        int path_len = snprintf(input_path[index], sizeof(input_path[index]), "%s/%s", dir, dom->filename);
        if (path_len < 0 || (size_t)path_len >= sizeof(input_path[index])) {
            prefman_error("input path too long for %s", dom->filename);
            goto done;
        }
        input_fd[index] = open(input_path[index], O_RDONLY | O_NONBLOCK);
        if (input_fd[index] < 0) {
            prefman_error("open %s: %s", input_path[index], strerror(errno));
            goto done;
        }
        (void)posix_fadvise(input_fd[index], 0, 0, POSIX_FADV_SEQUENTIAL);
        (void)posix_fadvise(input_fd[index], 0, 0, POSIX_FADV_WILLNEED);
    }
    if (switch_slots) {
        alloc_err = posix_memalign(&images, PREF_ALIGN, image_bytes);
        if (alloc_err != 0) {
            prefman_error("allocate %zu-byte domain buffer: %s", image_bytes, strerror(alloc_err));
            goto done;
        }
    }
    for (size_t index = 0U; index < PREF_DOM_COUNT; index++) {
        const pref_dom_spec_t *dom = &kPrefDoms[index];
        dom_buf[index] = images ? (uint8_t *)images + image_off[index] : NULL;
        if (pref_validate_domain(input_fd[index], input_path[index], dom, dom_buf[index], scratch,
                                 has_md5 ? checksums[index] : NULL) != 0) goto done;
        int close_rc = close(input_fd[index]);
        input_fd[index] = -1;
        if (close_rc != 0) {
            prefman_error("close %s: %s", input_path[index], strerror(errno));
            goto done;
        }
    }
    if (!switch_slots) {
        rc = 0;
        goto done;
    }
    for (size_t index = 0U; index < PREF_DOM_COUNT; index++) {
        pref_normalize_header(dom_buf[index], kPrefDoms[index].size);
    }
    uint64_t valid_ms = monotonic_ms();

    const char *base_arg = cfg_path("NX1_PREF_DDR_BASE", "0");
    char *end;
    errno = 0;
    unsigned long long parsed_base = strtoull(base_arg, &end, 0);
    if (errno != 0 || end == base_arg || *end != '\0' ||
        parsed_base > kPrefDoms[0].ddr_pa || (parsed_base & (sizeof(uint32_t) - 1U)) != 0U) {
        prefman_error("invalid NX1_PREF_DDR_BASE: %s", base_arg);
        goto done;
    }
    off_t base = (off_t)parsed_base;

    /* Pre-open AND pre-mmap all 3 DDR3 domains BEFORE touching p5 or p1! */
    const char *mem_path = cfg_path("NX1_PREF_MEM_DEV", g_mem_dev());
    struct stat st;
    mem_fd = open(mem_path, O_RDWR);
    if (mem_fd < 0 || fstat(mem_fd, &st) != 0) {
        prefman_error("%s %s: %s", mem_fd < 0 ? "open" : "fstat", mem_path, strerror(errno));
        goto done;
    }
    const pref_dom_spec_t *last = &kPrefDoms[PREF_DOM_COUNT - 1U];
    if (S_ISREG(st.st_mode) && st.st_size < (off_t)last->ddr_pa - base + last->size) {
        prefman_error("DDR file %s too short for domain %u", mem_path, last->id);
        goto done;
    }
    for (size_t index = 0U; index < PREF_DOM_COUNT; index++) {
        const pref_dom_spec_t *dom = &kPrefDoms[index];
        ddr_map[index] = map_pref_domain(mem_fd, dom, base, PROT_READ | PROT_WRITE,
                                         &ddr_len[index], &ddr_delta[index]);
        if (ddr_map[index] == MAP_FAILED) {
            prefman_error("pre-map DDR domain %u PA=0x%08x: %s",
                          dom->id, dom->ddr_pa, strerror(errno));
            goto done;
        }
    }

    const char *dev_path[2] = {
        cfg_path("NX1_PREF_DEV_P1", "/dev/mmcblk0p1"),
        cfg_path("NX1_PREF_DEV_P5", "/dev/mmcblk0p5"),
    };
    if (write_pref_block_dev(dev_path[1], dom_buf) != 0 ||
        verify_block_dev_domains(dev_path[1], dom_buf, scratch) != 0) goto done;
    uint64_t p5_ms = monotonic_ms();
    if (write_pref_block_dev(dev_path[0], dom_buf) != 0 ||
        verify_block_dev_domains(dev_path[0], dom_buf, scratch) != 0) goto done;
    uint64_t p1_ms = monotonic_ms();

    for (size_t index = 0U; index < PREF_DOM_COUNT; index++) {
        const pref_dom_spec_t *dom = &kPrefDoms[index];
        burst_copy_64((uint8_t *)ddr_map[index] + ddr_delta[index], dom_buf[index], dom->size);
    }
    __sync_synchronize();
    for (size_t index = 0U; index < PREF_DOM_COUNT; index++) {
        const pref_dom_spec_t *dom = &kPrefDoms[index];
        const uint8_t *src = (const uint8_t *)ddr_map[index] + ddr_delta[index];
        for (size_t off = 0U; off < dom->size;) {
            size_t want = dom->size - off;
            if (want > PREF_IO_BYTES) want = PREF_IO_BYTES;
            burst_copy_64(scratch, src + off, want);
            if (memcmp(scratch, dom_buf[index] + off, want) != 0) {
                prefman_error("verify DDR domain %u mismatch at 0x%zx", dom->id, off);
                goto done;
            }
            off += want;
        }
    }
    uint64_t ddr_ms = monotonic_ms();
    log_msg("PREFMAN SWITCH %s OK: tot=%ums (val=%u p5=%u p1=%u ddr=%u)", dir,
            (unsigned)(ddr_ms - start_ms), (unsigned)(valid_ms - start_ms),
            (unsigned)(p5_ms - valid_ms), (unsigned)(p1_ms - p5_ms), (unsigned)(ddr_ms - p1_ms));
    rc = 0;

done:
    for (size_t index = 0U; index < PREF_DOM_COUNT; index++) {
        if (input_fd[index] >= 0) close(input_fd[index]);
        if (ddr_map[index] != MAP_FAILED && munmap(ddr_map[index], ddr_len[index]) != 0 && rc == 0) {
            prefman_error("DDR domain %u munmap: %s", kPrefDoms[index].id, strerror(errno));
            rc = 1;
        }
    }
    if (mem_fd >= 0) close(mem_fd);
    free(images);
    free(scratch);
    return rc;
}

/* ============================================================================
 * Physical Memory Helpers & Zero-OOM Streaming Master Bias Builder
 * The builder stays under 2 MiB; file loads use two 1 MiB buffers.
 * ============================================================================ */
#define PHYS_MMAP_CHUNK_BYTES (1U * 1024U * 1024U)
#define PHYS_COPY_CHUNK_BYTES 65536U
#define STREAM_STRIP_ROWS     64U

enum { PHYS_FENCE_RES_CAP = 1, PHYS_FENCE_CAL_ACCUM = 2 };

typedef struct {
    volatile bias_cal_mailbox_t *vm;
    uint32_t expected_epoch;
    uint32_t expected_pa;
    int check_kind;
} phys_fence_t;

static int fence_tripped(const phys_fence_t *fence) {
    if (!fence || !fence->vm) return 0;
    __sync_synchronize();
    uint32_t epoch = fence->vm->rtos_boot_epoch;
    int epoch_bad = (fence->expected_epoch != 0U) ? (epoch != fence->expected_epoch) : (epoch != 0U);
    int tripped = epoch_bad ||
                  (fence->check_kind == PHYS_FENCE_RES_CAP && fence->vm->res_cap_pa != fence->expected_pa) ||
                  (fence->check_kind == PHYS_FENCE_CAL_ACCUM && fence->vm->cal_accum_pa != fence->expected_pa);
    __sync_synchronize();
    return tripped;
}

static int copy_to_mapped_phys(uint8_t *dst, const uint8_t *src, size_t len, const phys_fence_t *fence) {
    for (size_t off = 0U; off < len;) {
        size_t chunk = len - off;
        if (chunk > PHYS_COPY_CHUNK_BYTES) chunk = PHYS_COPY_CHUNK_BYTES;
        if (fence_tripped(fence)) return -2;
        burst_copy_64(dst + off, src + off, chunk);
        off += chunk;
    }
    return 0;
}

static int copy_to_phys(int mem_fd, uint32_t phys_addr, const uint8_t *src, size_t len,
                        const phys_fence_t *fence) {
    size_t done = 0U;
    while (done < len) {
        size_t chunk = len - done;
        if (chunk > PHYS_MMAP_CHUNK_BYTES) chunk = PHYS_MMAP_CHUNK_BYTES;
        off_t cur_pa = (off_t)phys_addr + (off_t)done;
        off_t pg_off = cur_pa & ~(off_t)4095;
        size_t delta = (size_t)(cur_pa - pg_off);
        size_t map_len = (delta + chunk + 4095U) & ~(size_t)4095U;
        void *m = mmap(NULL, map_len, PROT_READ | PROT_WRITE, MAP_SHARED, mem_fd, pg_off);
        if (m == MAP_FAILED) return -1;
        int rc = copy_to_mapped_phys((uint8_t *)m + delta, src + done, chunk, fence);
        __sync_synchronize();
        if (munmap(m, map_len) != 0 && rc == 0) rc = -1;
        if (rc != 0) return rc;
        done += chunk;
    }
    return 0;
}

static int copy_from_phys(int mem_fd, uint32_t phys_addr, uint8_t *dst, size_t len,
                          const phys_fence_t *fence) {
    size_t done = 0U;
    while (done < len) {
        size_t chunk = len - done;
        if (chunk > PHYS_MMAP_CHUNK_BYTES) chunk = PHYS_MMAP_CHUNK_BYTES;
        off_t cur_pa = (off_t)phys_addr + (off_t)done;
        off_t pg_off = cur_pa & ~(off_t)4095;
        size_t delta = (size_t)(cur_pa - pg_off);
        size_t map_len = (delta + chunk + 4095U) & ~(size_t)4095U;
        void *m = mmap(NULL, map_len, PROT_READ | PROT_WRITE, MAP_SHARED, mem_fd, pg_off);
        if (m == MAP_FAILED) return -1;
        if (fence_tripped(fence)) {
            munmap(m, map_len);
            return -2;
        }
        burst_copy_64(dst + done, (const uint8_t *)m + delta, chunk);
        __sync_synchronize();
        if (munmap(m, map_len) != 0) return -1;
        done += chunk;
    }
    return 0;
}

static int stat_meta_eq(const struct stat *a, const struct stat *b) {
    return a->st_dev == b->st_dev &&
           a->st_ino == b->st_ino &&
           a->st_size == b->st_size &&
           a->st_mtim.tv_sec == b->st_mtim.tv_sec &&
           a->st_mtim.tv_nsec == b->st_mtim.tv_nsec &&
           a->st_ctim.tv_sec == b->st_ctim.tv_sec &&
           a->st_ctim.tv_nsec == b->st_ctim.tv_nsec;
}

typedef struct {
    void *data;
    size_t offset;
    size_t len;
    unsigned readers_left;
} phys_stream_slot_t;

typedef struct {
    pthread_mutex_t lock;
    pthread_cond_t cv;
    phys_stream_slot_t slot[2];
    int abort_rc;
    uint32_t crc;
    int mem_fd;
    int sma_cache_fd;
    uint32_t phys_addr;
    void *full_map;
    size_t delta;
    size_t len;
    const phys_fence_t *fence;
} phys_stream_t;

static int g_sma_cache_disabled = 0;
static uint32_t g_sma_tainted_pa = 0U;
static uint32_t g_sma_tainted_epoch = 0U;

#define SMA_TAINT_TAG 0x544E5431U /* "TNT1" in Region A host_pad[2] */

static void record_sma_taint(const phys_fence_t *fence, uint32_t pa) {
    uint32_t ep = fence ? fence->expected_epoch : 0U;
    g_sma_cache_disabled = 1;
    g_sma_tainted_pa = pa;
    g_sma_tainted_epoch = ep;
    if (fence && fence->vm) {
        /* Persist in Linux-write-only Region A host_pad[0..2] (0x58..0x60) with dedicated
         * tag so taint survives systemd Restart=always even when magic was cleared. */
        fence->vm->host_pad[0] = pa;
        fence->vm->host_pad[1] = ep;
        __sync_synchronize();
        fence->vm->host_pad[2] = SMA_TAINT_TAG;
        __sync_synchronize();
    }
}

static int sma_flush_range_1m(int sma_fd, void *full_map, size_t delta,
                              size_t off, size_t len) {
    /* Flush >= 1 MiB (>= 4x NX1 PL310 256 KiB l2x0_size) so shipped SMA_CACHE_FLUSH
     * executes SMP-broadcast v7_dma_flush_range(VA) + l2x0_flush_all() + cache_sync(). */
    size_t flush_len = PHYS_MMAP_CHUNK_BYTES;
    size_t flush_off = (len >= flush_len) ? off
                     : ((off + len >= flush_len) ? (off + len - flush_len) : 0U);
    struct sma_buf_info fl;
    fl.addr = (unsigned int)(uintptr_t)((uint8_t *)full_map + delta + flush_off);
    fl.size = (unsigned int)flush_len;
    return ioctl(sma_fd, SMA_CACHE_FLUSH, &fl) == 0 ? 0 : -3;
}

static int stream_write_chunk(const phys_stream_t *stream, const uint8_t *buf,
                              size_t off, size_t len) {
    if (stream->full_map != MAP_FAILED) {
        int rc = copy_to_mapped_phys((uint8_t *)stream->full_map + stream->delta + off,
                                     buf, len, stream->fence);
        if (stream->sma_cache_fd >= 0) {
            /* Always flush the touched 1 MiB window — even on mid-chunk fence trip — so no
             * dirty A9 L1/L2 lines linger for delayed eviction onto future CAP_MEM allocations. */
            int frc = sma_flush_range_1m(stream->sma_cache_fd, stream->full_map,
                                         stream->delta, off, len);
            if (frc != 0) {
                record_sma_taint(stream->fence, stream->phys_addr);
                return (rc == -2) ? -2 : -3;
            }
            if (rc != 0) return rc;
            if (fence_tripped(stream->fence)) return -2;
            return 0;
        }
        return rc;
    }
    return copy_to_phys(stream->mem_fd, stream->phys_addr + (uint32_t)off,
                        buf, len, stream->fence);
}

static void *stream_consume(phys_stream_t *stream, int do_crc) {
    uint32_t crc = 0U;
    size_t index = 0U;
    for (size_t off = 0U; off < stream->len; index ^= 1U) {
        phys_stream_slot_t *slot = &stream->slot[index];
        pthread_mutex_lock(&stream->lock);
        while (stream->abort_rc == 0 && (slot->readers_left == 0U || slot->offset != off)) {
            pthread_cond_wait(&stream->cv, &stream->lock);
        }
        if (stream->abort_rc != 0) {
            pthread_mutex_unlock(&stream->lock);
            break;
        }
        size_t len = slot->len;
        pthread_mutex_unlock(&stream->lock);

        int rc = 0;
        if (do_crc) crc = crc32_update(crc, slot->data, len);
        else rc = stream_write_chunk(stream, slot->data, off, len);

        pthread_mutex_lock(&stream->lock);
        if (rc != 0) stream->abort_rc = rc;
        if (--slot->readers_left == 0U || rc != 0) pthread_cond_broadcast(&stream->cv);
        pthread_mutex_unlock(&stream->lock);
        if (rc != 0) break;
        off += len;
    }
    if (do_crc) stream->crc = crc;
    return NULL;
}

static void *stream_writer(void *arg) {
    return stream_consume(arg, 0);
}

static void *stream_crc32(void *arg) {
    return stream_consume(arg, 1);
}

static int stream_start_workers(phys_stream_t *stream, int need_crc,
                                pthread_t *writer, pthread_t *crc_worker) {
    pthread_attr_t attr;
    if (pthread_attr_init(&attr) != 0) return -1;
    if (pthread_attr_setstacksize(&attr, 256U * 1024U) != 0) {
        pthread_attr_destroy(&attr);
        return -1;
    }

    sigset_t stop_signals, caller_mask;
    sigemptyset(&stop_signals);
    sigaddset(&stop_signals, SIGTERM);
    sigaddset(&stop_signals, SIGINT);
    int writer_rc = pthread_sigmask(SIG_BLOCK, &stop_signals, &caller_mask);
    int crc_rc = 0;
    if (writer_rc == 0) {
        writer_rc = pthread_create(writer, &attr, stream_writer, stream);
        if (writer_rc == 0 && need_crc) {
            crc_rc = pthread_create(crc_worker, &attr, stream_crc32, stream);
        }
        (void)pthread_sigmask(SIG_SETMASK, &caller_mask, NULL);
    }
    pthread_attr_destroy(&attr);

    if (writer_rc != 0) return -1;
    if (crc_rc != 0) {
        pthread_mutex_lock(&stream->lock);
        stream->abort_rc = -1;
        pthread_cond_broadcast(&stream->cv);
        pthread_mutex_unlock(&stream->lock);
        pthread_join(*writer, NULL);
        return -1;
    }
    return 0;
}

static void compute_spot_offsets(size_t len, size_t spot_off[3]) {
    spot_off[0] = 0U;
    spot_off[1] = (len / 2U) & ~(size_t)63U;
    spot_off[2] = (len >= 64U) ? (len - 64U) : 0U;
}

static int verify_phys_spotcheck(int mem_fd, uint32_t phys_addr,
                                 const size_t spot_off[3], const uint8_t spot_ref[3][64],
                                 const phys_fence_t *fence) {
    uint8_t rb[64];
    for (int i = 0; i < 3; i++) {
        int rc = copy_from_phys(mem_fd, phys_addr + (uint32_t)spot_off[i], rb, sizeof(rb), fence);
        if (rc == -2) return -2;
        if (rc != 0 || memcmp(rb, spot_ref[i], sizeof(rb)) != 0) return -3;
    }
    return 0;
}

typedef struct {
    const uint8_t *base;
    size_t len;
    const phys_fence_t *fence;
    volatile int *abort_flag;
    uint32_t crc;
} ddr_crc_slice_t;

static void *ddr_crc_slice_run(void *arg) {
    ddr_crc_slice_t *sl = (ddr_crc_slice_t *)arg;
    uint32_t crc = 0U;
    for (size_t off = 0U; off < sl->len;) {
        if (__sync_fetch_and_or(sl->abort_flag, 0) != 0 || fence_tripped(sl->fence)) {
            (void)__sync_fetch_and_or(sl->abort_flag, 1);
            return NULL;
        }
        size_t chunk = sl->len - off;
        if (chunk > PHYS_MMAP_CHUNK_BYTES) chunk = PHYS_MMAP_CHUNK_BYTES;
        crc = crc32_update(crc, sl->base + off, chunk);
        off += chunk;
    }
    sl->crc = crc;
    return NULL;
}

/* Fast STR / re-enable DDR3 reuse check:
 *   1) <0.1 ms Strongly-Ordered /dev/mem 3-point 64B spot-check rejects cold-boot/overwritten DDR3;
 *   2) Pre-read L1+L2 clean+invalidate via SMA_CACHE_FLUSH (4 MiB chunks) ensures zero stale cache hits;
 *   3) 2-thread parallel slicing-by-8 CRC32 + crc32_combine verifies ALL 50,228,224 bytes in ~0.2s.
 * Returns: 1 = exact DDR3 match (reusable!), 0 = mismatch/unavailable (reload from eMMC), -2 = fence tripped. */
static int verify_phys_ddr_reuse(int mem_fd, uint32_t phys_addr, size_t len,
                                 uint32_t expected_crc32, const uint8_t spot_ref[3][64],
                                 const phys_fence_t *fence, uint32_t *out_got_crc,
                                 int *out_full_scan) {
    if (out_got_crc) *out_got_crc = 0U;
    if (out_full_scan) *out_full_scan = 0;
    if (len < (2U * PHYS_MMAP_CHUNK_BYTES)) return 0;

    int real_devmem = (strcmp(g_mem_dev(), "/dev/mem") == 0);
    const char *no_sma_cache = getenv("NX1_BIAS_NO_SMA_CACHE");
    if (real_devmem &&
        (g_sma_cache_disabled || (no_sma_cache && strcmp(no_sma_cache, "1") == 0))) {
        return 0;
    }

    size_t spot_off[3];
    compute_spot_offsets(len, spot_off);
    int sc = verify_phys_spotcheck(mem_fd, phys_addr, spot_off, spot_ref, fence);
    if (sc == -2) return -2;
    if (sc != 0) return 0;

    off_t pg_off   = (off_t)phys_addr & ~(off_t)4095;
    size_t delta   = (size_t)((off_t)phys_addr - pg_off);
    size_t map_len = (delta + len + 4095U) & ~(size_t)4095U;
    int sma_cfd = -1;
    void *mapped = MAP_FAILED;

    if (real_devmem) {
        sma_cfd = open(g_sma_dev(), O_RDWR); /* NO O_SYNC -> Normal Write-Back Cacheable */
        if (sma_cfd < 0) return 0;
        /* PROT_READ|PROT_WRITE required by ARMv7 DCCIMVAC inside SMA_CACHE_FLUSH; we NEVER write! */
        mapped = mmap(NULL, map_len, PROT_READ | PROT_WRITE, MAP_SHARED, sma_cfd, pg_off);
        if (mapped == MAP_FAILED) {
            close(sma_cfd);
            return 0;
        }
        /* Pre-read L1+L2 clean+invalidate across the entire buffer in 4 MiB chunks (>= 15x PL310 256 KiB) */
        const size_t flush_step = 4U * PHYS_MMAP_CHUNK_BYTES;
        for (size_t off = 0U; off < len; off += flush_step) {
            if (fence_tripped(fence)) {
                (void)munmap(mapped, map_len);
                close(sma_cfd);
                return -2;
            }
            size_t chunk = len - off;
            if (chunk > flush_step) chunk = flush_step;
            size_t fl_off = (chunk >= PHYS_MMAP_CHUNK_BYTES) ? off : (off + chunk - PHYS_MMAP_CHUNK_BYTES);
            size_t fl_len = (chunk >= PHYS_MMAP_CHUNK_BYTES) ? chunk : PHYS_MMAP_CHUNK_BYTES;
            struct sma_buf_info fl;
            fl.addr = (unsigned int)(uintptr_t)((uint8_t *)mapped + delta + fl_off);
            fl.size = (unsigned int)fl_len;
            if (ioctl(sma_cfd, SMA_CACHE_FLUSH, &fl) != 0) {
                /* Zero bytes written -> no taint; disable cached SMA and fall back cleanly. */
                g_sma_cache_disabled = 1;
                log_msg("ONDEMAND REUSE pre-read flush failed pa=0x%08x; falling back to eMMC", phys_addr);
                (void)munmap(mapped, map_len);
                close(sma_cfd);
                return 0;
            }
        }
        if (fence_tripped(fence)) {
            (void)munmap(mapped, map_len);
            close(sma_cfd);
            return -2;
        }
    } else {
        mapped = mmap(NULL, map_len, PROT_READ, MAP_SHARED, mem_fd, pg_off);
        if (mapped == MAP_FAILED) return 0;
    }

    if (out_full_scan) *out_full_scan = 1;
    const uint8_t *base = (const uint8_t *)mapped + delta;
    size_t half = (len / 2U) & ~(size_t)4095U;
    volatile int abort_flag = 0;
    ddr_crc_slice_t s0 = { .base = base,        .len = half,        .fence = fence, .abort_flag = &abort_flag, .crc = 0U };
    ddr_crc_slice_t s1 = { .base = base + half, .len = len - half,  .fence = fence, .abort_flag = &abort_flag, .crc = 0U };

    pthread_t th;
    int spawned = 0;
    pthread_attr_t attr;
    if (pthread_attr_init(&attr) == 0) {
        if (pthread_attr_setstacksize(&attr, 256U * 1024U) == 0) {
            sigset_t stop_signals, caller_mask;
            sigemptyset(&stop_signals);
            sigaddset(&stop_signals, SIGTERM);
            sigaddset(&stop_signals, SIGINT);
            if (pthread_sigmask(SIG_BLOCK, &stop_signals, &caller_mask) == 0) {
                if (pthread_create(&th, &attr, ddr_crc_slice_run, &s0) == 0) spawned = 1;
                (void)pthread_sigmask(SIG_SETMASK, &caller_mask, NULL);
            }
        }
        pthread_attr_destroy(&attr);
    }

    if (!spawned) (void)ddr_crc_slice_run(&s0);
    (void)ddr_crc_slice_run(&s1);
    if (spawned) pthread_join(th, NULL);

    (void)munmap(mapped, map_len);
    if (sma_cfd >= 0) close(sma_cfd);

    if (abort_flag != 0 || fence_tripped(fence)) return -2;

    uint32_t got_crc = crc32_combine(s0.crc, s1.crc, s1.len);
    if (out_got_crc) *out_got_crc = got_crc;
    return (got_crc == expected_crc32) ? 1 : 0;
}

static int stream_file_to_phys(int mem_fd, uint32_t phys_addr,
                               const char *path, off_t file_off, size_t len,
                               const bias_file_hdr_t *expected_hdr,
                               const phys_fence_t *fence, uint32_t *out_crc32,
                               struct stat *out_st, int *out_st_stable,
                               uint32_t *out_rd_ms, int *out_cached,
                               uint8_t out_spot[3][64]) {
    if (out_st_stable) *out_st_stable = 0;
    if (out_rd_ms) *out_rd_ms = 0U;
    if (out_cached) *out_cached = 0;
    int fd = open(path, O_RDONLY | O_NONBLOCK);
    if (fd < 0) return -1;
    struct stat st0, st1;
    int got_st0 = (fstat(fd, &st0) == 0 && S_ISREG(st0.st_mode));
    if (expected_hdr != NULL) {
        bias_file_hdr_t hdr_fd;
        if (!got_st0 ||
            st0.st_size != (off_t)(sizeof(bias_file_hdr_t) + len) ||
            pread_all(fd, &hdr_fd, sizeof(hdr_fd), 0) != 0 ||
            hdr_fd.magic != BIAS_FILE_MAGIC ||
            hdr_fd.version != BIAS_FILE_VERSION ||
            hdr_fd.hdr_crc32 != bias_hdr_crc(&hdr_fd) ||
            memcmp(&hdr_fd, expected_hdr, sizeof(bias_file_hdr_t)) != 0) {
            close(fd);
            return -4;
        }
    }
    (void)posix_fadvise(fd, file_off, (off_t)len, POSIX_FADV_SEQUENTIAL);
    (void)posix_fadvise(fd, file_off, (off_t)len, POSIX_FADV_WILLNEED);

    void *first_buf, *second_buf;
    if (posix_memalign(&first_buf, 4096U, PHYS_MMAP_CHUNK_BYTES) != 0) {
        close(fd);
        return -1;
    }
    if (posix_memalign(&second_buf, 4096U, PHYS_MMAP_CHUNK_BYTES) != 0) second_buf = NULL;

    off_t pg_off   = (off_t)phys_addr & ~(off_t)4095;
    size_t delta   = (size_t)((off_t)phys_addr - pg_off);
    size_t map_len = (delta + len + 4095U) & ~(size_t)4095U;
    int need_crc   = out_crc32 != NULL;

    const char *no_sma_cache = getenv("NX1_BIAS_NO_SMA_CACHE");
    int try_sma_cache = (!g_sma_cache_disabled &&
                         !(no_sma_cache && strcmp(no_sma_cache, "1") == 0) &&
                         len >= (2U * PHYS_MMAP_CHUNK_BYTES) &&
                         strcmp(g_mem_dev(), "/dev/mem") == 0);

    size_t spot_off[3];
    compute_spot_offsets(len, spot_off);
    uint8_t spot_ref[3][64];
    memset(spot_ref, 0, sizeof(spot_ref));
    uint32_t total_rd_ms = 0U;
    uint32_t final_crc = 0U;
    int used_cached = 0;
    int rc = -1;

    if (lseek(fd, file_off, SEEK_SET) == file_off) {
        int sma_cfd = -1;
        void *mapped = MAP_FAILED;
        if (try_sma_cache) {
            sma_cfd = open(g_sma_dev(), O_RDWR); /* NO O_SYNC -> Normal Write-Back Cacheable */
            if (sma_cfd >= 0) {
                mapped = mmap(NULL, map_len, PROT_READ | PROT_WRITE, MAP_SHARED, sma_cfd, pg_off);
                if (mapped == MAP_FAILED) {
                    close(sma_cfd);
                    sma_cfd = -1;
                } else if (sma_flush_range_1m(sma_cfd, mapped, delta, 0U, PHYS_MMAP_CHUNK_BYTES) != 0) {
                    /* Pre-flight SMA_CACHE_FLUSH failed BEFORE writing any dirty byte -> zero dirty
                     * cache lines created; safely unmap and fall back to /dev/mem immediately. */
                    (void)munmap(mapped, map_len);
                    close(sma_cfd);
                    mapped = MAP_FAILED;
                    sma_cfd = -1;
                    g_sma_cache_disabled = 1;
                    log_msg("ONDEMAND SMA_CACHED preflight ioctl failed pa=0x%08x; using /dev/mem", phys_addr);
                }
            }
        }
        if (mapped == MAP_FAILED && len != 0U) {
            mapped = mmap(NULL, map_len, PROT_READ | PROT_WRITE, MAP_SHARED, mem_fd, pg_off);
        }

        phys_stream_t stream = {
            .lock = PTHREAD_MUTEX_INITIALIZER,
            .cv = PTHREAD_COND_INITIALIZER,
            .slot = { { .data = first_buf }, { .data = second_buf } },
            .mem_fd = mem_fd,
            .sma_cache_fd = sma_cfd,
            .phys_addr = phys_addr,
            .full_map = mapped,
            .delta = delta,
            .len = len,
            .fence = fence,
        };
        pthread_t writer, crc_worker;
        int threaded = second_buf && len != 0U &&
                       stream_start_workers(&stream, need_crc, &writer, &crc_worker) == 0;

        size_t last_evict = 0U;
        size_t index = 0U;
        rc = 0;
        for (size_t done = 0U; done < len; index ^= 1U) {
            phys_stream_slot_t *slot = &stream.slot[threaded ? index : 0U];
            if (threaded) {
                pthread_mutex_lock(&stream.lock);
                while (slot->readers_left != 0U && stream.abort_rc == 0) {
                    pthread_cond_wait(&stream.cv, &stream.lock);
                }
                rc = stream.abort_rc;
                pthread_mutex_unlock(&stream.lock);
                if (rc != 0) break;
            }

            size_t want = len - done;
            if (want > PHYS_MMAP_CHUNK_BYTES) want = PHYS_MMAP_CHUNK_BYTES;
            uint64_t read_start = monotonic_ms();
            rc = read_all(fd, slot->data, want);
            total_rd_ms += (uint32_t)(monotonic_ms() - read_start);
            if (rc == 0 && len >= 64U && (sma_cfd >= 0 || out_spot != NULL)) {
                for (int si = 0; si < 3; si++) {
                    size_t s0 = spot_off[si];
                    size_t s1 = s0 + 64U;
                    size_t lo = (done > s0) ? done : s0;
                    size_t hi = (done + want < s1) ? (done + want) : s1;
                    if (lo < hi) {
                        memcpy(spot_ref[si] + (lo - s0),
                               (const uint8_t *)slot->data + (lo - done),
                               hi - lo);
                    }
                }
            }
            if (threaded) {
                pthread_mutex_lock(&stream.lock);
                if (stream.abort_rc == 0) {
                    if (rc != 0) {
                        stream.abort_rc = rc;
                    } else {
                        slot->offset = done;
                        slot->len = want;
                        slot->readers_left = need_crc ? 2U : 1U;
                    }
                }
                rc = stream.abort_rc;
                pthread_cond_broadcast(&stream.cv);
                pthread_mutex_unlock(&stream.lock);
            } else if (rc == 0) {
                rc = stream_write_chunk(&stream, slot->data, done, want);
                if (rc == 0 && need_crc) stream.crc = crc32_update(stream.crc, slot->data, want);
            }
            if (rc != 0) break;
            done += want;
            if ((done - last_evict) >= (4U * 1024U * 1024U)) {
                (void)posix_fadvise(fd, file_off + (off_t)last_evict,
                                    (off_t)(done - last_evict), POSIX_FADV_DONTNEED);
                last_evict = done;
            }
        }
        if (threaded) {
            pthread_join(writer, NULL);
            if (need_crc) pthread_join(crc_worker, NULL);
            rc = stream.abort_rc;
        }
        pthread_cond_destroy(&stream.cv);
        pthread_mutex_destroy(&stream.lock);
        if (stream.full_map != MAP_FAILED) {
            __sync_synchronize();
            if (munmap(stream.full_map, map_len) != 0 && rc == 0) rc = -1;
        }
        if (sma_cfd >= 0) close(sma_cfd);

        if (rc == 0 && sma_cfd >= 0) {
            int sc = verify_phys_spotcheck(mem_fd, phys_addr, spot_off, spot_ref, fence);
            if (sc == -2) rc = -2;
            else if (sc != 0) rc = -3;
        }

        if (rc == -3 && sma_cfd >= 0) {
            /* Do NOT overwrite or reuse the same PA in this RTOS epoch if cached flush/spotcheck
             * failed after dirty writes; disable cached SMA permanently and persist PA taint. */
            record_sma_taint(fence, phys_addr);
            log_msg("ONDEMAND SMA_CACHED FAILED pa=0x%08x; disabled cached SMA and tainted PA",
                    phys_addr);
            rc = -1;
        }
        final_crc = stream.crc;
        used_cached = (sma_cfd >= 0 && rc == 0) ? 1 : 0;
    }

    free(second_buf);
    free(first_buf);
    if (rc == 0 && got_st0 && fstat(fd, &st1) == 0 && stat_meta_eq(&st0, &st1)) {
        if (out_st) *out_st = st1;
        if (out_st_stable) *out_st_stable = 1;
    }
    (void)posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED);
    close(fd);
    if (rc == 0 && out_crc32) *out_crc32 = final_crc;
    if (rc == 0 && out_spot && len >= 64U) memcpy(out_spot, spot_ref, sizeof(spot_ref));
    if (out_rd_ms) *out_rd_ms = total_rd_ms;
    if (out_cached) *out_cached = used_cached;
    return rc;
}

/* Read strip [y0 .. y0+rows-1] of uint16_t accum either from DDR3 PA (accum_pa != 0)
 * or from an open file descriptor (in_fd >= 0). */
static int read_accum_strip(int mem_fd, uint32_t accum_pa, int in_fd,
                            uint32_t y0, uint32_t rows, uint32_t width,
                            uint16_t *dst_u16, const phys_fence_t *fence) {
    if (fence_tripped(fence)) return -2;
    size_t byte_off = (size_t)y0 * (size_t)width * sizeof(uint16_t);
    size_t byte_len = (size_t)rows * (size_t)width * sizeof(uint16_t);
    if (accum_pa != 0U) {
        return copy_from_phys(mem_fd, accum_pa + (uint32_t)byte_off, (uint8_t *)dst_u16, byte_len, fence);
    }
    if (lseek(in_fd, (off_t)byte_off, SEEK_SET) != (off_t)byte_off) return -1;
    return read_all(in_fd, dst_u16, byte_len);
}

/* Streaming two-pass Master Bias builder + atomic writer:
 *   Pass 1 (1.81 MiB RAM): 64-row strips -> exact 4x65536 Bayer median + light-leak guard
 *   Pass 2 (1.53 MiB RAM): 64-row strips -> zero-mean Q4 + 512, 14-bit pack, CRC32, write tmp
 *   Optionally invokes on_accum_done(cb_arg) right after Pass 2 finishes reading accum_pa
 *   so RTOS can free CAP_MEM immediately before eMMC fsync/rename! */
static int open_verified_bias_file_header(const char *path, bias_file_hdr_t *out_hdr,
                                          struct stat *out_st, char *errbuf, size_t errlen);
static int verify_bias_payload_on_fd(int fd, const bias_file_hdr_t *h, const struct stat *st0,
                                     int evict_cache, struct stat *out_st, int *out_st_stable,
                                     char *errbuf, size_t errlen);

static int build_and_save_master_bias_streaming(
    int mem_fd, uint32_t accum_pa, int in_fd,
    uint32_t width, uint32_t height, uint32_t stride,
    uint32_t bayer, uint32_t cal_frames, uint32_t damp_ga, uint32_t damp_dsh,
    const char *out_dir, const char *tmp_path, const char *dst_path,
    const phys_fence_t *fence, void (*on_accum_done)(void *), void *cb_arg,
    bias_file_hdr_t *out_hdr, char *errbuf, size_t errlen)
{
    if (width != BIAS_WIDTH || height != BIAS_HEIGHT || stride != BIAS_STRIDE) {
        snprintf(errbuf, errlen, "bad_dim %ux%u/%u", width, height, stride);
        return -1;
    }
    if (cal_frames == 0U || cal_frames > 32U) {
        snprintf(errbuf, errlen, "bad_frames %u", cal_frames);
        return -1;
    }
    if (damp_dsh > 4U) damp_dsh = 4U;
    uint32_t cal_gain_q12 = damp_ga << damp_dsh;
    if (cal_gain_q12 < 2048U || cal_gain_q12 > 32768U) {
        snprintf(errbuf, errlen, "bad_cal_gain ga=%u dsh=%u q12=%u", damp_ga, damp_dsh, cal_gain_q12);
        return -1;
    }

    uint16_t *in_strip = (uint16_t *)malloc((size_t)STREAM_STRIP_ROWS * width * sizeof(uint16_t));
    uint32_t *hist     = (uint32_t *)calloc(4U * 65536U, sizeof(uint32_t));
    if (!in_strip || !hist) {
        free(in_strip);
        free(hist);
        snprintf(errbuf, errlen, "oom_pass1");
        return -1;
    }

    /* Pass 1: exact 65536-bin per-Bayer-phase histogram + 8x8 spatial block means (0 div in inner loop) */
    uint64_t blk_sum[8][8];
    uint64_t blk_cnt[8][8];
    memset(blk_sum, 0, sizeof(blk_sum));
    memset(blk_cnt, 0, sizeof(blk_cnt));
    uint32_t bw = width >> 3U; /* 6496 / 8 = 812 (exact) */
    if (bw < 2U) bw = 2U;
    for (uint32_t y0 = 0U; y0 < height; y0 += STREAM_STRIP_ROWS) {
        uint32_t rows = height - y0;
        if (rows > STREAM_STRIP_ROWS) rows = STREAM_STRIP_ROWS;
        int read_rc = read_accum_strip(mem_fd, accum_pa, in_fd, y0, rows, width, in_strip, fence);
        if (read_rc != 0) {
            int e = errno;
            free(hist);
            free(in_strip);
            if (read_rc == -2) snprintf(errbuf, errlen, "rtos_reset_mid_read");
            else snprintf(errbuf, errlen, "read_pass1 y=%u errno=%d", y0, e);
            return -1;
        }
        for (uint32_t r = 0U; r < rows; r++) {
            uint32_t y = y0 + r;
            uint32_t yb = (y * 8U) / height;
            if (yb > 7U) yb = 7U;
            const uint16_t *row = in_strip + (size_t)r * width;
            uint32_t *h_even = hist + (((y & 1U) << 1) + 0U) * 65536U;
            uint32_t *h_odd  = hist + (((y & 1U) << 1) + 1U) * 65536U;
            uint32_t xb = 0U;
            uint32_t next_x = bw;
            uint64_t bsum = 0U;
            uint32_t bcnt = 0U;
            for (uint32_t x = 0U; x < width; x += 2U) {
                if (x >= next_x && xb < 7U) {
                    blk_sum[yb][xb] += bsum;
                    blk_cnt[yb][xb] += bcnt;
                    bsum = 0U;
                    bcnt = 0U;
                    xb++;
                    next_x += bw;
                }
                uint16_t ve = row[x];
                uint16_t vo = row[x + 1U];
                h_even[ve]++;
                h_odd[vo]++;
                bsum += (uint32_t)ve + (uint32_t)vo;
                bcnt += 2U;
            }
            blk_sum[yb][xb] += bsum;
            blk_cnt[yb][xb] += bcnt;
        }
    }

    uint32_t tot_ch  = (width * height) / 4U;
    uint32_t half_ch = tot_ch / 2U;
    uint32_t thr_p95 = (uint32_t)(((uint64_t)tot_ch * 19ULL) / 20ULL);
    uint32_t thr_p99 = (uint32_t)(((uint64_t)tot_ch * 99ULL) / 100ULL);
    uint16_t med_q4[4] = {0, 0, 0, 0};
    uint16_t p95_q4[4] = {0, 0, 0, 0};
    uint16_t p99_q4[4] = {0, 0, 0, 0};
    for (uint32_t c = 0U; c < 4U; c++) {
        const uint32_t *hc = hist + c * 65536U;
        uint32_t acc = 0U;
        int got50 = 0, got95 = 0, got99 = 0;
        for (uint32_t v = 0U; v < 65536U; v++) {
            acc += hc[v];
            if (!got50 && acc >= half_ch) { med_q4[c] = (uint16_t)v; got50 = 1; }
            if (!got95 && acc >= thr_p95) { p95_q4[c] = (uint16_t)v; got95 = 1; }
            if (!got99 && acc >= thr_p99) { p99_q4[c] = (uint16_t)v; got99 = 1; break; }
        }
    }
    free(hist);
    hist = NULL;

    /* Compute 5 silicon-calibrated dark-frame quality metrics (all in Q4 16-frame sum units):
     *   1) Per-channel median in [96*N, 131*N] (real NX1 dark = 124.5..127.0 ADU/frame)
     *   2) Inter-Bayer channel spread <= 3*N   (real NX1 dark = 0.6..1.6 ADU/frame; light has color!)
     *   3) 8-strip vertical span      <= 6*N   (real NX1 dark = 0.5..0.7 ADU/frame)
     *   4) 8x8 per-col vertical span  <= 10*N  (immune to vertical banding; real dark = 2.6 ADU/frame)
     *   5) High tail p95-p50 <= 25*N & p99-p50 <= 45*N (catches localized 2-5% bright light spots!) */
    uint32_t med_min = med_q4[0], med_max = med_q4[0];
    uint32_t max_p95d = 0U, max_p99d = 0U;
    for (uint32_t c = 0U; c < 4U; c++) {
        if (med_q4[c] < med_min) med_min = med_q4[c];
        if (med_q4[c] > med_max) med_max = med_q4[c];
        uint32_t d95 = (p95_q4[c] > med_q4[c]) ? (uint32_t)(p95_q4[c] - med_q4[c]) : 0U;
        uint32_t d99 = (p99_q4[c] > med_q4[c]) ? (uint32_t)(p99_q4[c] - med_q4[c]) : 0U;
        if (d95 > max_p95d) max_p95d = d95;
        if (d99 > max_p99d) max_p99d = d99;
    }
    uint32_t ch_span = med_max - med_min;

    uint32_t yb_min = 0xffffffffU, yb_max = 0U;
    uint32_t yb_q4[8] = {0};
    for (uint32_t yb = 0U; yb < 8U; yb++) {
        uint64_t ys = 0U, yc = 0U;
        for (uint32_t xb = 0U; xb < 8U; xb++) {
            ys += blk_sum[yb][xb];
            yc += blk_cnt[yb][xb];
        }
        uint32_t m = (yc > 0U) ? (uint32_t)(ys / yc) : 0U;
        yb_q4[yb] = m;
        if (m < yb_min) yb_min = m;
        if (m > yb_max) yb_max = m;
    }
    uint32_t yb_span = (yb_max >= yb_min) ? (yb_max - yb_min) : 0U;

    uint32_t cy_span = 0U;
    for (uint32_t xb = 0U; xb < 8U; xb++) {
        uint32_t cmin = 0xffffffffU, cmax = 0U;
        for (uint32_t yb = 0U; yb < 8U; yb++) {
            uint32_t m = (blk_cnt[yb][xb] > 0U) ? (uint32_t)(blk_sum[yb][xb] / blk_cnt[yb][xb]) : 0U;
            if (m < cmin) cmin = m;
            if (m > cmax) cmax = m;
        }
        if (cmax >= cmin && (cmax - cmin) > cy_span) cy_span = cmax - cmin;
    }

    const char *ll_reason = NULL;
    if (med_min < 96U * cal_frames || med_max > 131U * cal_frames) {
        ll_reason = "light_leak_med";
    } else if (ch_span > 3U * cal_frames) {
        ll_reason = "light_leak_ch";
    } else if (yb_span > 6U * cal_frames) {
        ll_reason = "light_leak_yband";
    } else if (cy_span > 10U * cal_frames) {
        ll_reason = "light_leak_spatial";
    } else if (max_p95d > 25U * cal_frames || max_p99d > 45U * cal_frames) {
        ll_reason = "light_leak_tail";
    }

    if (accum_pa != 0U) {
        log_msg("DARK CHECK (n=%u): med=[%u,%u,%u,%u] ch_sp=%u yb_sp=%u cy_sp=%u p95d=%u p99d=%u yband=[%u,%u,%u,%u,%u,%u,%u,%u] verdict=%s",
                cal_frames, med_q4[0], med_q4[1], med_q4[2], med_q4[3],
                ch_span, yb_span, cy_span, max_p95d, max_p99d,
                yb_q4[0], yb_q4[1], yb_q4[2], yb_q4[3], yb_q4[4], yb_q4[5], yb_q4[6], yb_q4[7],
                ll_reason ? ll_reason : "PASS");
    }

    if (ll_reason != NULL) {
        free(in_strip);
        snprintf(errbuf, errlen,
                 "%s n=%u med=[%u,%u,%u,%u] ch_sp=%u yb_sp=%u cy_sp=%u p95d=%u p99d=%u",
                 ll_reason, cal_frames, med_q4[0], med_q4[1], med_q4[2], med_q4[3],
                 ch_span, yb_span, cy_span, max_p95d, max_p99d);
        return -1;
    }

    /* Pass 2: normalize N-frame sum -> exact Q4 (BIAS_STORED_SCALE=16) with symmetric
     * rounding, pack 14-bit + CRC32 directly to tmp file (peak RAM = 1.53 MiB!). */
    uint8_t *pk_strip = (uint8_t *)malloc((size_t)STREAM_STRIP_ROWS * stride);
    if (!pk_strip) {
        free(in_strip);
        snprintf(errbuf, errlen, "oom_pass2");
        return -1;
    }

    if (out_dir && out_dir[0] != '\0') {
        if (mkdir(out_dir, 0755) != 0 && errno != EEXIST) {
            int e = errno;
            free(pk_strip);
            free(in_strip);
            snprintf(errbuf, errlen, "mkdir(%s) errno=%d", out_dir, e);
            return -1;
        }
    }

    int atomic_publish = (dst_path && strcmp(tmp_path, dst_path) != 0);
    int ofd = -1;
    if (atomic_publish) {
        struct stat tst, dst;
        if (stat(tmp_path, &tst) == 0 && stat(dst_path, &dst) == 0 &&
            tst.st_dev == dst.st_dev && tst.st_ino == dst.st_ino) {
            free(pk_strip);
            free(in_strip);
            snprintf(errbuf, errlen, "tmp_aliases_dst");
            return -1;
        }
        (void)unlink(tmp_path);
        ofd = open(tmp_path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0644);
    } else {
        ofd = open(tmp_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    }
    if (ofd < 0) {
        int e = errno;
        free(pk_strip);
        free(in_strip);
        snprintf(errbuf, errlen, "open(%s) errno=%d", tmp_path, e);
        return -1;
    }

    bias_file_hdr_t hdr;
    memset(&hdr, 0, sizeof(hdr));
    if (write_all(ofd, &hdr, sizeof(hdr)) != 0) {
        int e = errno;
        close(ofd);
        unlink(tmp_path);
        free(pk_strip);
        free(in_strip);
        snprintf(errbuf, errlen, "write_hdr0 errno=%d", e);
        return -1;
    }

    const uint32_t ngroups        = width >> 2U;
    const uint32_t row_data_bytes = ngroups * 7U;
    const uint32_t row_pad_bytes  = stride - row_data_bytes;
    uint32_t payload_crc = 0U;
    const int32_t cf_i32   = (int32_t)cal_frames;
    const int32_t half_i32 = (int32_t)(cal_frames >> 1);

    for (uint32_t y0 = 0U; y0 < height; y0 += STREAM_STRIP_ROWS) {
        uint32_t rows = height - y0;
        if (rows > STREAM_STRIP_ROWS) rows = STREAM_STRIP_ROWS;
        int read_rc = read_accum_strip(mem_fd, accum_pa, in_fd, y0, rows, width, in_strip, fence);
        if (read_rc != 0) {
            int e = errno;
            close(ofd);
            unlink(tmp_path);
            free(pk_strip);
            free(in_strip);
            if (read_rc == -2) snprintf(errbuf, errlen, "rtos_reset_mid_read");
            else snprintf(errbuf, errlen, "read_pass2 y=%u errno=%d", y0, e);
            return -1;
        }
        for (uint32_t r = 0U; r < rows; r++) {
            uint32_t y = y0 + r;
            const uint16_t *src = in_strip + (size_t)r * width;
            uint8_t *dst        = pk_strip + (size_t)r * stride;
            int32_t m_even = (int32_t)med_q4[((y & 1U) << 1) + 0U];
            int32_t m_odd  = (int32_t)med_q4[((y & 1U) << 1) + 1U];

            for (uint32_t g = 0U; g < ngroups; g++) {
                int32_t d0 = (int32_t)src[0] - m_even;
                int32_t d1 = (int32_t)src[1] - m_odd;
                int32_t d2 = (int32_t)src[2] - m_even;
                int32_t d3 = (int32_t)src[3] - m_odd;
                src += 4;

                if (cal_frames == (BIAS_STORED_SCALE << 1)) {
                    d0 = (d0 >= 0) ? ((d0 + 1) >> 1) : -(((-d0) + 1) >> 1);
                    d1 = (d1 >= 0) ? ((d1 + 1) >> 1) : -(((-d1) + 1) >> 1);
                    d2 = (d2 >= 0) ? ((d2 + 1) >> 1) : -(((-d2) + 1) >> 1);
                    d3 = (d3 >= 0) ? ((d3 + 1) >> 1) : -(((-d3) + 1) >> 1);
                } else if (cal_frames != BIAS_STORED_SCALE) {
                    int32_t s0 = d0 * (int32_t)BIAS_STORED_SCALE;
                    int32_t s1 = d1 * (int32_t)BIAS_STORED_SCALE;
                    int32_t s2 = d2 * (int32_t)BIAS_STORED_SCALE;
                    int32_t s3 = d3 * (int32_t)BIAS_STORED_SCALE;
                    d0 = (s0 >= 0) ? ((s0 + half_i32) / cf_i32) : -(((-s0) + half_i32) / cf_i32);
                    d1 = (s1 >= 0) ? ((s1 + half_i32) / cf_i32) : -(((-s1) + half_i32) / cf_i32);
                    d2 = (s2 >= 0) ? ((s2 + half_i32) / cf_i32) : -(((-s2) + half_i32) / cf_i32);
                    d3 = (s3 >= 0) ? ((s3 + half_i32) / cf_i32) : -(((-s3) + half_i32) / cf_i32);
                }

                int32_t p0 = d0 + (int32_t)BIAS_BASE_PEDESTAL;
                int32_t p1 = d1 + (int32_t)BIAS_BASE_PEDESTAL;
                int32_t p2 = d2 + (int32_t)BIAS_BASE_PEDESTAL;
                int32_t p3 = d3 + (int32_t)BIAS_BASE_PEDESTAL;

                if (p0 < 0) p0 = 0; else if (p0 > 16383) p0 = 16383;
                if (p1 < 0) p1 = 0; else if (p1 > 16383) p1 = 16383;
                if (p2 < 0) p2 = 0; else if (p2 > 16383) p2 = 16383;
                if (p3 < 0) p3 = 0; else if (p3 > 16383) p3 = 16383;

                uint32_t u0 = (uint32_t)p0;
                uint32_t u1 = (uint32_t)p1;
                uint32_t u2 = (uint32_t)p2;
                uint32_t u3 = (uint32_t)p3;

                dst[0] = (uint8_t)(u0 & 0xffU);
                dst[1] = (uint8_t)(((u0 >> 8) & 0x3fU) | ((u1 & 0x03U) << 6));
                dst[2] = (uint8_t)((u1 >> 2) & 0xffU);
                dst[3] = (uint8_t)(((u1 >> 10) & 0x0fU) | ((u2 & 0x0fU) << 4));
                dst[4] = (uint8_t)((u2 >> 4) & 0xffU);
                dst[5] = (uint8_t)(((u2 >> 12) & 0x03U) | ((u3 & 0x3fU) << 2));
                dst[6] = (uint8_t)((u3 >> 6) & 0xffU);
                dst += 7;
            }
            if (row_pad_bytes > 0U) {
                memset(dst, 0, row_pad_bytes);
            }
        }
        size_t chunk_bytes = (size_t)rows * stride;
        payload_crc = crc32_update(payload_crc, pk_strip, chunk_bytes);
        if (write_all(ofd, pk_strip, chunk_bytes) != 0) {
            int e = errno;
            close(ofd);
            unlink(tmp_path);
            free(pk_strip);
            free(in_strip);
            snprintf(errbuf, errlen, "write_strip y=%u errno=%d", y0, e);
            return -1;
        }
    }

    free(pk_strip);
    free(in_strip);

    if (fence_tripped(fence)) {
        close(ofd);
        unlink(tmp_path);
        snprintf(errbuf, errlen, "rtos_reset_mid_read");
        return -1;
    }

    /* Done reading accum_pa in DDR3 — let RTOS free CAP_MEM immediately! */
    if (on_accum_done) {
        on_accum_done(cb_arg);
    }

    hdr.magic         = BIAS_FILE_MAGIC;
    hdr.version       = BIAS_FILE_VERSION;
    hdr.width         = width;
    hdr.height        = height;
    hdr.stride        = stride;
    hdr.bayer         = bayer & 3U;
    hdr.base_pedestal = BIAS_BASE_PEDESTAL;
    hdr.cal_frames    = BIAS_STORED_SCALE; /* Payload is normalized to exact Q4 (16x) */
    hdr.cal_gain_q12  = cal_gain_q12;
    hdr.cal_damp_ga   = damp_ga;
    hdr.cal_damp_dsh  = damp_dsh;
    hdr.payload_crc32 = payload_crc;
    for (uint32_t c = 0U; c < 4U; c++) {
        hdr.med_q4[c] = (uint16_t)(((uint32_t)med_q4[c] * BIAS_STORED_SCALE + (cal_frames >> 1)) / cal_frames);
    }
    hdr.hdr_crc32     = bias_hdr_crc(&hdr);
    hdr.reserved      = cal_frames; /* True averaged dark frame count (e.g. 32) */

    if (lseek(ofd, 0, SEEK_SET) != 0 ||
        write_all(ofd, &hdr, sizeof(hdr)) != 0 ||
        fsync(ofd) != 0) {
        int e = errno;
        close(ofd);
        unlink(tmp_path);
        snprintf(errbuf, errlen, "write_hdr/fsync errno=%d", e);
        return -1;
    }
    close(ofd);

    if (dst_path && strcmp(tmp_path, dst_path) != 0) {
        /* Read back & CRC32-verify tmp_path BEFORE rename so existing dst_path is never overwritten on error. */
        bias_file_hdr_t vh;
        struct stat vst0;
        int vfd = open_verified_bias_file_header(tmp_path, &vh, &vst0, errbuf, errlen);
        if (vfd < 0) {
            unlink(tmp_path);
            return -1;
        }
        int vrc = (vh.payload_crc32 != hdr.payload_crc32)
                  ? (snprintf(errbuf, errlen, "tmp_crc_hdr_mismatch"), -1)
                  : verify_bias_payload_on_fd(vfd, &vh, &vst0, 0, NULL, NULL, errbuf, errlen);
        close(vfd);
        if (vrc != 0) {
            unlink(tmp_path);
            return -1;
        }
        if (rename(tmp_path, dst_path) != 0) {
            int e = errno;
            unlink(tmp_path);
            snprintf(errbuf, errlen, "rename errno=%d", e);
            return -1;
        }
        if (out_dir && out_dir[0] != '\0' && fsync_dir(out_dir) != 0) {
            int e = errno;
            snprintf(errbuf, errlen, "fsync_dir errno=%d", e);
            return -1;
        }
    }

    if (out_hdr) *out_hdr = hdr;
    return 0;
}

static int open_verified_bias_file_header(const char *path, bias_file_hdr_t *out_hdr,
                                          struct stat *out_st, char *errbuf, size_t errlen) {
    int fd = open(path, O_RDONLY | O_NONBLOCK);
    if (fd < 0) {
        if (errno == ENOENT || errno == ENOTDIR) snprintf(errbuf, errlen, "missing");
        else snprintf(errbuf, errlen, "open errno=%d", errno);
        return -1;
    }
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        snprintf(errbuf, errlen, "missing");
        goto failed;
    }
    if (st.st_size != (off_t)(sizeof(bias_file_hdr_t) + BIAS_RAW_BYTES)) {
        snprintf(errbuf, errlen, "bad_size %llu", (unsigned long long)st.st_size);
        goto failed;
    }
    bias_file_hdr_t h;
    if (read_all(fd, &h, sizeof(h)) != 0) {
        snprintf(errbuf, errlen, "read_hdr");
        goto failed;
    }
    if (h.magic != BIAS_FILE_MAGIC || h.version != BIAS_FILE_VERSION ||
        h.width != BIAS_WIDTH || h.height != BIAS_HEIGHT || h.stride != BIAS_STRIDE ||
        h.base_pedestal == 0U || h.cal_frames == 0U || h.cal_gain_q12 == 0U) {
        snprintf(errbuf, errlen, "bad_hdr_fields magic=0x%08x", h.magic);
        goto failed;
    }
    if (bias_hdr_crc(&h) != h.hdr_crc32) {
        snprintf(errbuf, errlen, "bad_hdr_crc");
        goto failed;
    }
    *out_hdr = h;
    if (out_st) *out_st = st;
    return fd;

failed:
    close(fd);
    return -1;
}

static int verify_bias_file_header(const char *path, bias_file_hdr_t *out_hdr,
                                   char *errbuf, size_t errlen) {
    int fd = open_verified_bias_file_header(path, out_hdr, NULL, errbuf, errlen);
    if (fd < 0) return -1;
    close(fd);
    return 0;
}

static int verify_bias_payload_on_fd(int fd, const bias_file_hdr_t *h, const struct stat *st0, int evict_cache,
                                     struct stat *out_st, int *out_st_stable,
                                     char *errbuf, size_t errlen) {
    if (out_st_stable) *out_st_stable = 0;
    const size_t chunk_bytes = 1048576U;
    uint8_t *chunk = (uint8_t *)malloc(chunk_bytes);
    if (!chunk) {
        snprintf(errbuf, errlen, "oom_verify");
        return -1;
    }
    (void)posix_fadvise(fd, 0, 0, POSIX_FADV_SEQUENTIAL);
    uint32_t crc = 0U;
    size_t rem = BIAS_RAW_BYTES;
    while (rem > 0) {
        size_t want = (rem > chunk_bytes) ? chunk_bytes : rem;
        if (read_all(fd, chunk, want) != 0) {
            free(chunk);
            snprintf(errbuf, errlen, "read_chunk");
            return -1;
        }
        crc = crc32_update(crc, chunk, want);
        rem -= want;
    }
    free(chunk);
    if (crc != h->payload_crc32) {
        snprintf(errbuf, errlen, "bad_payload_crc got=0x%08x exp=0x%08x", crc, h->payload_crc32);
        return -1;
    }
    struct stat st1;
    if (st0 && fstat(fd, &st1) == 0 && stat_meta_eq(st0, &st1)) {
        if (out_st) *out_st = st1;
        if (out_st_stable) *out_st_stable = 1;
    }
    if (evict_cache != 0) (void)posix_fadvise(fd, 0, 0, POSIX_FADV_DONTNEED);
    return 0;
}

/* Validate header + payload CRC32 of master_bias_14b.bin in 1 MiB chunks. */
static int load_and_verify_bias_file(const char *path, bias_file_hdr_t *out_hdr,
                                     char *errbuf, size_t errlen) {
    bias_file_hdr_t h;
    struct stat st0;
    int fd = open_verified_bias_file_header(path, &h, &st0, errbuf, errlen);
    if (fd < 0) return -1;
    int rc = verify_bias_payload_on_fd(fd, &h, &st0, 1, NULL, NULL, errbuf, errlen);
    close(fd);
    if (rc != 0) return -1;
    if (out_hdr) *out_hdr = h;
    return 0;
}

/* ============================================================================
 * Physical Memory & SMA Buffer Management (Zero 50 MiB RAM allocations!)
 * ============================================================================ */
typedef struct {
    int mem_fd;
    void *mbox_page;
    volatile bias_cal_mailbox_t *vm;

    int sma_fd;
    int sma_unavailable;
    uint32_t buf_mode;       /* BIAS_BUF_NONE / SMA_RESIDENT / CAP_ONDEMAND */
    uint32_t sma_pa;         /* non-zero when SMA_RESIDENT */
    bias_file_hdr_t active_hdr;
    int enabled;
    int file_valid;
    int verified_valid;
    struct stat verified_st;
    int spot_valid;
    uint32_t spot_crc32;
    uint8_t spot_ref[3][64];
    uint32_t bias_gen;       /* incremented whenever Master Bias file changes */
    uint32_t last_crc32;
    uint32_t acked_epoch;
    uint32_t last_load_seq;
    uint32_t cal_seq;
} daemon_ctx_t;

static void invalidate_verified_cache(daemon_ctx_t *ctx) {
    ctx->verified_valid = 0;
    ctx->spot_valid     = 0;
}

static void record_verified_stat(daemon_ctx_t *ctx, const struct stat *st, int stable,
                                 const bias_file_hdr_t *hdr) {
    if (stable && st && S_ISREG(st->st_mode)) {
        if (hdr && ctx->spot_valid && ctx->spot_crc32 != hdr->payload_crc32) {
            ctx->spot_valid = 0;
        }
        ctx->verified_valid = 1;
        ctx->verified_st    = *st;
        if (hdr) ctx->active_hdr = *hdr;
    } else {
        invalidate_verified_cache(ctx);
    }
}

/* Single-fd TOCTOU-free verify: ~0.2 ms when same-fd before/after fstat matches full
 * (dev/ino/size/ns-mtime/ns-ctime) verified cache; full slicing-by-8 CRC32 on the same fd otherwise. */
static int verify_bias_file_cached(daemon_ctx_t *ctx, const char *path,
                                   bias_file_hdr_t *out_hdr, char *errbuf, size_t errlen) {
    bias_file_hdr_t h;
    struct stat st0, st1;
    int fd = open_verified_bias_file_header(path, &h, &st0, errbuf, errlen);
    if (fd < 0) {
        invalidate_verified_cache(ctx);
        return -1;
    }
    if (ctx->verified_valid &&
        stat_meta_eq(&st0, &ctx->verified_st) &&
        h.payload_crc32 == ctx->active_hdr.payload_crc32 &&
        fstat(fd, &st1) == 0 && stat_meta_eq(&st0, &st1)) {
        close(fd);
        if (out_hdr) *out_hdr = h;
        return 0;
    }
    int stable = 0;
    int rc = verify_bias_payload_on_fd(fd, &h, &st0, 0, &st1, &stable, errbuf, errlen);
    close(fd);
    if (rc != 0) {
        invalidate_verified_cache(ctx);
        return -1;
    }
    record_verified_stat(ctx, &st1, stable, &h);
    if (out_hdr) *out_hdr = h;
    return 0;
}

static void bump_bias_gen(daemon_ctx_t *ctx, int force) {
    if (force || ctx->bias_gen == 0U || ctx->active_hdr.payload_crc32 != ctx->last_crc32) {
        ctx->bias_gen++;
        if (ctx->bias_gen == 0U) ctx->bias_gen = 1U;
        ctx->last_crc32 = ctx->active_hdr.payload_crc32;
    }
}

static void bump_bias_gen_past_rtos(daemon_ctx_t *ctx) {
    if (!ctx->vm) return;
    uint32_t res_gen = ctx->vm->res_cap_gen;
    if (res_gen != 0U && ctx->bias_gen == res_gen) {
        if (++ctx->bias_gen == 0U) ctx->bias_gen = 1U;
    }
}

static int rtos_epoch_changed(const daemon_ctx_t *ctx) {
    uint32_t epoch = ctx->vm->rtos_boot_epoch;
    return (ctx->acked_epoch != 0U) ? (epoch != ctx->acked_epoch) : (epoch != 0U);
}

static int load_request_still_owned(const daemon_ctx_t *ctx, uint32_t req, uint32_t pa) {
    __sync_synchronize();
    if (rtos_epoch_changed(ctx)) return 0;
    return ctx->vm->load_req_seq == req &&
           ctx->vm->load_req_pa == pa &&
           ctx->vm->res_cap_pa == pa &&
           ctx->vm->res_cap_gen == 0U &&
           ctx->vm->res_cap_pending_gen == ctx->bias_gen;
}

static int complete_load_request(daemon_ctx_t *ctx, uint32_t req, uint32_t status) {
    if (rtos_epoch_changed(ctx)) return -1;
    ctx->vm->load_status = status;
    __sync_synchronize();
    if (rtos_epoch_changed(ctx)) return -1;
    ctx->vm->load_done_seq = req;
    __sync_synchronize();
    ctx->last_load_seq = req;
    return 0;
}

static int complete_load_request_owned(daemon_ctx_t *ctx, uint32_t req, uint32_t pa, uint32_t status) {
    if (status == 0U && !load_request_still_owned(ctx, req, pa)) return -1;
    if (rtos_epoch_changed(ctx)) return -1;
    ctx->vm->load_status = status;
    __sync_synchronize();
    if (status == 0U && !load_request_still_owned(ctx, req, pa)) return -1;
    if (rtos_epoch_changed(ctx)) return -1;
    ctx->vm->load_done_seq = req;
    __sync_synchronize();
    ctx->last_load_seq = req;
    return 0;
}

static void clear_mailbox_handshake(daemon_ctx_t *ctx) {
    ctx->vm->bias_ready    = 0U;
    ctx->vm->load_done_seq = 0U;
    ctx->vm->load_status   = 0U;
    ctx->vm->cal_cmd       = BIAS_CAL_CMD_IDLE;
    __sync_synchronize();
    ctx->last_load_seq = 0U;
}

static void release_bias_buffers(daemon_ctx_t *ctx) {
    if (ctx->vm) {
        ctx->vm->bias_ready    = 0U;
        ctx->vm->bias_buf_mode = BIAS_BUF_NONE;
        ctx->vm->bias_pa       = 0U;
        ctx->vm->bias_gen      = 0U;
        __sync_synchronize();
    }
    if (ctx->sma_pa != 0U && ctx->sma_fd >= 0) {
        unsigned int pa = ctx->sma_pa;
        (void)ioctl(ctx->sma_fd, SMA_FREE_PHYS, &pa);
        ctx->sma_pa = 0U;
    }
    ctx->buf_mode = BIAS_BUF_NONE;
}

enum { SMA_LOAD_CRC_ERR = -2 };

static int try_alloc_sma_and_load_file(daemon_ctx_t *ctx, const char *path) {
    const char *no_sma = getenv("NX1_BIAS_NO_SMA");
    if (no_sma && strcmp(no_sma, "1") == 0) return -1;
    if (ctx->mem_fd < 0 || ctx->sma_unavailable) return -1;

    if (ctx->sma_fd < 0) {
        ctx->sma_fd = open(g_sma_dev(), O_RDWR | O_SYNC);
        if (ctx->sma_fd < 0) {
            ctx->sma_unavailable = 1;
            return -1;
        }
    }
    unsigned int reg_sz = 0, used_sz = 0;
    if (ioctl(ctx->sma_fd, SMA_GET_REGION_SIZE, &reg_sz) != 0 ||
        ioctl(ctx->sma_fd, SMA_GET_ALLOCATED_SIZE, &used_sz) != 0) {
        ctx->sma_unavailable = 1;
        return -1;
    }
    if (reg_sz <= used_sz || (reg_sz - used_sz) < (BIAS_RAW_BYTES + SMA_MIN_HEADROOM_BYTES)) {
        ctx->sma_unavailable = 1;
        log_msg("SMA free %u B < %u B required; using CAP_ONDEMAND file-streaming fallback",
                (reg_sz > used_sz) ? (reg_sz - used_sz) : 0U,
                BIAS_RAW_BYTES + SMA_MIN_HEADROOM_BYTES);
        return -1;
    }
    struct sma_buf_info info;
    info.addr = 0U;
    info.size = BIAS_RAW_BYTES;
    if (ioctl(ctx->sma_fd, SMA_ALLOC, &info) != 0 || info.addr == 0U) {
        log_msg("SMA_ALLOC(%u) failed errno=%d; using CAP_ONDEMAND file-streaming fallback",
                BIAS_RAW_BYTES, errno);
        return -1;
    }
    /* Never allow SMA resident buffer to overlap RTOS CAP_MEM (0x96000000..0xfeffffff) */
    if (info.addr >= 0x96000000U || (uint64_t)info.addr + BIAS_RAW_BYTES > 0x96000000ULL ||
        (g_sma_tainted_pa != 0U && info.addr == g_sma_tainted_pa && ctx->acked_epoch == g_sma_tainted_epoch)) {
        unsigned int pa = info.addr;
        (void)ioctl(ctx->sma_fd, SMA_FREE_PHYS, &pa);
        ctx->sma_unavailable = 1;
        log_msg("SMA PA=0x%08x rejected (CAP_MEM overlap or tainted); using CAP_ONDEMAND", info.addr);
        return -1;
    }
    uint32_t got_crc = 0U;
    struct stat st_ver;
    int st_stable = 0;
    uint8_t spot_tmp[3][64];
    phys_fence_t sma_fence = { ctx->vm, ctx->acked_epoch, info.addr, 0 };
    int copy_rc = stream_file_to_phys(ctx->mem_fd, info.addr, path,
                                     (off_t)sizeof(bias_file_hdr_t), BIAS_RAW_BYTES,
                                     &ctx->active_hdr, &sma_fence, &got_crc, &st_ver,
                                     &st_stable, NULL, NULL, spot_tmp);
    if (copy_rc != 0 || got_crc != ctx->active_hdr.payload_crc32) {
        unsigned int pa = info.addr;
        (void)ioctl(ctx->sma_fd, SMA_FREE_PHYS, &pa);
        if (copy_rc == -4) {
            invalidate_verified_cache(ctx);
            log_msg("SMA HDR ERR pa=0x%08x (file header changed or corrupted)", info.addr);
            return SMA_LOAD_CRC_ERR;
        }
        if (copy_rc == 0) {
            invalidate_verified_cache(ctx);
            log_msg("SMA CRC ERR pa=0x%08x got=0x%08x exp=0x%08x",
                    info.addr, got_crc, ctx->active_hdr.payload_crc32);
            return SMA_LOAD_CRC_ERR;
        }
        return -1;
    }
    ctx->sma_pa   = info.addr;
    ctx->buf_mode = BIAS_BUF_SMA_RESIDENT;
    if (st_stable) {
        record_verified_stat(ctx, &st_ver, 1, &ctx->active_hdr);
        memcpy(ctx->spot_ref, spot_tmp, sizeof(spot_tmp));
        ctx->spot_crc32 = got_crc;
        ctx->spot_valid = 1;
    } else {
        invalidate_verified_cache(ctx);
    }
    log_msg("Streamed Master Bias into SMA PA=0x%08x (reg=%u used=%u)", info.addr, reg_sz, used_sz);
    return 0;
}

static void publish_mailbox_config(daemon_ctx_t *ctx) {
    if (!ctx->vm) return;
    volatile bias_cal_mailbox_t *vm = ctx->vm;

    /* Publish disabled first while updating fields */
    vm->bias_ready    = 0U;
    __sync_synchronize();

    vm->version       = BIAS_MAILBOX_VERSION;
    vm->bias_enabled  = ctx->enabled ? 1U : 0U;
    vm->bias_buf_mode = ctx->buf_mode;
    vm->bias_pa       = ctx->sma_pa;
    vm->min_iso       = BIAS_MIN_ISO;
    vm->host_ack_epoch = ctx->acked_epoch;

    if (ctx->file_valid && ctx->buf_mode != BIAS_BUF_NONE) {
        vm->bias_width   = ctx->active_hdr.width;
        vm->bias_height  = ctx->active_hdr.height;
        vm->bias_stride  = ctx->active_hdr.stride;
        vm->bias_base    = ctx->active_hdr.base_pedestal;
        vm->cal_gain_q12 = ctx->active_hdr.cal_gain_q12;
        vm->cal_frames   = ctx->active_hdr.cal_frames;
        vm->bias_gen     = ctx->enabled ? ctx->bias_gen : 0U;
        __sync_synchronize();
        vm->bias_ready   = ctx->enabled ? 1U : 0U;
    } else {
        vm->bias_width   = BIAS_WIDTH;
        vm->bias_height  = BIAS_HEIGHT;
        vm->bias_stride  = BIAS_STRIDE;
        vm->bias_base    = BIAS_BASE_PEDESTAL;
        vm->cal_gain_q12 = 0U;
        vm->cal_frames   = BIAS_STORED_SCALE;
        vm->bias_gen     = 0U;
        vm->bias_ready   = 0U;
    }
    __sync_synchronize();
    vm->magic = BIAS_MAILBOX_MAGIC; /* published LAST */
    __sync_synchronize();
}

static int sync_bias_state(daemon_ctx_t *ctx) {
    int flag_en = 0;
    if (flag_exists_checked(g_enable_flag(), &flag_en) != 0) {
        log_msg("ERR stat %s errno=%d; deferring sync", g_enable_flag(), errno);
        return -2;
    }
    ctx->enabled = flag_en;
    release_bias_buffers(ctx);

    const char *path = g_file_path();
    char errbuf[128] = "";
    ctx->file_valid = verify_bias_file_header(path, &ctx->active_hdr, errbuf, sizeof(errbuf)) == 0;
    if (!ctx->enabled) {
        publish_mailbox_config(ctx);
        log_msg("Synced state: enabled=0 file_valid=%d (%s)", ctx->file_valid, errbuf);
        return 0;
    }

    if (!ctx->file_valid) {
        publish_mailbox_config(ctx);
        log_msg("Bias file invalid/missing (%s); disabled in RTOS", errbuf);
        return -1;
    }

    int sma_rc = try_alloc_sma_and_load_file(ctx, path);
    if (sma_rc == SMA_LOAD_CRC_ERR) {
        ctx->file_valid = 0;
        invalidate_verified_cache(ctx);
        publish_mailbox_config(ctx);
        return -1;
    }
    if (sma_rc != 0) ctx->buf_mode = BIAS_BUF_CAP_ONDEMAND;
    bump_bias_gen(ctx, 0);
    bump_bias_gen_past_rtos(ctx);
    publish_mailbox_config(ctx);
    if (ctx->buf_mode == BIAS_BUF_CAP_ONDEMAND) {
        log_msg("Armed CAP_ONDEMAND (gen=%u res=0x%08x res_gen=%u)",
                ctx->bias_gen, ctx->vm ? ctx->vm->res_cap_pa : 0U, ctx->vm ? ctx->vm->res_cap_gen : 0U);
    }
    return 0;
}

static int service_ondemand_load(daemon_ctx_t *ctx);

static uint32_t g_enable_wait_ms(void) {
    const char *v = getenv("NX1_BIAS_ENABLE_WAIT_MS");
    if (v && v[0] != '\0') {
        unsigned long parsed = strtoul(v, NULL, 10);
        if (parsed >= 200UL && parsed <= 30000UL) return (uint32_t)parsed;
    }
    return 15000U;
}

static int set_enable_persistent(daemon_ctx_t *ctx, int en) {
    const char *flag = g_enable_flag();

    if (!en) {
        ctx->enabled = 0;
        release_bias_buffers(ctx);
        publish_mailbox_config(ctx);
        /* Immediately abort any pending in-flight RTOS load request BEFORE disk unlink/fsync
         * so RTOS can reap and free res_cap_pa immediately without waiting. */
        if (ctx->vm && !rtos_epoch_changed(ctx)) {
            uint32_t req = ctx->vm->load_req_seq;
            if (req != 0U && ctx->vm->load_done_seq != req) {
                (void)complete_load_request(ctx, req, 1U);
            }
        }
        if (unlink(flag) != 0 && errno != ENOENT) {
            log_msg("ERR unlink %s errno=%d", flag, errno);
            return -1;
        }
        if (fsync_parent_of(flag) != 0) {
            log_msg("ERR fsync parent of %s errno=%d", flag, errno);
            return -1;
        }
        /* Give RTOS <=3000 ms to observe disable and free NonCache buffer cleanly */
        if (ctx->vm && ctx->vm->rtos_boot_tag != 0U) {
            for (int ms = 0; ms < 3000; ms += 10) {
                __sync_synchronize();
                if (ctx->vm->res_cap_pa == 0U) break;
                uint32_t req = ctx->vm->load_req_seq;
                if (req != 0U && ctx->vm->load_done_seq != req) {
                    (void)complete_load_request(ctx, req, 1U);
                }
                usleep(10000);
            }
        }
        if (ctx->vm && ctx->vm->rtos_boot_tag != 0U && ctx->vm->res_cap_pa != 0U) {
            log_msg("ERR disable timed out waiting for RTOS buffer free (res=0x%08x)",
                    ctx->vm->res_cap_pa);
            return -1;
        }
        log_msg("Disabled bias calibration cleanly (res=0x%08x)",
                ctx->vm ? ctx->vm->res_cap_pa : 0U);
        return 0;
    }

    bias_file_hdr_t hdr;
    char errbuf[128] = "";
    if (verify_bias_file_cached(ctx, g_file_path(), &hdr, errbuf, sizeof(errbuf)) != 0) {
        ctx->file_valid = 0;
        log_msg("Refused enable=1: bias file invalid (%s)", errbuf);
        goto rollback_enable;
    }

    if (ctx->buf_mode == BIAS_BUF_SMA_RESIDENT) release_bias_buffers(ctx);
    ctx->active_hdr = hdr;
    ctx->file_valid = 1;
    ctx->enabled    = 1;
    ctx->buf_mode   = BIAS_BUF_CAP_ONDEMAND;
    uint32_t previous_gen = ctx->bias_gen;
    bump_bias_gen(ctx, 0);
    if (ctx->vm) {
        uint32_t epoch = ctx->vm->rtos_boot_epoch;
        int epoch_changed = rtos_epoch_changed(ctx);
        if (epoch_changed || previous_gen == 0U) clear_mailbox_handshake(ctx);
        if (epoch_changed) ctx->acked_epoch = epoch;
        if (epoch_changed || previous_gen != ctx->bias_gen) bump_bias_gen_past_rtos(ctx);
    }
    publish_mailbox_config(ctx);

    /* Explicit menu Apply=Yes: wait synchronously until DDR3 preload completes AND RTOS promotes
     * res_cap_gen == bias_gen BEFORE persisting nx1_bias_enabled or returning OK!
     * Always required on real /dev/mem (even if rtos_boot_tag is not yet set) and whenever a live
     * RTOS is present in host tests. Only bypassed on non-/dev/mem test fixtures with no RTOS. */
    int must_wait = (ctx->vm != NULL && ctx->buf_mode == BIAS_BUF_CAP_ONDEMAND &&
                     (ctx->vm->rtos_boot_tag != 0U || strcmp(g_mem_dev(), "/dev/mem") == 0));
    uint32_t waited = 0U;
    if (must_wait) {
        uint64_t wait_t0 = monotonic_ms();
        uint32_t wait_lim = g_enable_wait_ms();
        int ready = 0;
        int fail_rc = 0;
        while (!g_stop) {
            __sync_synchronize();
            if (rtos_epoch_changed(ctx)) {
                fail_rc = -2;
                break;
            }
            uint32_t elapsed = (uint32_t)(monotonic_ms() - wait_t0);
            if (elapsed >= wait_lim) {
                fail_rc = -3;
                break;
            }
            if (ctx->vm->res_cap_pa != 0U && ctx->vm->res_cap_gen == ctx->bias_gen) {
                ready = 1;
                break;
            }
            int lrc = service_ondemand_load(ctx);
            if (lrc < 0) {
                fail_rc = lrc;
                break;
            }
            __sync_synchronize();
            if (rtos_epoch_changed(ctx)) {
                fail_rc = -2;
                break;
            }
            if ((uint32_t)(monotonic_ms() - wait_t0) >= wait_lim) {
                fail_rc = -3;
                break;
            }
            if (ctx->vm->res_cap_pa != 0U && ctx->vm->res_cap_gen == ctx->bias_gen) {
                ready = 1;
                break;
            }
            usleep(5000);
        }
        waited = (uint32_t)(monotonic_ms() - wait_t0);
        if (!ready) {
            uint32_t fail_pa = ctx->vm->res_cap_pa;
            uint32_t fail_gen = ctx->vm->res_cap_gen;
            log_msg("ERR enable=1 preload not ready (rc=%d res=0x%08x gen=%u want=%u wait_ms=%u)",
                    fail_rc, fail_pa, fail_gen, ctx->bias_gen, waited);
            goto rollback_enable;
        }
    }

    /* Persist nx1_bias_enabled ONLY AFTER preload is confirmed ready -> zero stale flag on disk on failure! */
    int fd = open(flag, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) {
        log_msg("ERR create %s errno=%d", flag, errno);
        goto rollback_enable;
    }
    int flag_err = (write_all(fd, "1\n", 2) != 0 || fsync(fd) != 0) ? (errno ? errno : EIO) : 0;
    if (close(fd) != 0 && flag_err == 0) flag_err = errno;
    if (flag_err != 0 || fsync_parent_of(flag) != 0) {
        int e = flag_err ? flag_err : errno;
        log_msg("ERR persist %s errno=%d", flag, e);
        goto rollback_enable;
    }

    if (must_wait) {
        log_msg("ENABLE 1 READY: pa=0x%08x gen=%u wait_ms=%u",
                ctx->vm->res_cap_pa, ctx->vm->res_cap_gen, waited);
    }
    return 0;

rollback_enable:
    ctx->enabled = 0;
    release_bias_buffers(ctx);
    publish_mailbox_config(ctx);
    if (unlink(flag) != 0 && errno != ENOENT) {
        log_msg("ERR enable=1 rollback unlink %s errno=%d", flag, errno);
    }
    if (fsync_parent_of(flag) != 0) {
        log_msg("ERR enable=1 rollback fsync parent of %s errno=%d", flag, errno);
    }
    if (ctx->vm) {
        if (!rtos_epoch_changed(ctx)) {
            uint32_t req = ctx->vm->load_req_seq;
            if (req != 0U && ctx->vm->load_done_seq != req) {
                (void)complete_load_request(ctx, req, 1U);
            }
        }
        if (ctx->vm->rtos_boot_tag != 0U) {
            for (int ms = 0; ms < 3000; ms += 10) {
                __sync_synchronize();
                if (rtos_epoch_changed(ctx) || ctx->vm->res_cap_pa == 0U) break;
                uint32_t req = ctx->vm->load_req_seq;
                if (req != 0U && ctx->vm->load_done_seq != req) {
                    (void)complete_load_request(ctx, req, 1U);
                }
                usleep(10000);
            }
            __sync_synchronize();
            if (!rtos_epoch_changed(ctx) && ctx->vm->res_cap_pa != 0U) {
                log_msg("ERR enable=1 rollback timed out waiting for RTOS buffer free (res=0x%08x)",
                        ctx->vm->res_cap_pa);
            }
        }
    }
    return -1;
}

/* ============================================================================
 * DFMS 16-Frame Dark Calibration Capture Runner
 * ============================================================================ */
static int run_cmd_capture_int(const char *cmd, int *out_val) {
    FILE *fp = popen(cmd, "r");
    if (!fp) return -1;
    char line[256];
    int found = 0;
    while (fgets(line, sizeof(line), fp)) {
        char *p = strstr(line, "value =");
        if (p) {
            int v = atoi(p + 7);
            if (v == 0 || v == 1) {
                *out_val = v;
                found = 1;
                break;
            }
        }
    }
    pclose(fp);
    return found ? 0 : -1;
}

static int run_exec_bounded(const char *path, char *const argv[], int wait_ms, const char *label) {
    pid_t p = fork();
    if (p < 0) return -1;
    if (p == 0) {
        int nullfd = open("/dev/null", O_WRONLY);
        if (nullfd >= 0) {
            dup2(nullfd, STDOUT_FILENO);
            dup2(nullfd, STDERR_FILENO);
            close(nullfd);
        }
        execv(path, argv);
        _exit(127);
    }
    int st = 0;
    int polls = (wait_ms > 0) ? ((wait_ms + 49) / 50) : 40;
    for (int i = 0; i <= polls; i++) {
        pid_t w = waitpid(p, &st, WNOHANG);
        if (w == p) return (WIFEXITED(st) && WEXITSTATUS(st) == 0) ? 0 : -1;
        if (w < 0 && errno == ECHILD) return -1;
        if (i < polls) usleep(50000);
    }
    kill(p, SIGKILL);
    for (int i = 0; i <= 20; i++) {
        pid_t w = waitpid(p, &st, WNOHANG);
        if (w == p || (w < 0 && errno == ECHILD)) {
            log_msg("CALIBRATE WARN: %s pid=%d timed out (%dms)", label, (int)p, wait_ms);
            return -1;
        }
        if (i < 20) usleep(50000);
    }
    log_msg("CALIBRATE WARN: %s pid=%d did not exit after SIGKILL", label, (int)p);
    return -1;
}

static void run_vconftool_stop(int val) {
    char vbuf[16];
    snprintf(vbuf, sizeof(vbuf), "%d", val);
    const char *vc = g_vconftool();
    char *const argv[] = { (char *)vc, (char *)"set", (char *)"-t", (char *)"int",
                           (char *)"memory/dfms/stop_cmd", vbuf, (char *)"-f", NULL };
    (void)run_exec_bounded(vc, argv, 2000, "vconftool");
}

static void stop_dfmsd_pid(pid_t pid) {
    run_vconftool_stop(1);
    if (pid <= 0) return;
    for (int i = 0; i < 60; i++) {
        int st = 0;
        pid_t w = waitpid(pid, &st, WNOHANG);
        if (w == pid || (w < 0 && errno == ECHILD)) return;
        usleep(100000);
    }
    kill(pid, SIGTERM);
    usleep(500000);
    int st = 0;
    if (waitpid(pid, &st, WNOHANG) == 0) {
        kill(pid, SIGKILL);
        for (int k = 0; k < 40; k++) {
            pid_t w = waitpid(pid, &st, WNOHANG);
            if (w == pid || (w < 0 && errno == ECHILD)) return;
            usleep(50000);
        }
        log_msg("CALIBRATE WARN: dfmsd pid=%d did not exit within 2s after SIGKILL", (int)pid);
    }
}

typedef struct {
    phys_fence_t fence;
    uint32_t seq;
    int released;
} accum_rel_ctx_t;

static void release_rtos_accum_once(void *arg) {
    accum_rel_ctx_t *rel = (accum_rel_ctx_t *)arg;
    if (!rel || rel->released || !rel->fence.vm || fence_tripped(&rel->fence)) return;
    volatile bias_cal_mailbox_t *vm = rel->fence.vm;
    rel->released = 1;
    vm->cal_free_accum_req = rel->seq;
    vm->cal_cmd            = BIAS_CAL_CMD_IDLE;
    __sync_synchronize();
    for (int ms = 0; ms < 2500; ms += 20) {
        if (fence_tripped(&rel->fence) || vm->cal_free_accum_ack == rel->seq) break;
        usleep(20000);
    }
}

static void get_mem_disk_summary(const char *dir, char *out, size_t len) {
    unsigned long mt = 0, mf = 0, ma = 0;
    FILE *fp = fopen("/proc/meminfo", "r");
    if (fp) {
        char line[128];
        while (fgets(line, sizeof(line), fp)) {
            if (sscanf(line, "MemTotal: %lu kB", &mt) == 1) continue;
            if (sscanf(line, "MemFree: %lu kB", &mf) == 1) continue;
            if (sscanf(line, "MemAvailable: %lu kB", &ma) == 1) continue;
        }
        fclose(fp);
    }
    unsigned long disk_mb = 0;
    struct statvfs sv;
    if (statvfs(dir, &sv) == 0 || statvfs("/opt/usr", &sv) == 0) {
        disk_mb = (unsigned long)(((uint64_t)sv.f_bavail * (uint64_t)sv.f_frsize) / (1024ULL * 1024ULL));
    }
    snprintf(out, len, "ram=%lu/%luMB(avail=%luMB) disk_free=%luMB",
             mf / 1024UL, mt / 1024UL, ma / 1024UL, disk_mb);
}

static int run_calibration(daemon_ctx_t *ctx, const char *via, char *errbuf, size_t errlen) {
    if (!ctx->vm || ctx->mem_fd < 0) {
        snprintf(errbuf, errlen, "no_mailbox");
        return -1;
    }

    if (log_enabled()) {
        char sys_info[128] = "";
        get_mem_disk_summary(g_data_dir(), sys_info, sizeof(sys_info));
        log_msg("CALIBRATE START (via=%s pid=%d %s): target=%u frames at ISO 1600 (Tv=160 ~1/1024s)",
                via ? via : "?", (int)getpid(), sys_info, BIAS_CAL_FRAMES);
    }

    /* 1. Release active bias buffer & abort any pending preload so RTOS frees CAP_MEM before capture */
    release_bias_buffers(ctx);
    if (ctx->vm) {
        if (rtos_epoch_changed(ctx)) {
            snprintf(errbuf, errlen, "rtos_reset_before_cal");
            return -1;
        }
        uint32_t preq = ctx->vm->load_req_seq;
        if (preq != 0U && ctx->vm->load_done_seq != preq) {
            (void)complete_load_request(ctx, preq, 1U);
        }
        if (ctx->vm->rtos_boot_tag != 0U && ctx->vm->res_cap_pa != 0U) {
            for (int ms = 0; ms < 3000; ms += 10) {
                __sync_synchronize();
                if (ctx->vm->res_cap_pa == 0U || rtos_epoch_changed(ctx)) break;
                uint32_t r2 = ctx->vm->load_req_seq;
                if (r2 != 0U && ctx->vm->load_done_seq != r2) {
                    (void)complete_load_request(ctx, r2, 1U);
                }
                usleep(10000);
            }
            __sync_synchronize();
            if (rtos_epoch_changed(ctx)) {
                snprintf(errbuf, errlen, "rtos_reset_waiting_free");
                return -1;
            }
            if (ctx->vm->res_cap_pa != 0U) {
                snprintf(errbuf, errlen, "res_cap_free_timeout pa=0x%08x", ctx->vm->res_cap_pa);
                (void)sync_bias_state(ctx);
                return -1;
            }
        }
    }

    /* 2. Record original Release w/o Lens pref (domain 0, 0x3071) */
    int orig_nolens = -1;
    {
        char cmd[256];
        snprintf(cmd, sizeof(cmd), "%s get 0 0x3071 l 2>/dev/null", g_prefman_bin());
        (void)run_cmd_capture_int(cmd, &orig_nolens);
    }

    /* 3. Generate self-contained DFMS card script in /tmp (zero SD card required!) */
    const char *adj_path = "/tmp/nx1_bias_cap.adj";
    {
        FILE *fp = fopen(adj_path, "w");
        if (!fp) {
            snprintf(errbuf, errlen, "fopen_adj errno=%d", errno);
            sync_bias_state(ctx);
            return -1;
        }
        fprintf(fp, "control osd off\n");
        fprintf(fp, "sys_param nolens on\n");
        fprintf(fp, "sys_param display_save off\n");
        fprintf(fp, "sys_param power_save off\n");
        for (uint32_t i = 0; i < BIAS_CAL_FRAMES; i++) {
            /* awb stillcapture <Av=80(F5.6)> <Tv=160(976us~1/1024s)> <Sv=144(ISO 1600)> */
            fprintf(fp, "awb stillcapture 80 160 144\n");
        }
        fprintf(fp, "osd clear all\n");
        fflush(fp);
        fsync(fileno(fp));
        fclose(fp);
    }

    /* 4. Prepare DFMS stop flag, then enforce unified pre-arm epoch & CAP_MEM free guard */
    run_vconftool_stop(0);
    volatile bias_cal_mailbox_t *vm = ctx->vm;
    __sync_synchronize();
    if (rtos_epoch_changed(ctx)) {
        snprintf(errbuf, errlen, "rtos_reset_before_fork");
        unlink(adj_path);
        return -1;
    }
    if (vm->res_cap_pa != 0U) {
        snprintf(errbuf, errlen, "res_cap_busy_before_fork pa=0x%08x", vm->res_cap_pa);
        unlink(adj_path);
        (void)sync_bias_state(ctx);
        return -1;
    }
    if (vm->cal_cmd == BIAS_CAL_CMD_ABORT_FREE || vm->cal_accum_pa != 0U) {
        if (vm->cal_accum_pa == 0U && vm->cal_free_accum_ack == vm->cal_cmd_seq) {
            vm->cal_cmd = BIAS_CAL_CMD_IDLE;
            __sync_synchronize();
        } else {
            snprintf(errbuf, errlen, "prev_abort_pending seq=%u ack=%u acc=0x%08x",
                     vm->cal_cmd_seq, vm->cal_free_accum_ack, vm->cal_accum_pa);
            unlink(adj_path);
            (void)sync_bias_state(ctx);
            return -1;
        }
    }

    /* Arm RTOS mailbox Region A (0x000..0x07f ONLY — zero writes to Region B!):
     * keep cal_cmd == IDLE while updating cal_cmd_seq so A7 never sees (old ABORT_FREE, new seq). */
    uint32_t seq = ctx->cal_seq + 1U;
    while (seq == 0U || seq == vm->cal_ack_seq || seq == vm->cal_free_accum_ack ||
           seq == vm->cal_cmd_seq) {
        seq++;
    }
    ctx->cal_seq = seq;

    vm->cal_cmd            = BIAS_CAL_CMD_IDLE;
    __sync_synchronize();
    vm->bias_ready         = 0U;
    vm->cal_target_frames  = BIAS_CAL_FRAMES;
    vm->cal_free_accum_req = 0U;
    vm->cal_cmd_seq        = seq;
    __sync_synchronize();
    vm->cal_cmd            = BIAS_CAL_CMD_START;
    __sync_synchronize();
    vm->magic              = BIAS_MAILBOX_MAGIC;
    __sync_synchronize();

    /* 5. Launch dfmsd --card /tmp/nx1_bias_cap.adj */
    pid_t pid = fork();
    if (pid < 0) {
        snprintf(errbuf, errlen, "fork errno=%d", errno);
        vm->cal_cmd = BIAS_CAL_CMD_IDLE;
        __sync_synchronize();
        unlink(adj_path);
        sync_bias_state(ctx);
        return -1;
    }
    if (pid == 0) {
        int outfd = open("/dev/null", O_RDWR);
        if (outfd >= 0) {
            (void)dup2(outfd, STDOUT_FILENO);
            (void)dup2(outfd, STDERR_FILENO);
            if (outfd != STDOUT_FILENO && outfd != STDERR_FILENO) close(outfd);
        }
        const char *dfmsd = g_dfmsd_bin();
        char *const argv[] = { (char *)dfmsd, (char *)"--card", (char *)adj_path, NULL };
        execv(dfmsd, argv);
        _exit(127);
    }

    /* 6. Wait for RTOS cal_ack_seq == seq (done or error): up to 300 s total, or 60 s without progress */
    int rc = -1;
    uint32_t final_st = BIAS_CAL_IDLE;
    uint32_t accum_pa = 0U;
    uint32_t m_ga = 0U, m_dsh = 0U, m_dctl = 0U, m_bayer = 1U, m_w = 0U, m_h = 0U, m_stride = 0U;
    uint32_t m_ooc = 0U, m_obd = 0U, m_lob = 0U, m_cfpn = 0U, m_oa = 0U;
    uint32_t m_ob0 = 0U, m_ob1 = 0U, m_oob = 0U, m_odf = 0U, m_px = 0U;
    uint32_t m_sh_us = 0U, m_acc_ticks = 0U;
    int child_exited = 0;
    uint32_t last_prog_cnt = 0U;
    uint32_t seen_cnt = 0U;
    uint64_t wait_start_ms = monotonic_ms();
    uint64_t last_prog_ms = wait_start_ms;

    while (!g_stop) {
        __sync_synchronize();
        uint64_t now_ms = monotonic_ms();
        if (vm->cal_active_seq == seq) {
            uint32_t c = vm->cal_count;
            if (c != seen_cnt) {
                seen_cnt = c;
                last_prog_ms = now_ms;
            }
            uint32_t step = (BIAS_CAL_FRAMES >= 32U) ? 8U : 4U;
            if (c >= last_prog_cnt + step && c < BIAS_CAL_FRAMES) {
                last_prog_cnt = c;
                log_msg("CALIBRATE PROGRESS: %u/%u wdma=0x%08x acc=0x%08x dim=%ux%u/%u ga=%u dsh=%u sh_us=%u acc_ms=%u ooc=0x%x obd=0x%x ob0=0x%x ob1=0x%x cfpn=0x%x oa=0x%x px=%u,%u",
                        c, BIAS_CAL_FRAMES, vm->last_wdma_pa, vm->cal_accum_pa,
                        vm->cal_measured_w, vm->cal_measured_h,
                        vm->cal_measured_stride, vm->cal_measured_ga, vm->cal_measured_dsh,
                        vm->cal_shutter_us, vm->cal_accum_ticks / 26000U,
                        vm->cal_ooc_ctl, vm->cal_obd_ctl, vm->cal_obd_top0, vm->cal_obd_top1,
                        vm->cal_cfpn_ctl, vm->cal_damp_oa,
                        vm->cal_px_sample & 0xffffU, (vm->cal_px_sample >> 16) & 0xffffU);
            }
        }
        if (vm->cal_ack_seq == seq) {
            uint32_t st = vm->cal_state;
            final_st    = st;
            accum_pa    = vm->cal_accum_pa;
            m_ga        = vm->cal_measured_ga;
            m_dsh       = vm->cal_measured_dsh;
            m_dctl      = vm->cal_measured_damp_ctl;
            m_bayer     = vm->cal_measured_bayer;
            m_w         = vm->cal_measured_w;
            m_h         = vm->cal_measured_h;
            m_stride    = vm->cal_measured_stride;
            m_ooc       = vm->cal_ooc_ctl;
            m_obd       = vm->cal_obd_ctl;
            m_lob       = vm->cal_lob_ctl;
            m_cfpn      = vm->cal_cfpn_ctl;
            m_oa        = vm->cal_damp_oa;
            m_ob0       = vm->cal_obd_top0;
            m_ob1       = vm->cal_obd_top1;
            m_oob       = vm->cal_ooc_ob0;
            m_odf       = vm->cal_ooc_diff0;
            m_px        = vm->cal_px_sample;
            m_sh_us     = vm->cal_shutter_us;
            m_acc_ticks = vm->cal_accum_ticks;
            if (st != BIAS_CAL_READY_FOR_HOST) {
                snprintf(errbuf, errlen,
                         "rtos_cal_err st=%u det=0x%x wdma=0x%x acc=0x%x cnt=%u dim=%ux%u/%u ctl=0x%x ga=%u dsh=%u dctl=0x%x ooc=0x%x obd=0x%x cfpn=0x%x oa=0x%x",
                         st, vm->cal_err_detail, vm->last_wdma_pa, accum_pa,
                         vm->cal_count, m_w, m_h, m_stride,
                         vm->last_wdma_ctl, m_ga, m_dsh, m_dctl, m_ooc, m_obd, m_cfpn, m_oa);
            }
            break;
        }
        if ((now_ms - wait_start_ms) >= 300000U || (now_ms - last_prog_ms) >= 60000U) {
            break;
        }
        if (!child_exited) {
            int wst = 0;
            pid_t w = waitpid(pid, &wst, WNOHANG);
            if (w == pid) {
                child_exited = 1;
                /* Give RTOS 500ms grace to finish final frame before failing */
                for (int g = 0; g < 10; g++) {
                    usleep(50000);
                    __sync_synchronize();
                    if (vm->cal_ack_seq == seq && vm->cal_state == BIAS_CAL_READY_FOR_HOST) {
                        final_st    = BIAS_CAL_READY_FOR_HOST;
                        accum_pa    = vm->cal_accum_pa;
                        m_ga        = vm->cal_measured_ga;
                        m_dsh       = vm->cal_measured_dsh;
                        m_dctl      = vm->cal_measured_damp_ctl;
                        m_bayer     = vm->cal_measured_bayer;
                        m_w         = vm->cal_measured_w;
                        m_h         = vm->cal_measured_h;
                        m_stride    = vm->cal_measured_stride;
                        m_ooc       = vm->cal_ooc_ctl;
                        m_obd       = vm->cal_obd_ctl;
                        m_lob       = vm->cal_lob_ctl;
                        m_cfpn      = vm->cal_cfpn_ctl;
                        m_oa        = vm->cal_damp_oa;
                        m_ob0       = vm->cal_obd_top0;
                        m_ob1       = vm->cal_obd_top1;
                        m_oob       = vm->cal_ooc_ob0;
                        m_odf       = vm->cal_ooc_diff0;
                        m_px        = vm->cal_px_sample;
                        m_sh_us     = vm->cal_shutter_us;
                        m_acc_ticks = vm->cal_accum_ticks;
                        break;
                    }
                }
                if (final_st != BIAS_CAL_READY_FOR_HOST) {
                    snprintf(errbuf, errlen,
                             "dfmsd_exited_early cnt=%u/%u st=%u ack=%u/%u wdma=0x%08x acc=0x%08x tag=0x%08x dim=%ux%u/%u ctl=0x%x",
                             vm->cal_count, BIAS_CAL_FRAMES, vm->cal_state,
                             vm->cal_ack_seq, seq, vm->last_wdma_pa, vm->cal_accum_pa,
                             vm->rtos_boot_tag,
                             vm->cal_measured_w, vm->cal_measured_h, vm->cal_measured_stride,
                             vm->last_wdma_ctl);
                }
                break;
            }
        }
        usleep(50000);
    }

    /* 7. Stream Pass 1 + Pass 2 directly from DDR3 accum_pa -> master_bias_14b.bin (< 2 MiB Linux RAM!) */
    if (final_st == BIAS_CAL_READY_FOR_HOST && accum_pa != 0U) {
        uint32_t wdma_pa = vm->last_wdma_pa;
        log_msg("CALIBRATE %u/%u CAPTURED: wdma=0x%08x accum=0x%08x fmt=0x%x mux=0x%x sh_us=%u acc_ms=%u",
                BIAS_CAL_FRAMES, BIAS_CAL_FRAMES, wdma_pa, accum_pa, vm->cal_top_fmt, vm->cal_path_mux,
                m_sh_us, m_acc_ticks / 26000U);
        accum_rel_ctx_t rel = {
            .fence = { vm, ctx->acked_epoch, accum_pa, PHYS_FENCE_CAL_ACCUM },
            .seq = seq,
        };
        bias_file_hdr_t hdr;
        if (build_and_save_master_bias_streaming(
                ctx->mem_fd, accum_pa, -1,
                m_w, m_h, m_stride, m_bayer,
                BIAS_CAL_FRAMES, m_ga, m_dsh,
                g_data_dir(), g_tmp_path(), g_file_path(),
                &rel.fence, release_rtos_accum_once, &rel,
                &hdr, errbuf, errlen) == 0) {
            invalidate_verified_cache(ctx);
            rc = verify_bias_file_cached(ctx, g_file_path(), &hdr, errbuf, errlen);
            if (rc == 0) {
                log_msg("CALIBRATE OK (n=%u): ga=%u dsh=%u dctl=0x%x sh_us=%u acc_ms=%u ooc=0x%x obd=0x%x ob0=0x%x ob1=0x%x cfpn=0x%x oa=0x%x px=%u,%u q12=%u bayer=%u med_q4=[%u,%u,%u,%u] crc=0x%08x",
                        hdr.reserved, hdr.cal_damp_ga, hdr.cal_damp_dsh, m_dctl, m_sh_us, m_acc_ticks / 26000U,
                        m_ooc, m_obd, m_ob0, m_ob1, m_cfpn, m_oa,
                        m_px & 0xffffU, (m_px >> 16) & 0xffffU,
                        hdr.cal_gain_q12, hdr.bayer,
                        hdr.med_q4[0], hdr.med_q4[1], hdr.med_q4[2], hdr.med_q4[3],
                        hdr.payload_crc32);
                ctx->active_hdr = hdr;
            }
        }
        /* Release accum_pa on failure too, if RTOS still owns the same buffer. */
        release_rtos_accum_once(&rel);
    } else {
        if (errbuf[0] == '\0') {
            snprintf(errbuf, errlen, "timeout cnt=%u st=%u ack=%u/%u wdma=0x%08x acc=0x%08x acc_ms=%u tag=0x%08x",
                     vm->cal_count, vm->cal_state, vm->cal_ack_seq, seq,
                     vm->last_wdma_pa, vm->cal_accum_pa, vm->cal_accum_ticks / 26000U, vm->rtos_boot_tag);
        }
        vm->cal_cmd = BIAS_CAL_CMD_ABORT_FREE;
        __sync_synchronize();
    }

    /* 8. Cleanly stop dfmsd, wait for RTOS to reclaim cal_accum_pa on abort/error, restore nolens */
    if (!child_exited) {
        if (final_st == BIAS_CAL_READY_FOR_HOST) {
            usleep(300000);
        }
        stop_dfmsd_pid(pid);
    }
    if (!rtos_epoch_changed(ctx) &&
        (final_st != BIAS_CAL_READY_FOR_HOST || vm->cal_accum_pa != 0U)) {
        vm->cal_cmd = BIAS_CAL_CMD_ABORT_FREE;
        __sync_synchronize();
        int acked = 0;
        for (int w = 0; w < 200; w++) {
            __sync_synchronize();
            if (rtos_epoch_changed(ctx)) {
                acked = 1;
                break;
            }
            if (vm->cal_free_accum_ack == seq && vm->cal_accum_pa == 0U) {
                acked = 1;
                break;
            }
            usleep(50000);
        }
        if (acked) {
            if (!rtos_epoch_changed(ctx)) {
                vm->cal_cmd = BIAS_CAL_CMD_IDLE;
                __sync_synchronize();
            }
        } else {
            log_msg("CALIBRATE WARN: abort_free ack timeout seq=%u ack=%u acc=0x%08x st=%u",
                    seq, vm->cal_free_accum_ack, vm->cal_accum_pa, vm->cal_state);
        }
    }
    unlink(adj_path);

    if (orig_nolens == 0 || orig_nolens == 1) {
        char vbuf[16];
        snprintf(vbuf, sizeof(vbuf), "%d", orig_nolens);
        const char *pm = g_prefman_bin();
        char *const set_argv[]  = { (char *)pm, (char *)"set", (char *)"0", (char *)"0x3071", (char *)"l", vbuf, NULL };
        char *const save_argv[] = { (char *)pm, (char *)"save", (char *)"0", NULL };
        if (run_exec_bounded(pm, set_argv, 3000, "prefman-set") != 0) {
            log_msg("CALIBRATE WARN: failed to restore nolens=%d; skipping prefman save", orig_nolens);
        } else if (run_exec_bounded(pm, save_argv, 3000, "prefman-save") != 0) {
            log_msg("CALIBRATE WARN: prefman save 0 failed after restoring nolens=%d", orig_nolens);
        }
    }

    if (rc != 0) {
        log_msg("CALIBRATE FAIL: %s (sh_us=%u acc_ms=%u ooc=0x%x obd=0x%x ob0=0x%x ob1=0x%x oob=0x%x odf=0x%x lob=0x%x cfpn=0x%x oa=0x%x px=%u,%u)",
                errbuf, m_sh_us, m_acc_ticks / 26000U,
                m_ooc, m_obd, m_ob0, m_ob1, m_oob, m_odf, m_lob, m_cfpn, m_oa,
                m_px & 0xffffU, (m_px >> 16) & 0xffffU);
    }

    /* 9. Re-sync resident state. */
    if (rc == 0) {
        bump_bias_gen(ctx, 1);
    }
    (void)sync_bias_state(ctx);
    return rc;
}

/* ============================================================================
 * On-Demand File-Streaming Copy Service (0 B permanent Linux RAM!)
 * Returns: 0 = idle/stale skipped, 1 = loaded OK, -1 = load/CRC error, -2 = RTOS reset.
 * ============================================================================ */
static int service_ondemand_load(daemon_ctx_t *ctx) {
    if (!ctx->vm || !ctx->file_valid || ctx->buf_mode != BIAS_BUF_CAP_ONDEMAND) return 0;
    __sync_synchronize();
    if (rtos_epoch_changed(ctx)) return -2;
    uint32_t req = ctx->vm->load_req_seq;
    if (req == 0U || req == ctx->last_load_seq || req == ctx->vm->load_done_seq) return 0;
    uint32_t pa = ctx->vm->load_req_pa;
    uint32_t res_pa = ctx->vm->res_cap_pa;
    uint32_t res_gen = ctx->vm->res_cap_gen;
    uint32_t pend_gen = ctx->vm->res_cap_pending_gen;
    if (pa == 0U || pa != res_pa || res_gen != 0U || pend_gen != ctx->bias_gen) {
        if (complete_load_request(ctx, req, 1U) != 0) return -2;
        log_msg("ONDEMAND SKIP STALE seq=%u pa=0x%08x res=0x%08x rgen=%u pgen=%u bgen=%u",
                req, pa, res_pa, res_gen, pend_gen, ctx->bias_gen);
        return 0;
    }
    if (g_sma_tainted_pa != 0U && pa == g_sma_tainted_pa && ctx->acked_epoch == g_sma_tainted_epoch) {
        if (complete_load_request(ctx, req, 1U) != 0) return -2;
        log_msg("ONDEMAND REJECT TAINTED PA seq=%u pa=0x%08x epoch=%u", req, pa, ctx->acked_epoch);
        return -1;
    }

    phys_fence_t fence = { ctx->vm, ctx->acked_epoch, pa, PHYS_FENCE_RES_CAP };
    uint64_t start_ms = monotonic_ms();

    /* Fast STR / re-enable path: if disk file metadata is unchanged since our last verified load
     * and DDR3 at pa ALREADY holds the exact 50.2 MB payload (3-pt /dev/mem probe + full 2-thread
     * cached CRC32 with pre-read L1/L2 invalidation), skip eMMC read & DDR3 write completely! */
    if (ctx->verified_valid && ctx->spot_valid &&
        ctx->spot_crc32 == ctx->active_hdr.payload_crc32) {
        struct stat st_now;
        if (stat(g_file_path(), &st_now) == 0 && stat_meta_eq(&st_now, &ctx->verified_st)) {
            uint32_t reuse_crc = 0U;
            int full_scan = 0;
            int rrc = verify_phys_ddr_reuse(ctx->mem_fd, pa, BIAS_RAW_BYTES,
                                            ctx->active_hdr.payload_crc32, ctx->spot_ref,
                                            &fence, &reuse_crc, &full_scan);
            if (rrc == -2 || fence_tripped(&fence)) {
                log_msg("ONDEMAND ABORTED BY RTOS RESET seq=%u pa=0x%08x", req, pa);
                return -2;
            }
            uint32_t rms = (uint32_t)(monotonic_ms() - start_ms);
            if (rrc == 1) {
                struct stat st_after;
                if (stat(g_file_path(), &st_after) == 0 && stat_meta_eq(&st_after, &ctx->verified_st)) {
                    if (complete_load_request_owned(ctx, req, pa, 0U) != 0) {
                        log_msg("ONDEMAND REUSE ABORTED BY OWNERSHIP CHANGE seq=%u pa=0x%08x", req, pa);
                        return -2;
                    }
                    log_msg("ONDEMAND REUSE seq=%u pa=0x%08x ok=1 ms=%u bg_starts=%u",
                            req, pa, rms, ctx->vm->bg_preload_starts);
                    return 1;
                }
                invalidate_verified_cache(ctx);
            } else if (full_scan) {
                log_msg("ONDEMAND REUSE MISS seq=%u pa=0x%08x got=0x%08x exp=0x%08x ms=%u; reloading",
                        req, pa, reuse_crc, ctx->active_hdr.payload_crc32, rms);
            }
        } else {
            invalidate_verified_cache(ctx);
        }
    }

    uint32_t got_crc = 0U;
    uint32_t rd_ms = 0U;
    int used_cached = 0;
    struct stat st_load;
    int st_stable = 0;
    uint8_t spot_tmp[3][64];
    int copy_rc = stream_file_to_phys(ctx->mem_fd, pa, g_file_path(),
                                     (off_t)sizeof(bias_file_hdr_t), BIAS_RAW_BYTES,
                                     &ctx->active_hdr, &fence, &got_crc, &st_load, &st_stable, &rd_ms,
                                     &used_cached, spot_tmp);
    if (copy_rc == -2 || fence_tripped(&fence)) {
        log_msg("ONDEMAND ABORTED BY RTOS RESET seq=%u pa=0x%08x", req, pa);
        return -2;
    }
    uint32_t ms = (uint32_t)(monotonic_ms() - start_ms);
    if (copy_rc == -4) {
        invalidate_verified_cache(ctx);
        if (complete_load_request(ctx, req, 1U) != 0) return -2;
        log_msg("ONDEMAND HDR ERR seq=%u pa=0x%08x ms=%u (file header changed or corrupted)",
                req, pa, ms);
        return -1;
    }
    int crc_bad = copy_rc == 0 && got_crc != ctx->active_hdr.payload_crc32;
    if (crc_bad) invalidate_verified_cache(ctx);
    int ok = copy_rc == 0 && !crc_bad;
    if (complete_load_request_owned(ctx, req, pa, ok ? 0U : 1U) != 0) {
        log_msg("ONDEMAND ABORTED BY OWNERSHIP CHANGE seq=%u pa=0x%08x", req, pa);
        return -2;
    }
    if (crc_bad) {
        log_msg("ONDEMAND CRC ERR seq=%u pa=0x%08x got=0x%08x exp=0x%08x ms=%u",
                req, pa, got_crc, ctx->active_hdr.payload_crc32, ms);
        return -1;
    }
    if (ok) {
        if (st_stable) {
            record_verified_stat(ctx, &st_load, 1, &ctx->active_hdr);
            memcpy(ctx->spot_ref, spot_tmp, sizeof(spot_tmp));
            ctx->spot_crc32 = got_crc;
            ctx->spot_valid = 1;
        } else {
            invalidate_verified_cache(ctx);
        }
    }
    log_msg("ONDEMAND LOAD seq=%u pa=0x%08x ok=%d cached=%d ms=%u rd_ms=%u bg_starts=%u",
            req, pa, ok, used_cached, ms, rd_ms, ctx->vm->bg_preload_starts);
    return ok ? 1 : -1;
}

/* ============================================================================
 * Unix Domain Socket IPC Server & Client
 * ============================================================================ */
static int open_mbox_ctx(daemon_ctx_t *ctx) {
    ctx->mem_fd = open(g_mem_dev(), O_RDWR | O_SYNC);
    if (ctx->mem_fd < 0) return -1;
    off_t pa = g_mbox_pa();
    off_t pg = pa & ~(off_t)4095;
    size_t off = (size_t)(pa - pg);
    ctx->mbox_page = mmap(NULL, 4096U, PROT_READ | PROT_WRITE, MAP_SHARED, ctx->mem_fd, pg);
    if (ctx->mbox_page == MAP_FAILED) {
        ctx->mbox_page = NULL;
        close(ctx->mem_fd);
        ctx->mem_fd = -1;
        return -1;
    }
    ctx->vm = (volatile bias_cal_mailbox_t *)((uint8_t *)ctx->mbox_page + off);
    ctx->acked_epoch = ctx->vm->rtos_boot_epoch;
    if (ctx->vm->host_pad[2] == SMA_TAINT_TAG &&
        ctx->vm->host_pad[0] != 0U && ctx->vm->host_pad[1] == ctx->acked_epoch) {
        g_sma_cache_disabled = 1;
        g_sma_tainted_pa = ctx->vm->host_pad[0];
        g_sma_tainted_epoch = ctx->vm->host_pad[1];
    }
    return 0;
}

static void close_mbox_ctx(daemon_ctx_t *ctx, int release_bufs) {
    if (release_bufs != 0) release_bias_buffers(ctx);
    if (ctx->sma_fd >= 0) { close(ctx->sma_fd); ctx->sma_fd = -1; }
    if (ctx->mbox_page) { munmap(ctx->mbox_page, 4096U); ctx->mbox_page = NULL; ctx->vm = NULL; }
    if (ctx->mem_fd >= 0) { close(ctx->mem_fd); ctx->mem_fd = -1; }
}

static int opt_mounts_ready(void) {
    if (strcmp(g_enable_flag(), BIAS_ENABLE_FLAG_PATH) != 0 ||
        strcmp(g_file_path(), BIAS_FILE_PATH) != 0) return 1;

    struct stat s0, s1, s2;
    return stat("/", &s0) == 0 && stat("/opt", &s1) == 0 && stat("/opt/usr", &s2) == 0 &&
           s1.st_dev != s0.st_dev && s2.st_dev != s1.st_dev;
}

static int run_daemon(void) {
    signal(SIGTERM, on_sig);
    signal(SIGINT, on_sig);
    signal(SIGPIPE, SIG_IGN);

    daemon_ctx_t ctx;
    memset(&ctx, 0, sizeof(ctx));
    ctx.mem_fd = -1;
    ctx.sma_fd = -1;

    while (!g_stop && open_mbox_ctx(&ctx) != 0) {
        sleep(1);
    }
    while (!g_stop && !opt_mounts_ready()) usleep(100000);
    if (g_stop) {
        close_mbox_ctx(&ctx, 0);
        return 0;
    }

    __sync_synchronize();
    uint32_t cur_epoch = ctx.vm->rtos_boot_epoch;
    ctx.acked_epoch = cur_epoch;
    if (ctx.vm->magic == BIAS_MAILBOX_MAGIC && cur_epoch != 0U && ctx.vm->host_ack_epoch == cur_epoch) {
        ctx.last_load_seq = ctx.vm->load_done_seq;
    } else {
        clear_mailbox_handshake(&ctx);
    }
    if (sync_bias_state(&ctx) == -2) {
        ctx.vm->magic = 0U;
        __sync_synchronize();
    }

    const char *spath = g_sock_path();
    unlink(spath);
    int sfd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (sfd < 0) {
        log_msg("ERR socket errno=%d", errno);
        close_mbox_ctx(&ctx, 1);
        return 1;
    }
    struct sockaddr_un sa;
    memset(&sa, 0, sizeof(sa));
    sa.sun_family = AF_UNIX;
    snprintf(sa.sun_path, sizeof(sa.sun_path), "%s", spath);
    if (bind(sfd, (struct sockaddr *)&sa, sizeof(sa)) != 0 || listen(sfd, 4) != 0) {
        log_msg("ERR bind/listen(%s) errno=%d", spath, errno);
        close(sfd);
        close_mbox_ctx(&ctx, 1);
        return 1;
    }
    chmod(spath, 0666);

    log_msg("Daemon listening on %s (mode=%u enabled=%d valid=%d)",
            spath, ctx.buf_mode, ctx.enabled, ctx.file_valid);

    uint32_t hb = 0U;
    uint32_t last_logged_errs  = 0U;
    uint32_t last_logged_res_gen = 0U;
    uint32_t last_logged_bg_frees = 0U;
    while (!g_stop) {
        /* Fast 5ms poll until persistent NonCache buffer is warm, then 50ms idle poll */
        int need_fast = (ctx.enabled && ctx.buf_mode == BIAS_BUF_CAP_ONDEMAND &&
                         (ctx.vm->res_cap_pa == 0U || ctx.vm->res_cap_gen != ctx.bias_gen));
        int timeout_ms = need_fast ? 5 : 50;
        struct pollfd pfd;
        pfd.fd = sfd;
        pfd.events = POLLIN;
        pfd.revents = 0;

        int pr = poll(&pfd, 1, timeout_ms);

        __sync_synchronize();
        uint32_t cur_magic = ctx.vm->magic;
        int need_resync = cur_magic != BIAS_MAILBOX_MAGIC || rtos_epoch_changed(&ctx);
        if (need_resync) {
            int probe_en = 0;
            if (!opt_mounts_ready() || flag_exists_checked(g_enable_flag(), &probe_en) != 0) {
                int wait_ms = (pr == 0) ? 100 - timeout_ms : 100;
                if (wait_ms > 0) usleep((useconds_t)wait_ms * 1000U);
                continue;
            }
            uint32_t prev_epoch = ctx.acked_epoch;
            uint32_t cur_epoch = ctx.vm->rtos_boot_epoch;
            uint32_t prev_ready = ctx.vm->bias_ready;
            clear_mailbox_handshake(&ctx);
            last_logged_errs  = 0U;
            last_logged_res_gen = 0U;
            last_logged_bg_frees = 0U;
            ctx.acked_epoch = cur_epoch;
            if (sync_bias_state(&ctx) == -2) {
                ctx.vm->magic = 0U;
                __sync_synchronize();
                continue;
            }
            log_msg("RTOS sync triggered (magic=0x%08x epoch=%u->%u en=%d valid=%d ready=%u)",
                    cur_magic, prev_epoch, cur_epoch, ctx.enabled, ctx.file_valid, prev_ready);
        }

        /* Handle ready IPC commands BEFORE servicing on-demand DDR3 preload so ENABLE 0 /
         * CALIBRATE / QUIT preempt any pending load request before a 50 MB copy starts. */
        if (pr > 0 && (pfd.revents & POLLIN)) {
            int cfd = accept(sfd, NULL, NULL);
            if (cfd >= 0) {
                char req[128];
                ssize_t n = read(cfd, req, sizeof(req) - 1);
                if (n > 0) {
                    req[n] = '\0';
                    char *nl = strpbrk(req, "\r\n");
                    if (nl) *nl = '\0';
                    char resp[256];
                    if (strcmp(req, "CALIBRATE") == 0) {
                        char eb[128] = "";
                        if (run_calibration(&ctx, "daemon", eb, sizeof(eb)) == 0) {
                            snprintf(resp, sizeof(resp), "OK\n");
                        } else {
                            snprintf(resp, sizeof(resp), "ERR %s\n", eb);
                        }
                    } else if (strcmp(req, "ENABLE 1") == 0) {
                        if (set_enable_persistent(&ctx, 1) == 0) {
                            snprintf(resp, sizeof(resp), "OK\n");
                        } else {
                            snprintf(resp, sizeof(resp), "ERR enable_failed\n");
                        }
                    } else if (strcmp(req, "ENABLE 0") == 0) {
                        if (set_enable_persistent(&ctx, 0) == 0) {
                            snprintf(resp, sizeof(resp), "OK\n");
                        } else {
                            snprintf(resp, sizeof(resp), "ERR disable_failed\n");
                        }
                    } else if (strcmp(req, "STATUS") == 0) {
                        snprintf(resp, sizeof(resp),
                                 "OK enabled=%d valid=%d mode=%u pa=0x%08x applied=%u raw=%u jpg=%u skip_iso=%u skip_mode=%u err_fmt=%u err_to=%u ticks=%u\n",
                                 ctx.enabled, ctx.file_valid, ctx.buf_mode, ctx.sma_pa,
                                 ctx.vm->shots_applied, ctx.vm->shots_applied_raw, ctx.vm->shots_applied_jpg,
                                 ctx.vm->shots_skipped_iso, ctx.vm->shots_skipped_mode,
                                 ctx.vm->shots_err_fmt, ctx.vm->shots_err_timeout, ctx.vm->last_m2m_ticks);
                    } else if (strcmp(req, "QUIT") == 0) {
                        snprintf(resp, sizeof(resp), "OK\n");
                        g_stop = 1;
                    } else {
                        snprintf(resp, sizeof(resp), "ERR unknown_cmd\n");
                    }
                    (void)write_all(cfd, resp, strlen(resp));
                }
                close(cfd);
            }
        }

        if (!g_stop && !need_resync) {
            service_ondemand_load(&ctx);
            if ((++hb & 7U) == 0U) {
                ctx.vm->daemon_heartbeat = hb;
            }
            if (log_enabled()) {
                uint32_t rgen = ctx.vm->res_cap_gen;
                if (ctx.enabled && ctx.vm->res_cap_pa != 0U && rgen != 0U && rgen != last_logged_res_gen) {
                    last_logged_res_gen = rgen;
                    log_msg("PRELOAD READY: pa=0x%08x gen=%u bg_starts=%u bg_frees=%u",
                            ctx.vm->res_cap_pa, rgen, ctx.vm->bg_preload_starts, ctx.vm->bg_free_count);
                }
                if (ctx.vm->bg_free_count != last_logged_bg_frees) {
                    last_logged_bg_frees = ctx.vm->bg_free_count;
                    if (ctx.vm->res_cap_pa == 0U) last_logged_res_gen = 0U;
                    log_msg("PRELOAD FREED: bg_frees=%u bg_starts=%u",
                            ctx.vm->bg_free_count, ctx.vm->bg_preload_starts);
                }
                uint32_t cur_errs = ctx.vm->shots_err_fmt + ctx.vm->shots_err_gate +
                                    ctx.vm->shots_err_timeout + ctx.vm->shots_err_load;
                if (cur_errs != last_logged_errs) {
                    last_logged_errs = cur_errs;
                    log_msg("SHOT ERR: fmt=%u gate=%u to=%u load=%u wh=0x%08x stride=%u ctl=0x%x iso=%u drv=%u q=%u irq=0x%x t=%.1fms",
                            ctx.vm->shots_err_fmt, ctx.vm->shots_err_gate,
                            ctx.vm->shots_err_timeout, ctx.vm->shots_err_load,
                            ctx.vm->last_wdma_wh, ctx.vm->last_wdma_stride,
                            ctx.vm->last_wdma_ctl, ctx.vm->armed_iso,
                            ctx.vm->armed_drive, ctx.vm->armed_quality,
                            ctx.vm->last_m2m_irq, (double)ctx.vm->last_m2m_ticks / 26000.0);
                }
            }
        }
    }

    close(sfd);
    unlink(spath);
    close_mbox_ctx(&ctx, 1);
    return 0;
}

/* Returns:
 *   0  = OK response
 *   1  = ERR response from daemon
 *  -1  = connect() failed (daemon not running -> standalone fallback allowed)
 *  -2  = write/read failed after connect() (daemon crashed or timed out -> do NOT retry!) */
static int send_ipc_cmd(const char *cmd, int timeout_sec, char *resp, size_t rlen) {
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    struct sockaddr_un sa;
    memset(&sa, 0, sizeof(sa));
    sa.sun_family = AF_UNIX;
    snprintf(sa.sun_path, sizeof(sa.sun_path), "%s", g_sock_path());

    if (connect(fd, (struct sockaddr *)&sa, sizeof(sa)) != 0) {
        close(fd);
        return -1;
    }
    struct timeval tv;
    tv.tv_sec = timeout_sec;
    tv.tv_usec = 0;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));

    char wire[160];
    int wn = snprintf(wire, sizeof(wire), "%s\n", cmd);
    if (wn <= 0 || (size_t)wn >= sizeof(wire) || write_all(fd, wire, (size_t)wn) != 0) {
        close(fd);
        return -2;
    }
    ssize_t n = read(fd, resp, rlen - 1);
    close(fd);
    if (n <= 0) return -2;
    resp[n] = '\0';
    return (strncmp(resp, "OK", 2) == 0) ? 0 : 1;
}

int main(int argc, char **argv) {
    signal(SIGPIPE, SIG_IGN);
    if (argc < 2 || strcmp(argv[1], "--daemon") == 0) {
        return run_daemon();
    }

    if (argc == 3 && strcmp(argv[1], "--switch-prefman") == 0) {
        return cmd_prefman(argv[2], 1);
    }
    if (argc == 3 && strcmp(argv[1], "--verify-prefman") == 0) {
        return cmd_prefman(argv[2], 0);
    }
    if (argc == 4 && strcmp(argv[1], "--write-file-sync") == 0) {
        return cmd_write_file_sync(argv[2], argv[3]);
    }
    if (argc == 3 && strcmp(argv[1], "--unlink-sync") == 0) {
        return cmd_unlink_sync(argv[2]);
    }

    if (strcmp(argv[1], "--calibrate") == 0) {
        char resp[256] = "";
        int rc = send_ipc_cmd("CALIBRATE", 360, resp, sizeof(resp));
        if (rc == 0) return 0;
        if (rc == 1) {
            fprintf(stderr, "%s", resp);
            return 1;
        }
        if (rc == -2) {
            log_msg("CALIBRATE IPC ERROR: daemon disconnected/timed out mid-request");
            fprintf(stderr, "ERR ipc_lost\n");
            return 1;
        }
        /* Standalone fallback ONLY when daemon socket is not listening */
        daemon_ctx_t ctx;
        memset(&ctx, 0, sizeof(ctx));
        ctx.mem_fd = -1;
        ctx.sma_fd = -1;
        if (open_mbox_ctx(&ctx) != 0) {
            log_msg("CALIBRATE STANDALONE FAIL: open_mbox_ctx errno=%d", errno);
            return 1;
        }
        char eb[128] = "";
        int crc = run_calibration(&ctx, "standalone", eb, sizeof(eb));
        close_mbox_ctx(&ctx, 0);
        if (crc != 0) fprintf(stderr, "ERR %s\n", eb);
        return (crc == 0) ? 0 : 1;
    }

    if (strcmp(argv[1], "--set-enable") == 0 && argc >= 3) {
        int en = (atoi(argv[2]) != 0) ? 1 : 0;
        char cmd[32], resp[256] = "";
        snprintf(cmd, sizeof(cmd), "ENABLE %d", en);
        int rc = send_ipc_cmd(cmd, 45, resp, sizeof(resp));
        if (rc == 0) return 0;
        if (rc == 1) {
            fprintf(stderr, "%s", resp);
            return 1;
        }
        if (rc == -2) {
            log_msg("ENABLE IPC ERROR: daemon disconnected/timed out");
            return 1;
        }
        /* Standalone fallback: require the mailbox before updating the persistent flag */
        daemon_ctx_t ctx;
        memset(&ctx, 0, sizeof(ctx));
        ctx.mem_fd = -1;
        ctx.sma_fd = -1;
        if (open_mbox_ctx(&ctx) != 0) {
            log_msg("ENABLE STANDALONE FAIL: open_mbox_ctx errno=%d", errno);
            return 1;
        }
        int ok = (set_enable_persistent(&ctx, en) == 0);
        close_mbox_ctx(&ctx, 0);
        return ok ? 0 : 1;
    }

    if (strcmp(argv[1], "--status") == 0) {
        char resp[256] = "";
        int rc = send_ipc_cmd("STATUS", 5, resp, sizeof(resp));
        if (rc >= 0) {
            fputs(resp, stdout);
            return (rc == 0) ? 0 : 1;
        }
        return 1;
    }

    if (strcmp(argv[1], "--selftest-build") == 0 && argc >= 7) {
        /* --selftest-build <accum_u16.bin> <out_master.bin> <ga> <dsh> <bayer> */
        const char *in_p  = argv[2];
        const char *out_p = argv[3];
        uint32_t ga    = (uint32_t)strtoul(argv[4], NULL, 0);
        uint32_t dsh   = (uint32_t)strtoul(argv[5], NULL, 0);
        uint32_t bayer = (uint32_t)strtoul(argv[6], NULL, 0);

        int fd = open(in_p, O_RDONLY);
        if (fd < 0) return 3;

        bias_file_hdr_t hdr;
        char eb[128] = "";
        int rc = build_and_save_master_bias_streaming(
            -1, 0U, fd, BIAS_WIDTH, BIAS_HEIGHT, BIAS_STRIDE,
            bayer, BIAS_CAL_FRAMES, ga, dsh,
            NULL, out_p, out_p, NULL, NULL, NULL,
            &hdr, eb, sizeof(eb));
        close(fd);
        if (rc != 0) {
            fprintf(stderr, "ERR %s\n", eb);
            return 1;
        }
        printf("OK q12=%u med=[%u,%u,%u,%u] crc=0x%08x\n",
               hdr.cal_gain_q12, hdr.med_q4[0], hdr.med_q4[1], hdr.med_q4[2], hdr.med_q4[3],
               hdr.payload_crc32);
        return 0;
    }

    if (strcmp(argv[1], "--selftest-verify") == 0 && argc >= 3) {
        bias_file_hdr_t hdr;
        char eb[128] = "";
        if (load_and_verify_bias_file(argv[2], &hdr, eb, sizeof(eb)) != 0) {
            fprintf(stderr, "ERR %s\n", eb);
            return 1;
        }
        printf("OK q12=%u base=%u frames=%u crc=0x%08x\n",
               hdr.cal_gain_q12, hdr.base_pedestal, hdr.cal_frames, hdr.payload_crc32);
        return 0;
    }

    fprintf(stderr, "usage: nx1-bias-daemon [--daemon|--calibrate|--set-enable 0|1|--status|--switch-prefman <dir>|--verify-prefman <dir>]\n");
    return 2;
}
