/*
 * nx1_burst_qd2.c - LD_PRELOAD 12..14x4MiB (48..56 MiB) Full-SRW QD=2 Burst Saver (r112)
 *
 * Loaded ONLY into di-camera-app (verified via /proc/self/comm) to sustain
 * >=200 MB/s real-camera RAW+JPG continuous burst writes with zero dead air:
 *   - Base 32 MiB /dev/blk_burst (8 x 4 MiB) + lazy 16..24 MiB /dev/nx1_burst_ext
 *     (4..6 x 4 MiB CMA pre-attached at S2 press via mm_camera_capture_still /
 *     ImageGenerator::runFromCapture using zero-mmap_sem NX1_EXT_IOC_ALLOC at
 *     nice=-15; 0 B at boot/hibernation/idle/playback/4K video, auto-freed after 8 s)
 *     = 48..56 MiB (12..14 x 4 MiB) pool ready ~350 ms BEFORE Shot #1 hits SD!
 *   - Base-first slot allocator always prefers /dev/blk_burst slots 0..7 before
 *     spilling to /dev/nx1_burst_ext slots 8..cnt-1.
 *   - Balanced single-core CFS hierarchy: worker threads run at nice=-16 (above
 *     GUI/ImageGenerator at nice=-10..-15), Worker 1 lowers to nice=-15 during
 *     background CMA pre-allocation, and mmcqd/0 runs at nice=-20.
 *   - Full 12-chunk (48 MiB) single-writev support for heavy 42+ MB daytime SRWs,
 *     plus 0 ms balanced 16 MiB solo kickoff whenever g_active_writers == 1.
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/uio.h>
#include <time.h>
#include <unistd.h>

#define CHUNK_4M                (4U * 1024U * 1024U)
#define CHUNK_16M               (16U * 1024U * 1024U)
#define BASE_SLOTS              8
#define MIN_EXT_SLOTS           4
#define PROD_EXT_SLOTS          6   /* up to 6 x 4 MiB = 24 MiB -> 14 slots (56 MiB); keeps 5 if CMA tight */
#define MAX_EXT_SLOTS           10
#define NX1_EXT_IOC_ALLOC       0x4e580101UL
#define NX1_OC_IOC_ENGAGE_SYNC  0x4e580201UL
#define NX1_OC_IOC_RELEASE      0x4e580202UL
#define NX1_OC_IOC_KEEPALIVE    0x4e580204UL
#define NX1_CAP_TYPE_CONTINUOUS 2UL
#define NX1_CAP_TYPE_CONTICONTI 3UL
#define NX1_CAP_TYPE_BURST      4UL
#define OC_KEEPALIVE_MIN_NS     250000000ULL  /* rate-limit OC keepalive to <=4/sec */
#define NUM_SLOTS               (BASE_SLOTS + MAX_EXT_SLOTS) /* up to 18 x 4 MiB = 72 MiB */
#define BURST_TOTAL_32M         (BASE_SLOTS * CHUNK_4M)
#define MAX_BATCH_CHUNKS        12U /* up to 48 MiB single writev (covers 11-chunk 42.4 MB SRWs!) */
#define MAX_BATCH_BASE_ONLY     5U  /* 20 MiB fallback in 8-slot mode (r101) */
#define MAX_JOB_CHUNKS            32
#define JOB_RING_CAP              32
#define JOB_RING_MASK             (JOB_RING_CAP - 1)
#define ALLOC_STAGGER_HANDOFF_US  1500U
#define ALLOC_STAGGER_MAX_US      10000U
#define COALESCE_OVERLAP_MS       60U
#define COALESCE_FINAL_MS         25U
#define COALESCE_ALMOST_FULL_MS   6U
#define COALESCE_IDLE_5TH_MS      6U
#define WORKER_NICE_VAL           (-16)
#define EXT_ATTACH_NICE_VAL       (-15)
#define MMCQD_NICE_VAL            (-20)
#define NOOP_CHECK_NS           2000000000ULL
#define EXT_RETRY_COOLDOWN_NS   10000000000ULL
#define EXT_IDLE_RELEASE_MS     8000U
#define SYNC_ACTIVE_WINDOW_NS   500000000ULL  /* coalesce sync() within 500 ms of burst I/O */
#define SYNC_IDLE_FLUSH_MS      500U          /* flush single coalesced sync() 500 ms after idle */

_Static_assert((O_WRONLY | O_CREAT | O_TRUNC | O_DIRECT) == 0x10241,
               "ARM32 O_DIRECT flag mismatch vs libsif.so 0x10241");
_Static_assert(NUM_SLOTS == 18 && BASE_SLOTS == 8 && MIN_EXT_SLOTS == 4 && MAX_EXT_SLOTS == 10,
               "Slot geometry mismatch");

/* Verified libsif.so binary offsets */
#define IMG_BUF_FILEOP_OFF  0x2cU
#define FH_STOR_EXC_OFF     0x48U
#define FH_WRITE_DONE_OFF   0x4cU

/* Exported global interposed into libsif.so via R_ARM_GLOB_DAT.
 * Restored to stock 16 MiB in constructor if process is NOT di-camera-app. */
uint32_t chunk_size = CHUNK_4M;

struct sif_chunk {
    void     *ptr;     /* +0x00 */
    uint32_t  len;     /* +0x04 */
    uint8_t   flag0;   /* +0x08 */
    uint8_t   flag1;   /* +0x09 */
    uint8_t   pad[2];  /* +0x0a..+0x0b */
};

typedef void (*fn_done_cb_t)(void *img_buf, int a, int b);
typedef void (*fn_void_t)(void);
typedef void (*fn_buf_dtor_t)(void *img_buf);
typedef void (*fn_op_del_t)(void *ptr);
typedef void (*fn_operate_t)(void *fh, void *img_buf);
typedef int  (*fn_write_chunks_t)(void *fh, void *file_op);
typedef void *(*fn_get_wbuf_t)(void *self);
typedef int  (*fn_open64_t)(const char *path, int oflag, ...);
typedef int  (*fn_close_t)(int fd);
typedef void *(*fn_mmap64_t)(void *addr, size_t len, int prot, int flags, int fd, int64_t off);
typedef int  (*fn_munmap_t)(void *addr, size_t len);
typedef int  (*fn_sem_init_t)(sem_t *sem, int pshared, unsigned int value);
typedef int  (*fn_sem_post_t)(sem_t *sem);
typedef int  (*fn_sem_trywait_t)(sem_t *sem);
typedef void (*fn_sync_t)(void);

struct sif_file_op {
    struct sif_chunk *vec_begin;    /* +0x00 */
    struct sif_chunk *vec_end;      /* +0x04 */
    struct sif_chunk *vec_cap;      /* +0x08 */
    const char       *path_cstr;    /* +0x0c (GCC 4.x libstdc++ COW std::string) */
    uint32_t          total_chunks; /* +0x10 */
    uint32_t          chunk_index;  /* +0x14 */
    fn_done_cb_t      done_cb;      /* +0x18 */
};

/* Thread-safe one-shot symbol resolution */
static pthread_once_t    g_libc_once         = PTHREAD_ONCE_INIT;
static pthread_once_t    g_sif_once          = PTHREAD_ONCE_INIT;
static pthread_once_t    g_cb_mu_once        = PTHREAD_ONCE_INIT;
static fn_open64_t       g_real_open64       = NULL;
static fn_close_t        g_real_close        = NULL;
static fn_mmap64_t       g_real_mmap64       = NULL;
static fn_munmap_t       g_real_munmap       = NULL;
static fn_sem_init_t     g_real_sem_init     = NULL;
static fn_sem_post_t     g_real_sem_post     = NULL;
static fn_sem_trywait_t  g_real_sem_trywait  = NULL;
static fn_sync_t         g_real_sync         = NULL;
static fn_get_wbuf_t     g_real_get_wbuf     = NULL;
static fn_operate_t      g_real_operate      = NULL;
static fn_write_chunks_t g_real_write_chunks = NULL;
static fn_buf_dtor_t     g_real_buf_dtor     = NULL;
static fn_op_del_t       g_real_op_delete    = NULL;
static void             *g_real_m_sem        = NULL;

/* Activation & ownership state */
static int      g_active    = 0;
static pid_t    g_owner_pid = 0;
static int      g_test_mode = 0;

/* 32 MiB /dev/blk_burst (8 slots) + lazy 16 MiB /dev/nx1_burst_ext (4 slots) = 48 MiB.
 * ALL pool fields are guarded by g_slot_mu. */
static pthread_mutex_t g_slot_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t  g_slot_cv = PTHREAD_COND_INITIALIZER;
static int      g_burst_fd      = -1;
static uint8_t *g_burst_base    = NULL;
static size_t   g_burst_map_len = 0;
static int      g_ext_fd        = -1;
static uint8_t *g_ext_base      = NULL;
static int      g_ext_slots     = 0;
static size_t   g_ext_map_len   = 0;
static int      g_ext_attaching = 0;
static uint64_t g_ext_last_fail_ns = 0;
static int      g_sem_upgraded  = 0;
static void    *g_fb_mmap_base  = NULL;
static size_t   g_fb_mmap_len   = 0;
static int      g_slot_count    = 0;
static int      g_unmapping     = 0;
static pthread_t g_unmap_owner;
static int      g_in_fallback_io = 0;
static int      g_pending_posts  = 0;
static uint64_t g_pool_gen      = 0;
static uint8_t   g_slot_busy[NUM_SLOTS];
static uint8_t   g_slot_in_copy[NUM_SLOTS];
static pthread_t g_slot_copy_owner[NUM_SLOTS];
static int      g_base_rr       = 0;
static int      g_ext_rr        = 0;
static int      g_free_slots    = 0;
static int      g_in_copy_slots = 0;

/* 2-thread cross-file QD=2 job pool */
typedef struct {
    void        *buf;
    void        *slot_ptr;
    int          slot_idx;
    uint64_t     pool_gen;
    uint32_t     raw_len;
    size_t       aligned_len;
    uint32_t     chunk_index;
    fn_done_cb_t done_cb;
} qd2_chunk_t;

typedef struct {
    int          in_use;
    int          assigned;
    int          done_write;
    int          failed;
    int          aborted;
    int          alloc_released;
    int          file_opened;
    uint32_t     alloc_stagger_us;
    uint32_t     burst_epoch;
    uint64_t     seq;
    char         path[512];
    void        *fh;
    fn_void_t    write_done_cb;
    uint32_t     total_chunks;
    uint32_t     pushed;
    uint32_t     written;
    int          fd;
    void        *final_buf;
    fn_done_cb_t final_cb;
    int          final_slot_idx;
    uint64_t     final_pool_gen;
    qd2_chunk_t  chunks[MAX_JOB_CHUNKS];
} file_job_t;

static pthread_mutex_t g_q_mu  = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t  g_q_cv  = PTHREAD_COND_INITIALIZER;
static pthread_mutex_t g_cb_mu; /* initialized exactly once via pthread_once */

static file_job_t  g_jobs[JOB_RING_CAP];
static uint64_t    g_next_file_seq       = 0;
static uint64_t    g_next_cb_seq         = 0;
static uint64_t    g_alloc_gate_seq      = 0;
static uint64_t    g_alloc_gate_until_ns = 0;
static uint64_t    g_last_noop_ns        = 0;
static int         g_noop_checking   = 0;
static int         g_active_writers  = 0;
static int         g_workers_started = 0;
static int         g_workers_starting = 0;
static int         g_workers_stop    = 0;
#define ABORTED_RING_CAP    16
static int         g_draining_unmap         = 0;
static int         g_ext_attach_wanted      = 0;
static uint64_t    g_ext_attach_gen         = 0;
static int         g_sync_coalesce_disabled = 0;
static int         g_sync_in_progress       = 0;
static int         g_sync_deferred          = 0;
static uint64_t    g_sync_file_boundary     = 0;
static uint64_t    g_last_io_activity_ns    = 0;
static uint64_t    g_sync_defer_since_ns    = 0;
static int         g_fallback_active        = 0;
static pthread_t   g_fallback_owner;
static int         g_cb_active       = 0;
static pthread_t   g_cb_active_owner;
static char        g_aborted_paths[ABORTED_RING_CAP][512];
static uint32_t    g_aborted_wr      = 0;
static int         g_cb_pending      = 0;
static uint32_t    g_unlink_errors   = 0;
static int         g_max_writers     = 2;
static pthread_t   g_workers[2];

/* Explicit 32-bit timespec matching NX1 Linux 3.5.0 / glibc 2.13 ARM32 ABI
 * (immune to Ubuntu 24.04 armhf default -D_TIME_BITS=64). */
struct nx1_timespec {
    int32_t tv_sec;
    int32_t tv_nsec;
};
_Static_assert(sizeof(struct nx1_timespec) == 8, "NX1 timespec must be 8 bytes");

extern int nx1_pthread_cond_timedwait(pthread_cond_t *cond,
                                      pthread_mutex_t *mutex,
                                      const struct nx1_timespec *abstime)
    __asm__("pthread_cond_timedwait");

/* Use raw syscall for clock_gettime so we NEVER need librt.so.1 on glibc 2.13 */
static uint64_t mono_ns(void) {
    struct nx1_timespec ts;
    ts.tv_sec = 0;
    ts.tv_nsec = 0;
    syscall(SYS_clock_gettime, CLOCK_MONOTONIC, &ts);
    return (uint64_t)(uint32_t)ts.tv_sec * 1000000000ULL + (uint64_t)(uint32_t)ts.tv_nsec;
}

static void realtime_plus_ms(struct nx1_timespec *out, uint32_t ms) {
    out->tv_sec = 0;
    out->tv_nsec = 0;
    syscall(SYS_clock_gettime, CLOCK_REALTIME, out);
    int64_t sec = (int64_t)out->tv_sec + (int64_t)(ms / 1000U);
    uint32_t nsec = (uint32_t)out->tv_nsec + (ms % 1000U) * 1000000U;
    if (nsec >= 1000000000U) {
        sec += 1;
        nsec -= 1000000000U;
    }
    if (sec > 0x7fffffffLL) {
        out->tv_sec = 0x7fffffff;
        out->tv_nsec = 999999999;
    } else {
        out->tv_sec = (int32_t)sec;
        out->tv_nsec = (int32_t)nsec;
    }
}

static int ts_less(const struct nx1_timespec *a, const struct nx1_timespec *b) {
    return (a->tv_sec < b->tv_sec) ||
           (a->tv_sec == b->tv_sec && a->tv_nsec < b->tv_nsec);
}

static void init_cb_mutex_once(void) {
    pthread_mutexattr_t attr;
    if (pthread_mutexattr_init(&attr) == 0) {
        pthread_mutexattr_settype(&attr, PTHREAD_MUTEX_RECURSIVE);
        pthread_mutex_init(&g_cb_mu, &attr);
        pthread_mutexattr_destroy(&attr);
    }
}

static void resolve_libc_once(void) {
    g_real_open64      = (fn_open64_t)dlsym(RTLD_NEXT, "open64");
    g_real_close       = (fn_close_t)dlsym(RTLD_NEXT, "close");
    g_real_mmap64      = (fn_mmap64_t)dlsym(RTLD_NEXT, "mmap64");
    g_real_munmap      = (fn_munmap_t)dlsym(RTLD_NEXT, "munmap");
    g_real_sem_init    = (fn_sem_init_t)dlsym(RTLD_NEXT, "sem_init");
    g_real_sem_post    = (fn_sem_post_t)dlsym(RTLD_NEXT, "sem_post");
    g_real_sem_trywait = (fn_sem_trywait_t)dlsym(RTLD_NEXT, "sem_trywait");
    g_real_sync        = (fn_sync_t)dlsym(RTLD_NEXT, "sync");
}

static void resolve_sif_once(void) {
    g_real_get_wbuf     = (fn_get_wbuf_t)dlsym(RTLD_NEXT, "_ZN7DscJPEG14getWriteBufferEv");
    g_real_operate      = (fn_operate_t)dlsym(RTLD_NEXT, "_ZN14DscFileHandler7operateEP13tImage_buffer");
    g_real_write_chunks = (fn_write_chunks_t)dlsym(RTLD_DEFAULT, "_ZN14DscFileHandler11writeChunksEP7sFileOp");
    g_real_buf_dtor     = (fn_buf_dtor_t)dlsym(RTLD_DEFAULT, "_ZN13tImage_bufferD1Ev");
    g_real_op_delete    = (fn_op_del_t)dlsym(RTLD_DEFAULT, "_ZdlPv");
    g_real_m_sem        = dlsym(RTLD_NEXT, "_ZN7DscJPEG13m_semFileSaveE");
    if (!g_real_m_sem)
        g_real_m_sem = dlsym(RTLD_DEFAULT, "_ZN7DscJPEG13m_semFileSaveE");
}

static inline void ensure_libc_syms(void) {
    pthread_once(&g_libc_once, resolve_libc_once);
}

static inline void ensure_sif_syms(void) {
    pthread_once(&g_sif_once, resolve_sif_once);
}

__attribute__((constructor))
static void nx1_burst_qd2_init(void) {
    ensure_libc_syms();
    pthread_once(&g_cb_mu_once, init_cb_mutex_once);
    g_owner_pid = getpid();

    const char *tenv = getenv("NX1_BURST_QD2_TEST");
    if (tenv && tenv[0] == '1') {
        g_active = 1;
        g_test_mode = 1;
        chunk_size = CHUNK_4M;
        return;
    }

    char comm[64];
    memset(comm, 0, sizeof(comm));
    int fd = g_real_open64 ? g_real_open64("/proc/self/comm", O_RDONLY | O_CLOEXEC) : -1;
    if (fd >= 0) {
        ssize_t n = read(fd, comm, sizeof(comm) - 1);
        if (g_real_close) g_real_close(fd);
        if (n > 0) {
            while (n > 0 && (comm[n - 1] == '\n' || comm[n - 1] == '\r'))
                comm[--n] = '\0';
            if (strcmp(comm, "di-camera-app") == 0) {
                g_active = 1;
                chunk_size = CHUNK_4M;
                return;
            }
        }
    }
    chunk_size = CHUNK_16M;
}

static inline int is_active_owner(void) {
    return g_active && (getpid() == g_owner_pid);
}

/* ==================== Automatic Burst M=140 Mild-OC Trigger (r116) ====================
 * Leaf mutex g_oc_mu NEVER nests inside g_q_mu or g_slot_mu.
 * Zero SD-card toggle dependency; engages SYNCHRONOUSLY inside mm_camera_capture_still
 * BEFORE real_mm_camera_capture_still() starts A7 capture, ONLY for Continuous/Burst
 * capture_type (2=CONTINUOUS, 3=CONTICONTI, 4=BURST). Non-burst S2 requests guarded exit from a previous session.
 * Only the active epoch can refresh the kernel timer. */
static pthread_mutex_t g_oc_mu             = PTHREAD_MUTEX_INITIALIZER;
static int             g_oc_fd             = -1;
static int             g_oc_open_failed    = 0;
/* Nonzero epoch identifies the S2 burst in which a file was queued.
 * Only the S2 and release paths change it, under g_oc_mu. Workers read
 * it without nesting the queue and OC locks. */
static uint32_t g_oc_epoch, g_oc_next_epoch;
static inline uint32_t burst_epoch(void) {
    return __atomic_load_n(&g_oc_epoch,__ATOMIC_ACQUIRE);
}
static uint64_t        g_oc_last_ping_ns   = 0;

static void nx1_oc_send_locked(unsigned long cmd, unsigned long arg) {
    if (g_test_mode) {
        const char *logp = getenv("NX1_BURST_OC_LOG");
        if (logp && logp[0] && g_real_open64 && g_real_close) {
            int lfd = g_real_open64(logp, O_WRONLY | O_CREAT | O_APPEND, 0644);
            if (lfd >= 0) {
                const char *msg = "UNKNOWN\n";
                if (cmd == NX1_OC_IOC_RELEASE) msg = "RELEASE\n";
                else if (cmd == NX1_OC_IOC_KEEPALIVE) msg = "KEEPALIVE\n";
                else if (cmd == NX1_OC_IOC_ENGAGE_SYNC) {
                    if (arg == NX1_CAP_TYPE_CONTINUOUS) msg = "ENGAGE_CONTINUOUS\n";
                    else if (arg == NX1_CAP_TYPE_CONTICONTI) msg = "ENGAGE_CONTICONTI\n";
                    else if (arg == NX1_CAP_TYPE_BURST) msg = "ENGAGE_BURST\n";
                    else msg = "END_BEFORE_SINGLE\n";
                }
                ssize_t w = write(lfd, msg, strlen(msg));
                (void)w;
                g_real_close(lfd);
            }
        }
        return;
    }

    if (g_oc_fd < 0) {
        if (g_oc_open_failed || !g_real_open64) return;
        int fd = g_real_open64("/dev/nx1_burst_oc", O_RDWR | O_CLOEXEC, 0);
        if (fd < 0) {
            if (errno == ENOENT || errno == ENODEV || errno == EACCES) {
                g_oc_open_failed = 1;
            }
            return;
        }
        g_oc_fd = fd;
    }
    (void)syscall(SYS_ioctl, g_oc_fd, cmd, arg);
}

static void nx1_oc_on_s2_press(uint32_t cap_type) {
    pthread_mutex_lock(&g_oc_mu);
    if (cap_type!=NX1_CAP_TYPE_CONTINUOUS && cap_type!=NX1_CAP_TYPE_CONTICONTI &&
        cap_type!=NX1_CAP_TYPE_BURST) {
        if (burst_epoch()) {
            __atomic_store_n(&g_oc_epoch,0U,__ATOMIC_RELEASE);
            g_oc_last_ping_ns=0;
            /* Kernel treats non-burst ENGAGE as synchronous guarded exit.
             * Never open the device just for a normal single capture. */
            nx1_oc_send_locked(NX1_OC_IOC_ENGAGE_SYNC,cap_type);
        }
    } else {
        if (++g_oc_next_epoch==0U) ++g_oc_next_epoch;
        __atomic_store_n(&g_oc_epoch,g_oc_next_epoch,__ATOMIC_RELEASE);
        nx1_oc_send_locked(NX1_OC_IOC_ENGAGE_SYNC,cap_type);
        g_oc_last_ping_ns=mono_ns();
    }
    pthread_mutex_unlock(&g_oc_mu);
}

static void nx1_oc_ping(uint32_t epoch, uint64_t now) {
    if (!epoch) return;
    pthread_mutex_lock(&g_oc_mu);
    if (epoch==burst_epoch() &&
        (!g_oc_last_ping_ns || (now>=g_oc_last_ping_ns &&
         now-g_oc_last_ping_ns>=OC_KEEPALIVE_MIN_NS))) {
        g_oc_last_ping_ns=now;
        nx1_oc_send_locked(NX1_OC_IOC_KEEPALIVE,0UL);
    }
    pthread_mutex_unlock(&g_oc_mu);
}

static void nx1_oc_on_release(int close_fd) {
    pthread_mutex_lock(&g_oc_mu);
    int had_session = burst_epoch()!=0;
    __atomic_store_n(&g_oc_epoch,0U,__ATOMIC_RELEASE);
    g_oc_last_ping_ns   = 0;
    if (had_session || g_oc_fd >= 0) {
        nx1_oc_send_locked(NX1_OC_IOC_RELEASE, 0UL);
    }
    if (close_fd && g_oc_fd >= 0 && g_real_close) {
        g_real_close(g_oc_fd);
        g_oc_fd = -1;
    }
    pthread_mutex_unlock(&g_oc_mu);
}

__attribute__((destructor))
static void nx1_burst_qd2_fini(void) {
    if (!is_active_owner()) return;
    nx1_oc_on_release(1);
    if (!g_real_sync) return;
    int flush_now = 0;
    pthread_mutex_lock(&g_q_mu);
    while (g_sync_in_progress)
        pthread_cond_wait(&g_q_cv,&g_q_mu);
    if (g_sync_deferred) {
        g_sync_deferred = 0;
        flush_now = 1;
    }
    pthread_mutex_unlock(&g_q_mu);
    if (flush_now) {
        g_real_sync();
    }
}

static int slot_index_of_locked(const void *ptr, int exact_base) {
    if (!g_burst_base || g_slot_count < BASE_SLOTS || !ptr)
        return -1;
    uintptr_t p = (uintptr_t)ptr;
    uintptr_t base = (uintptr_t)g_burst_base;
    if (p >= base && p < base + BURST_TOTAL_32M) {
        uintptr_t diff = p - base;
        if (exact_base && (diff & (CHUNK_4M - 1U)) != 0U)
            return -1;
        return (int)(diff / CHUNK_4M);
    }
    if (g_ext_base && g_ext_slots > 0 && g_slot_count == BASE_SLOTS + g_ext_slots) {
        uintptr_t ebase = (uintptr_t)g_ext_base;
        if (p >= ebase && p < ebase + g_ext_map_len) {
            uintptr_t diff = p - ebase;
            if (exact_base && (diff & (CHUNK_4M - 1U)) != 0U)
                return -1;
            return BASE_SLOTS + (int)(diff / CHUNK_4M);
        }
    }
    return -1;
}

static inline uint8_t *slot_ptr_of_locked(int slot_idx) {
    if (slot_idx < BASE_SLOTS) {
        return g_burst_base + (size_t)slot_idx * CHUNK_4M;
    }
    return g_ext_base + (size_t)(slot_idx - BASE_SLOTS) * CHUNK_4M;
}

static inline void clear_slot_in_copy_locked(int slot_idx) {
    if (slot_idx >= 0 && slot_idx < NUM_SLOTS && g_slot_in_copy[slot_idx]) {
        g_slot_in_copy[slot_idx] = 0;
        if (g_in_copy_slots > 0) g_in_copy_slots--;
    }
}

static uint32_t ext_idle_release_ms(void) {
    if (g_test_mode) {
        const char *ov = getenv("NX1_BURST_EXT_IDLE_MS");
        if (ov && ov[0] >= '0' && ov[0] <= '9') {
            uint32_t v = 0;
            for (const char *p = ov; *p >= '0' && *p <= '9' && v < 100000U; p++) {
                v = v * 10U + (uint32_t)(*p - '0');
            }
            if (v >= 20U && v <= 60000U) return v;
        }
    }
    return EXT_IDLE_RELEASE_MS;
}

static uint32_t sync_idle_flush_ms(void) {
    if (g_test_mode) {
        const char *ov = getenv("NX1_BURST_SYNC_IDLE_MS");
        if (ov && ov[0] >= '0' && ov[0] <= '9') {
            uint32_t v = 0;
            for (const char *p = ov; *p >= '0' && *p <= '9' && v < 100000U; p++) {
                v = v * 10U + (uint32_t)(*p - '0');
            }
            if (v >= 20U && v <= 60000U) return v;
        }
    }
    return SYNC_IDLE_FLUSH_MS;
}

static uint64_t sync_active_window_ns(void) {
    if (g_test_mode) {
        const char *ov = getenv("NX1_BURST_SYNC_WINDOW_MS");
        if (ov && ov[0] >= '0' && ov[0] <= '9') {
            uint32_t v = 0;
            for (const char *p = ov; *p >= '0' && *p <= '9' && v < 100000U; p++) {
                v = v * 10U + (uint32_t)(*p - '0');
            }
            if (v >= 20U && v <= 60000U) return (uint64_t)v * 1000000ULL;
        }
    }
    return SYNC_ACTIVE_WINDOW_NS;
}

static int g_worker_can_renice = 0;

/* Lazily attach 16..20 MiB (4..5 x 4 MiB CMA; up to 40 MiB in test mode)
 * /dev/nx1_burst_ext right after Shot #1 enters SD DMA so 0 bytes are allocated
 * during boot, hibernation snapshot, standby, or video.
 * Allocates outside mm->mmap_sem via NX1_EXT_IOC_ALLOC at nice=0.
 * Called OUTSIDE g_q_mu. */
static void try_attach_ext_pool(uint64_t expected_gen) {
    uint64_t gen = 0;
    pthread_mutex_lock(&g_slot_mu);
    while (g_ext_attaching && !g_unmapping) {
        pthread_cond_wait(&g_slot_cv, &g_slot_mu);
    }
    if (!g_burst_base || g_slot_count != BASE_SLOTS || g_unmapping ||
        g_pool_gen != expected_gen ||
        g_ext_base != NULL || !g_sem_upgraded ||
        !g_real_m_sem || !g_real_sem_post || !g_real_open64 || !g_real_mmap64) {
        pthread_mutex_unlock(&g_slot_mu);
        return;
    }
    uint64_t now = mono_ns();
    if (g_ext_last_fail_ns != 0 && now > g_ext_last_fail_ns &&
        (now - g_ext_last_fail_ns) < EXT_RETRY_COOLDOWN_NS) {
        pthread_mutex_unlock(&g_slot_mu);
        return;
    }
    g_ext_attaching = 1;
    gen = g_pool_gen;
    pthread_mutex_unlock(&g_slot_mu);

    int efd = -1;
    void *em = MAP_FAILED;
    int mapped_slots = 0;
    size_t mapped_len = 0;
    int disabled = 0;
    const char *ext_path = "/dev/nx1_burst_ext";
    int max_want = PROD_EXT_SLOTS;
    int min_want = MIN_EXT_SLOTS;
    if (g_test_mode) {
        ext_path = getenv("NX1_BURST_EXT_DEV");
        if (!ext_path || !ext_path[0]) {
            disabled = 1;
        } else {
            const char *sc = getenv("NX1_BURST_EXT_SLOTS");
            if (sc && sc[0] == '1' && sc[1] == '0' && sc[2] == '\0') {
                max_want = 10;
            } else if (sc && sc[0] >= '4' && sc[0] <= '9' && sc[1] == '\0') {
                max_want = sc[0] - '0';
            } else {
                max_want = MIN_EXT_SLOTS; /* regular test file defaults to 16 MiB unless specified */
            }
        }
    } else {
        if (access("/mnt/mmc/nx1_disable_qd2", F_OK) == 0 ||
            access("/mnt/mmc/nx1_disable_ext", F_OK) == 0) {
            disabled = 1;
        }
    }

    /* Lower Worker 1 to nice=-15 during CMA attach: strictly below SIF Main (-20),
     * mmcqd/0 (-20), and Worker 0 (-16), yet strictly above GUI/ImageGenerator (-10)
     * so 5 x 4 MiB CMA finishes in ~35..45 ms before Shot #1 JPG finishes DMA! */
    int lowered_nice = (!g_test_mode && __sync_fetch_and_add(&g_worker_can_renice, 0) != 0 &&
                        syscall(SYS_setpriority, PRIO_PROCESS, 0, EXT_ATTACH_NICE_VAL) == 0);

    if (!disabled) {
        efd = g_real_open64(ext_path, O_RDWR | O_CLOEXEC);
        if (efd >= 0) {
            int need_mmap_loop = g_test_mode;
            if (!g_test_mode) {
                /* Pre-allocate [4 .. PROD_EXT_SLOTS] x 4 MiB CMA chunks OUTSIDE mm->mmap_sem
                 * via unlocked_ioctl (+0x20): 0 ms mmap_sem contention on Worker 0, 0 failing
                 * 6th-chunk full-CMA scan, and 0 rollback if 4 chunks succeed! */
                long got = syscall(SYS_ioctl, efd, (unsigned long)NX1_EXT_IOC_ALLOC,
                                   (unsigned long)max_want);
                if (got >= min_want && got <= MAX_EXT_SLOTS) {
                    size_t try_len = (size_t)got * CHUNK_4M;
                    em = g_real_mmap64(NULL, try_len, PROT_READ | PROT_WRITE,
                                       MAP_SHARED, efd, 0);
                    if (em != MAP_FAILED) {
                        mapped_slots = (int)got;
                        mapped_len   = try_len;
                    }
                } else if (got < 0 && (errno == ENOTTY || errno == ENOSYS)) {
                    need_mmap_loop = 1;
                }
            }
            if (em == MAP_FAILED && need_mmap_loop) {
                static const int k_try_steps[] = { 6, 5, 4 };
                int tried_max = 0;
                if (max_want > 6) {
                    size_t try_len = (size_t)max_want * CHUNK_4M;
                    em = g_real_mmap64(NULL, try_len, PROT_READ | PROT_WRITE,
                                       MAP_SHARED, efd, 0);
                    if (em != MAP_FAILED) {
                        mapped_slots = max_want;
                        mapped_len   = try_len;
                    }
                    tried_max = 1;
                }
                if (em == MAP_FAILED) {
                    for (size_t i = 0; i < sizeof(k_try_steps) / sizeof(k_try_steps[0]); i++) {
                        int want = k_try_steps[i];
                        if (want > max_want || want < min_want) continue;
                        if (tried_max && want == max_want) continue;
                        size_t try_len = (size_t)want * CHUNK_4M;
                        em = g_real_mmap64(NULL, try_len, PROT_READ | PROT_WRITE,
                                           MAP_SHARED, efd, 0);
                        if (em != MAP_FAILED) {
                            mapped_slots = want;
                            mapped_len   = try_len;
                            break;
                        }
                    }
                }
            }
            if (em != MAP_FAILED && mapped_len > 0) {
                /* Fault ONLY page 0 of each 4 MiB chunk (5 faults = <0.05 ms vs 5,120
                 * faults = 150+ ms!): verified in #1456 mdmadev_ioctl (0xc01db0e8:
                 * nr_pages = 1) and nx1_exfat_burst_dio_write (0 PTEs needed)! */
                volatile uint8_t *p = (volatile uint8_t *)em;
                for (size_t off = 0; off < mapped_len; off += CHUNK_4M) {
                    p[off] = 0U;
                }
            }
        }
    }

    if (lowered_nice) {
        (void)syscall(SYS_setpriority, PRIO_PROCESS, 0, WORKER_NICE_VAL);
    }

    int installed = 0;
    pthread_mutex_lock(&g_slot_mu);
    if (em != MAP_FAILED && mapped_slots >= MIN_EXT_SLOTS &&
        !g_unmapping && g_burst_base != NULL &&
        g_pool_gen == gen && g_slot_count == BASE_SLOTS && g_ext_base == NULL) {
        g_ext_fd      = efd;
        g_ext_base    = (uint8_t *)em;
        g_ext_slots   = mapped_slots;
        g_ext_map_len = mapped_len;
        g_ext_rr      = 0;
        g_slot_count  = BASE_SLOTS + mapped_slots;
        g_free_slots += mapped_slots;
        for (int s = BASE_SLOTS; s < g_slot_count; s++) {
            g_slot_busy[s]    = 0;
            g_slot_in_copy[s] = 0;
        }
        installed = 1;
        /* Keep g_ext_attaching = 1 across the sem_post calls so munmap()
         * waits before tearing down the pool/semaphore. */
        pthread_mutex_unlock(&g_slot_mu);

        for (int k = 0; k < mapped_slots; k++) {
            g_real_sem_post((sem_t *)g_real_m_sem);
        }

        pthread_mutex_lock(&g_slot_mu);
        g_ext_attaching = 0;
        pthread_cond_broadcast(&g_slot_cv);
        pthread_mutex_unlock(&g_slot_mu);
        return;
    }

    if (!installed) {
        g_ext_last_fail_ns = mono_ns();
        /* Keep g_ext_attaching = 1 across abort cleanup munmap+close (matching
         * try_detach_ext_pool_locked) so a concurrent remmap never sees EBUSY. */
        pthread_mutex_unlock(&g_slot_mu);
        if (em != MAP_FAILED && mapped_len > 0 && g_real_munmap) g_real_munmap(em, mapped_len);
        if (efd >= 0 && g_real_close) g_real_close(efd);
        pthread_mutex_lock(&g_slot_mu);
    }
    g_ext_attaching = 0;
    pthread_cond_broadcast(&g_slot_cv);
    pthread_mutex_unlock(&g_slot_mu);
}

static void destroy_image_buffer(void *buf) {
    if (!buf) return;
    ensure_sif_syms();
    if (g_real_buf_dtor) g_real_buf_dtor(buf);
    if (g_real_op_delete) g_real_op_delete(buf);
}

/* Free slot in bitmap under g_slot_mu while g_pool_gen == expected_gen, then
 * post semaphore outside g_slot_mu (callers hold active_writers / cb_mu /
 * g_in_fallback_io so munmap cannot tear down or remap the pool concurrently).
 * Only posts on an actual 1 -> 0 transition. */
static void release_slot(int slot_idx, uint64_t expected_gen, fn_void_t write_done_cb) {
    if (slot_idx < 0 || slot_idx >= NUM_SLOTS) return;
    int should_post = 0;
    pthread_mutex_lock(&g_slot_mu);
    if (g_pool_gen == expected_gen && g_slot_busy[slot_idx]) {
        clear_slot_in_copy_locked(slot_idx);
        g_slot_busy[slot_idx] = 0;
        if (g_free_slots < g_slot_count) g_free_slots++;
        g_pending_posts++;
        pthread_cond_broadcast(&g_slot_cv);
        should_post = 1;
    }
    pthread_mutex_unlock(&g_slot_mu);
    if (should_post) {
        if (write_done_cb) {
            write_done_cb();
        } else if (g_real_m_sem && g_real_sem_post) {
            g_real_sem_post((sem_t *)g_real_m_sem);
        }
        pthread_mutex_lock(&g_slot_mu);
        if (g_pending_posts > 0) g_pending_posts--;
        if (g_pending_posts == 0) pthread_cond_broadcast(&g_slot_cv);
        pthread_mutex_unlock(&g_slot_mu);
    }
}

static int writev_all(int fd, struct iovec *iov, int iovcnt, size_t total_bytes) {
    size_t remaining = total_bytes;
    int idx = 0;
    while (remaining > 0 && idx < iovcnt) {
        ssize_t n = writev(fd, &iov[idx], iovcnt - idx);
        if (n < 0) {
            if (errno == EINTR) continue;
            return -1;
        }
        if (n == 0) return -1;
        size_t adv = (size_t)n;
        if (adv > remaining) return -1;
        remaining -= adv;
        if (!g_test_mode && remaining > 0 && (adv & 4095U) != 0U) {
            return -1; /* avoid unaligned O_DIRECT retry after a non-4K short write */
        }
        while (adv > 0 && idx < iovcnt) {
            if (adv >= iov[idx].iov_len) {
                adv -= iov[idx].iov_len;
                idx++;
            } else {
                iov[idx].iov_base = (uint8_t *)iov[idx].iov_base + adv;
                iov[idx].iov_len -= adv;
                adv = 0;
            }
        }
    }
    return (remaining == 0) ? 0 : -1;
}

/* Drain completed jobs strictly in seq order on recursive g_cb_mu.
 * When must_wait == 0 (worker thread), uses atomic pthread_mutex_trylock +
 * Dekker g_cb_pending handoff so workers NEVER block on g_cb_mu (prevents
 * A->B->C re-entrant done_cb deadlock with zero missed-wakeup window).
 * Releases final_slot_idx STRICTLY AFTER done_cb & destroy_image_buffer (0 UAF). */
static void drain_completed_callbacks(int must_wait) {
    pthread_once(&g_cb_mu_once, init_cb_mutex_once);
    if (!must_wait) {
        if (pthread_mutex_trylock(&g_cb_mu) != 0) {
            pthread_mutex_lock(&g_q_mu);
            g_cb_pending = 1;
            pthread_mutex_unlock(&g_q_mu);
            if (pthread_mutex_trylock(&g_cb_mu) != 0) {
                return; /* current g_cb_mu holder will re-check g_cb_pending! */
            }
        }
    } else {
        pthread_mutex_lock(&g_cb_mu);
    }

    for (;;) {
        pthread_mutex_lock(&g_q_mu);
        g_cb_active++;
        g_cb_active_owner = pthread_self();
        for (;;) {
            g_cb_pending = 0;
            file_job_t *j = &g_jobs[g_next_cb_seq & JOB_RING_MASK];
            if (j->in_use && j->seq == g_next_cb_seq && j->done_write) {
                void        *fbuf   = j->final_buf;
                fn_done_cb_t fcb    = j->final_cb;
                fn_void_t    wd_cb  = j->write_done_cb;
                int          fslot  = j->final_slot_idx;
                uint64_t     fgen   = j->final_pool_gen;
                int          failed = j->failed;
                j->final_buf      = NULL;
                j->final_cb       = NULL;
                j->final_slot_idx = -1;
                j->in_use         = 0;
                g_next_cb_seq++;
                pthread_cond_broadcast(&g_q_cv);
                pthread_mutex_unlock(&g_q_mu);

                if (!failed && fcb && fbuf) {
                    fcb(fbuf, 0, 0);
                }
                if (fbuf) {
                    destroy_image_buffer(fbuf);
                }
                if (fslot >= 0) {
                    release_slot(fslot, fgen, wd_cb);
                }

                pthread_mutex_lock(&g_q_mu);
                continue;
            }
            if (!g_cb_pending) break;
        }
        g_cb_active--;
        pthread_cond_broadcast(&g_q_cv);
        pthread_mutex_unlock(&g_q_mu);
        pthread_mutex_unlock(&g_cb_mu);

        /* Post-unlock Dekker check closes the 2-instruction unlock(g_q_mu)->unlock(g_cb_mu) gap */
        pthread_mutex_lock(&g_q_mu);
        int more = g_cb_pending;
        pthread_mutex_unlock(&g_q_mu);
        if (!more) return;
        if (pthread_mutex_trylock(&g_cb_mu) != 0) return;
    }
}

#define DIRENT64_HDR_LEN 19U
#define FAILED_CONT_WAIT_MS 200U

static void record_aborted_path_locked(const char *path);

static pid_t g_mmcqd0_pid = 0;

static int proc_pid_is_mmcqd0(pid_t pid) {
    if (pid <= 0 || !g_real_open64 || !g_real_close) return 0;
    char p[64];
    snprintf(p, sizeof(p), "/proc/%d/comm", (int)pid);
    int fd = g_real_open64(p, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return 0;
    char buf[32];
    ssize_t n = read(fd, buf, sizeof(buf) - 1);
    g_real_close(fd);
    if (n <= 0) return 0;
    buf[n] = '\0';
    while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r')) buf[--n] = '\0';
    return (strcmp(buf, "mmcqd/0") == 0);
}

/* Boost SD card driver queue thread (mmcqd/0) to nice=-20 (matching SIF Main)
 * so SD DMA completion & next-request dispatch (~120 us CPU) never sits behind
 * userspace threads on the single-core Cortex-A9. Serialized by g_noop_checking. */
static void ensure_mmcqd_boost(void) {
    if (g_test_mode || !g_real_open64 || !g_real_close) return;
    if (g_mmcqd0_pid > 0 && proc_pid_is_mmcqd0(g_mmcqd0_pid)) {
        return;
    }
    g_mmcqd0_pid = 0;
    int dfd = g_real_open64("/proc", O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (dfd < 0) return;
    uint8_t dbuf[2048] __attribute__((aligned(8)));
    for (;;) {
        long nread = syscall(SYS_getdents64, dfd, dbuf, sizeof(dbuf));
        if (nread <= 0) break;
        long bpos = 0;
        while (bpos + (long)(DIRENT64_HDR_LEN + 1U) <= nread) {
            uint16_t reclen = 0;
            memcpy(&reclen, dbuf + bpos + 16, sizeof(reclen));
            if (reclen < DIRENT64_HDR_LEN + 1U || (reclen & 7U) != 0U ||
                bpos + (long)reclen > nread) {
                break;
            }
            size_t max_nm = (size_t)reclen - DIRENT64_HDR_LEN;
            if (memchr(dbuf + bpos + DIRENT64_HDR_LEN, '\0', max_nm) != NULL) {
                const char *nm = (const char *)(dbuf + bpos + DIRENT64_HDR_LEN);
                if (nm[0] >= '1' && nm[0] <= '9') {
                    int pid = 0;
                    int all_dig = 1;
                    for (const char *c = nm; *c; c++) {
                        if (*c < '0' || *c > '9' || pid > 1000000) { all_dig = 0; break; }
                        pid = pid * 10 + (*c - '0');
                    }
                    if (all_dig && pid > 0 && proc_pid_is_mmcqd0((pid_t)pid)) {
                        if (syscall(SYS_setpriority, PRIO_PROCESS, pid, MMCQD_NICE_VAL) == 0 &&
                            proc_pid_is_mmcqd0((pid_t)pid)) {
                            g_mmcqd0_pid = (pid_t)pid;
                        }
                        g_real_close(dfd);
                        return;
                    }
                }
            }
            bpos += (long)reclen;
        }
    }
    g_real_close(dfd);
}

static void ensure_sd_noop(void) {
    if (g_test_mode || !g_real_open64 || !g_real_close) return;
    ensure_mmcqd_boost();
    const char *sp = "/sys/block/mmcblk1/queue/scheduler";
    int sfd = g_real_open64(sp, O_RDONLY | O_CLOEXEC);
    if (sfd < 0) return;
    char buf[64];
    ssize_t n = read(sfd, buf, sizeof(buf) - 1);
    g_real_close(sfd);
    if (n <= 0) return;
    buf[n] = '\0';
    if (strstr(buf, "[noop]") != NULL) return;
    int wfd = g_real_open64(sp, O_WRONLY | O_CLOEXEC);
    if (wfd >= 0) {
        if (write(wfd, "noop\n", 5) < 0) {}
        g_real_close(wfd);
    }
}

static int earlier_same_path_active_locked(const file_job_t *j) {
    for (uint64_t s = g_next_cb_seq; s < j->seq; s++) {
        const file_job_t *prev = &g_jobs[s & JOB_RING_MASK];
        if (prev->in_use && prev->seq == s && !prev->done_write &&
            strcasecmp(prev->path, j->path) == 0) {
            return 1;
        }
    }
    return 0;
}

/* Advance g_alloc_gate_seq strictly in contiguous seq order so an aborted later
 * job can NEVER skip past an unreleased earlier job. Caller holds g_q_mu. */
static void advance_alloc_gate_locked(void) {
    int advanced = 0;
    uint32_t max_stag = 0U;
    while (g_alloc_gate_seq < g_next_file_seq) {
        file_job_t *h = &g_jobs[g_alloc_gate_seq & JOB_RING_MASK];
        if (!h->in_use || h->seq != g_alloc_gate_seq || h->alloc_released || h->done_write) {
            if (h->in_use && h->seq == g_alloc_gate_seq && h->alloc_stagger_us > max_stag) {
                max_stag = h->alloc_stagger_us;
            }
            g_alloc_gate_seq++;
            advanced = 1;
        } else {
            break;
        }
    }
    if (advanced) {
        if (max_stag > 0U) {
            uint64_t until = mono_ns() + (uint64_t)max_stag * 1000ULL;
            if (until > g_alloc_gate_until_ns) {
                g_alloc_gate_until_ns = until;
            }
        }
        pthread_cond_broadcast(&g_q_cv);
    }
}

/* Detach 16..24 MiB /dev/nx1_burst_ext back to CMA after prolonged idle so 0 bytes
 * remain held during standby, playback, or 4K video recording.
 * Caller holds g_q_mu (temporarily unlocked during munmap/close or sem rollback). */
static void try_detach_ext_pool_locked(void) {
    if (g_active_writers != 0 || g_next_cb_seq != g_next_file_seq ||
        g_fallback_active != 0 || g_cb_active != 0 || g_draining_unmap) {
        return;
    }

    uint8_t *eb = NULL;
    size_t elen = 0;
    int efd = -1;
    int eslots = 0;
    int taken = 0;

    pthread_mutex_lock(&g_slot_mu);
    eslots = g_ext_slots;
    if (g_ext_base == NULL || eslots < MIN_EXT_SLOTS ||
        g_slot_count != BASE_SLOTS + eslots || g_unmapping ||
        g_ext_attaching || g_in_fallback_io != 0 || g_pending_posts != 0 ||
        g_free_slots != g_slot_count || g_in_copy_slots != 0 ||
        !g_real_m_sem || !g_real_sem_trywait || !g_real_sem_post) {
        pthread_mutex_unlock(&g_slot_mu);
        return;
    }
    for (int s = 0; s < g_slot_count; s++) {
        if (g_slot_busy[s] || g_slot_in_copy[s]) {
            pthread_mutex_unlock(&g_slot_mu);
            return;
        }
    }
    while (taken < eslots && g_real_sem_trywait((sem_t *)g_real_m_sem) == 0) {
        taken++;
    }
    if (taken == eslots) {
        eb = g_ext_base;
        elen = g_ext_map_len;
        efd = g_ext_fd;
        g_ext_base      = NULL;
        g_ext_fd        = -1;
        g_ext_slots     = 0;
        g_ext_map_len   = 0;
        g_ext_rr        = 0;
        g_slot_count    = BASE_SLOTS;
        g_free_slots    = BASE_SLOTS;
        g_ext_attaching = 1; /* serialize re-open until munmap+close complete */
        pthread_cond_broadcast(&g_slot_cv);
        pthread_mutex_unlock(&g_slot_mu);
        pthread_mutex_unlock(&g_q_mu);

        if (eb && elen > 0 && g_real_munmap) g_real_munmap(eb, elen);
        if (efd >= 0 && g_real_close) g_real_close(efd);

        pthread_mutex_lock(&g_slot_mu);
        g_ext_attaching = 0;
        pthread_cond_broadcast(&g_slot_cv);
        pthread_mutex_unlock(&g_slot_mu);
        pthread_mutex_lock(&g_q_mu);
        return;
    }

    /* Producer grabbed a token mid-detach: roll back outside locks while pinning
     * g_ext_attaching so munmap() waits until all tokens are returned. */
    if (taken > 0) {
        g_ext_attaching = 1;
        pthread_mutex_unlock(&g_slot_mu);
        pthread_mutex_unlock(&g_q_mu);

        for (int k = 0; k < taken; k++) {
            g_real_sem_post((sem_t *)g_real_m_sem);
        }

        pthread_mutex_lock(&g_slot_mu);
        g_ext_attaching = 0;
        pthread_cond_broadcast(&g_slot_cv);
        pthread_mutex_unlock(&g_slot_mu);
        pthread_mutex_lock(&g_q_mu);
        return;
    }
    pthread_mutex_unlock(&g_slot_mu);
}

static void *qd2_worker_main(void *arg) {
    uintptr_t worker_id = (uintptr_t)arg;
    if (!g_test_mode) {
        /* Set ONLY this worker thread's nice to WORKER_NICE_VAL (-16) so
         * SIF Main (nice=-20) and mmcqd/0 (nice=-20) always preempt writev(),
         * while di-camera-app GUI/AE threads (nice=-10/-15) cannot preempt a
         * worker mid-plug! Record CAP_SYS_NICE success before toggling nice. */
        if (syscall(SYS_setpriority, PRIO_PROCESS, 0, WORKER_NICE_VAL) == 0) {
            __sync_bool_compare_and_swap(&g_worker_can_renice, 0, 1);
        }
    }
    for (;;) {
        file_job_t *j = NULL;

        pthread_mutex_lock(&g_q_mu);
        for (;;) {
            if (g_workers_stop) {
                pthread_mutex_unlock(&g_q_mu);
                return NULL;
            }
            if (worker_id == 1 && g_ext_attach_wanted && !g_draining_unmap) {
                uint64_t want_gen = g_ext_attach_gen;
                g_ext_attach_wanted = 0;
                pthread_mutex_unlock(&g_q_mu);
                /* NX1_EXT_IOC_ALLOC runs completely outside mm->mmap_sem at nice=-15:
                 * zero mmap_sem contention on Worker 0 & finishes before Shot #1 JPG ends! */
                try_attach_ext_pool(want_gen);
                pthread_mutex_lock(&g_q_mu);
                pthread_cond_broadcast(&g_q_cv);
                continue;
            }
            if (g_active_writers < g_max_writers && g_fallback_active == 0) {
                uint64_t scan = g_next_cb_seq;
                while (scan < g_next_file_seq) {
                    file_job_t *cand = &g_jobs[scan & JOB_RING_MASK];
                    if (cand->in_use && cand->seq == scan && !cand->assigned) {
                        /* NEVER skip an unassigned same-path-blocked job B to claim C:
                         * C cannot pass alloc_gate until B completes anyway, so stopping
                         * here guarantees a worker is always free to claim B immediately
                         * when A finishes (prevents A->done_cb->fallback deadlock!). */
                        if (!earlier_same_path_active_locked(cand)) {
                            j = cand;
                            j->assigned = 1;
                            g_active_writers++;
                        }
                        break;
                    }
                    scan++;
                }
                if (j) break;
            }

            int is_fully_idle = (worker_id == 0 && g_active_writers == 0 &&
                                 g_next_cb_seq == g_next_file_seq && g_fallback_active == 0 &&
                                 g_cb_active == 0 && !g_draining_unmap);
            int waiting_for_data = 0;
            if (g_sync_deferred && g_next_cb_seq >= g_sync_file_boundary &&
                g_active_writers == 1 && g_next_file_seq == g_next_cb_seq + 1 &&
                !g_fallback_active && !g_cb_active && !g_draining_unmap) {
                const file_job_t *head = &g_jobs[g_next_cb_seq & JOB_RING_MASK];
                waiting_for_data = head->in_use && head->seq == g_next_cb_seq && head->assigned &&
                                   !head->failed && !head->aborted && head->written > 0 &&
                                   head->written == head->pushed && head->pushed < head->total_chunks;
            }
            if ((is_fully_idle || waiting_for_data) && g_sync_deferred && !g_sync_in_progress) {
                uint32_t flush_ms = sync_idle_flush_ms();
                uint64_t flush_ns = (uint64_t)flush_ms * 1000000ULL;
                uint64_t now = mono_ns();
                uint64_t base_ns = g_last_io_activity_ns;
                if (g_sync_defer_since_ns > base_ns) base_ns = g_sync_defer_since_ns;
                uint64_t elapsed_ns = (now > base_ns) ? (now - base_ns) : 0ULL;
                if (elapsed_ns >= flush_ns) {
                    g_sync_deferred = 0;
                    g_sync_in_progress = 1;
                    pthread_mutex_unlock(&g_q_mu);
                    if (g_real_sync) g_real_sync();
                    pthread_mutex_lock(&g_q_mu);
                    g_sync_in_progress = 0;
                    pthread_cond_broadcast(&g_q_cv);
                    continue;
                }
                uint64_t rem_ns = flush_ns - elapsed_ns;
                uint32_t rem_ms = (rem_ns >= 1000000000ULL)
                                  ? 1000U
                                  : ((uint32_t)rem_ns / 1000000U + 1U);
                struct nx1_timespec sync_dl;
                realtime_plus_ms(&sync_dl, rem_ms);
                (void)nx1_pthread_cond_timedwait(&g_q_cv, &g_q_mu, &sync_dl);
                continue;
            }

            int can_idle_reap = 0;
            if (is_fully_idle) {
                pthread_mutex_lock(&g_slot_mu);
                can_idle_reap = (g_ext_base != NULL && g_ext_slots > 0 &&
                                 g_slot_count > BASE_SLOTS && !g_unmapping);
                pthread_mutex_unlock(&g_slot_mu);
            }
            if (can_idle_reap) {
                struct nx1_timespec idle_dl;
                realtime_plus_ms(&idle_dl, ext_idle_release_ms());
                int wrc = nx1_pthread_cond_timedwait(&g_q_cv, &g_q_mu, &idle_dl);
                if (wrc == ETIMEDOUT) {
                    try_detach_ext_pool_locked();
                }
            } else {
                pthread_cond_wait(&g_q_cv, &g_q_mu);
            }
        }

        /* Process all chunks of file_job_t *j until complete or explicitly aborted */
        while (j->written < j->total_chunks) {
            int have_fdl = 0;
            struct nx1_timespec fdl = {0, 0};
            while (j->pushed <= j->written && !j->aborted && !g_workers_stop) {
                if (j->failed) {
                    /* Fixed 200 ms total deadline (never reset by unrelated g_q_cv
                     * wakeups!) so a mid-file ENOSPC / storageException where upstream
                     * stops sending chunks self-aborts cleanly in <= 200 ms. */
                    if (!have_fdl) {
                        realtime_plus_ms(&fdl, FAILED_CONT_WAIT_MS);
                        have_fdl = 1;
                    }
                    int frc = nx1_pthread_cond_timedwait(&g_q_cv, &g_q_mu, &fdl);
                    if (frc == ETIMEDOUT && j->pushed <= j->written) {
                        j->aborted = 1;
                        record_aborted_path_locked(j->path);
                        break;
                    }
                } else {
                    pthread_cond_wait(&g_q_cv, &g_q_mu);
                }
            }
            if (j->pushed <= j->written) {
                j->failed = 1;
                if (j->aborted) {
                    record_aborted_path_locked(j->path);
                }
                int cfd = j->fd;
                int need_unlink = j->file_opened;
                char abort_path[512];
                if (need_unlink) {
                    memcpy(abort_path, j->path, sizeof(abort_path));
                    abort_path[sizeof(abort_path) - 1] = '\0';
                }
                j->fd = -1;
                j->file_opened = 0;
                pthread_mutex_unlock(&g_q_mu);
                if (cfd >= 0) {
                    if (ftruncate(cfd, 0) != 0) {}
                    if (g_real_close) g_real_close(cfd);
                }
                if (need_unlink && unlink(abort_path) != 0 && errno != ENOENT) {
                    __sync_fetch_and_add(&g_unlink_errors, 1U);
                }
                pthread_mutex_lock(&g_q_mu);
                if (j->pushed > j->written) {
                    continue; /* drain any chunk pushed concurrently before exiting */
                }
                break;
            }

            int is_first_batch = (j->written == 0);
            int need_noop_check = 0;

            /* Give the preceding file's final batch a head start on allocation. */
            if (is_first_batch) {
                while (j->seq > g_alloc_gate_seq && !j->aborted && !g_workers_stop) {
                    pthread_cond_wait(&g_q_cv, &g_q_mu);
                }
                if (!j->aborted && j->seq > 0 && g_alloc_gate_until_ns != 0) {
                    uint64_t now = mono_ns();
                    if (now < g_alloc_gate_until_ns) {
                        uint64_t rem64 = g_alloc_gate_until_ns - now;
                        uint32_t max_ns = ALLOC_STAGGER_MAX_US * 1000U;
                        uint32_t rem_ns = (rem64 > (uint64_t)max_ns) ? max_ns : (uint32_t)rem64;
                        useconds_t slp = (useconds_t)(rem_ns / 1000U);
                        if (slp > 0 && slp <= ALLOC_STAGGER_MAX_US) {
                            pthread_mutex_unlock(&g_q_mu);
                            usleep(slp);
                            pthread_mutex_lock(&g_q_mu);
                        }
                    }
                }
                if (!g_test_mode && !j->aborted && !g_noop_checking) {
                    uint64_t now = mono_ns();
                    if (g_last_noop_ns == 0 || (now > g_last_noop_ns && (now - g_last_noop_ns) >= NOOP_CHECK_NS)) {
                        g_noop_checking = 1;
                        need_noop_check = 1;
                    }
                }
            }

            pthread_mutex_lock(&g_slot_mu);
            int ext_active = (g_slot_count > BASE_SLOTS && g_ext_base != NULL && !g_unmapping);
            pthread_mutex_unlock(&g_slot_mu);

            uint32_t max_batch = ext_active ? MAX_BATCH_CHUNKS : MAX_BATCH_BASE_ONLY;
            uint32_t rem = j->total_chunks - j->written;
            uint32_t want_n;
            if (rem <= max_batch) {
                want_n = rem;              /* ext mode: full JPG & full SRW (<=48 MiB) in 1 writev! */
            } else if (!ext_active && rem == (MAX_BATCH_BASE_ONLY + 1U)) {
                want_n = 3U;               /* 8-slot fallback: 6 chunks -> 3+3 */
            } else {
                want_n = ext_active ? 8U : max_batch; /* ext >48 MiB -> 32 MiB; 8-slot -> 20 MiB */
            }

            if (!j->aborted && (j->pushed - j->written) < want_n) {
                uint32_t cur_ready = j->pushed - j->written;
                uint32_t solo_ms;
                if (rem <= 3U || cur_ready < 4U) {
                    solo_ms = COALESCE_FINAL_MS;
                } else if (!ext_active) {
                    solo_ms = COALESCE_IDLE_5TH_MS;
                } else if (cur_ready + 1U >= want_n) {
                    solo_ms = COALESCE_ALMOST_FULL_MS; /* 7/8 or 8/9 ready: <=6ms for final chunk */
                } else {
                    solo_ms = 0U; /* SD bus idle (g_active_writers==1) & >=16 MiB ready: 0 ms kickoff! */
                }
                uint32_t wait_ms = (g_active_writers > 1) ? COALESCE_OVERLAP_MS : solo_ms;
                if (wait_ms > 0U) {
                    struct nx1_timespec deadline;
                    realtime_plus_ms(&deadline, wait_ms);
                    while ((j->pushed - j->written) < want_n && !j->aborted && !g_workers_stop) {
                        /* Producer can supply another chunk iff a slot is free OR already
                         * checked out in copyChunkData(). If both are 0, all slots are
                         * queued/in-flight -> break immediately (zero idle wait, zero deadlock). */
                        pthread_mutex_lock(&g_slot_mu);
                        int can_produce = ((g_free_slots > 0 || g_in_copy_slots > 0) && !g_unmapping);
                        pthread_mutex_unlock(&g_slot_mu);
                        if (!can_produce) break;

                        if (g_active_writers <= 1 && (j->pushed - j->written) >= 4U) {
                            uint32_t now_solo = (!ext_active) ? COALESCE_IDLE_5TH_MS
                                              : (((j->pushed - j->written) + 1U >= want_n)
                                                 ? COALESCE_ALMOST_FULL_MS
                                                 : 0U);
                            if (now_solo == 0U) break;
                            if (wait_ms > now_solo) {
                                struct nx1_timespec tight;
                                realtime_plus_ms(&tight, now_solo);
                                if (ts_less(&tight, &deadline)) {
                                    deadline = tight;
                                }
                                wait_ms = now_solo;
                            }
                        }

                        int rc = nx1_pthread_cond_timedwait(&g_q_cv, &g_q_mu, &deadline);
                        if (rc != 0) break;
                    }
                }
            }

            uint32_t ready = j->pushed - j->written;
            uint32_t n = (ready > want_n) ? want_n : ready;
            /* If splitting an incomplete SRW in ext mode (e.g. solo kickoff when SD bus
             * went idle), slice an exact 4-chunk (16.00 MiB) first batch whenever rem >= 9
             * so the remaining 5..8 chunks (18..32 MiB) stay balanced (11+11.5M / 13+13M)
             * instead of creating an 8+2 (16+16+6 MiB) stub! */
            if (ext_active && !j->aborted && n < rem && n > 4U) {
                if ((rem - 4U) >= 5U && (rem - 4U) <= MAX_BATCH_CHUNKS) {
                    n = 4U;
                } else {
                    n &= ~3U;
                }
            }
            int is_final_batch = (j->written + n == j->total_chunks);

            /* Release alloc_gate right BEFORE final writev() (after open64 & 4K zero-pad)
             * with a 1.5 ms handoff head-start so this worker enters nx1_exfat_direct_IO
             * and acquires g_dio_prep_mu strictly before the next worker wakes up! */
            int release_gate_before_writev = (is_final_batch && !j->aborted);
            if (j->aborted && !j->alloc_released) {
                j->alloc_released = 1;
                advance_alloc_gate_locked();
            }

            /* Snapshot batch descriptors onto stack before releasing g_q_mu */
            qd2_chunk_t batch[MAX_BATCH_CHUNKS];
            struct iovec iov[MAX_BATCH_CHUNKS];
            int iovcnt = 0;
            size_t total_bytes = 0;
            for (uint32_t k = 0; k < n; k++) {
                batch[k] = j->chunks[j->written + k];
                if (batch[k].aligned_len > 0) {
                    iov[iovcnt].iov_base = batch[k].slot_ptr;
                    iov[iovcnt].iov_len  = batch[k].aligned_len;
                    iovcnt++;
                    total_bytes += batch[k].aligned_len;
                }
            }
            char path_copy[512];
            memcpy(path_copy, j->path, sizeof(path_copy));
            path_copy[sizeof(path_copy) - 1] = '\0';
            void *fh = j->fh;
            fn_void_t wd_cb = j->write_done_cb;
            uint32_t total_chunks = j->total_chunks;
            int fd = j->fd;
            int file_opened = j->file_opened;
            int failed = j->failed || j->aborted;

            pthread_mutex_unlock(&g_q_mu);

            if (need_noop_check) {
                ensure_sd_noop();
                pthread_mutex_lock(&g_q_mu);
                g_last_noop_ns  = mono_ns();
                g_noop_checking = 0;
                pthread_mutex_unlock(&g_q_mu);
            }

            /* Perform blocking O_DIRECT file I/O without holding any mutex */
            uint8_t stor_exc = (!failed && fh)
                               ? *(volatile uint8_t *)((uint8_t *)fh + FH_STOR_EXC_OFF) : 0;
            if (stor_exc) failed = 1;

            if (!failed && is_first_batch) {
                int oflags = O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | (g_test_mode ? 0 : O_DIRECT);
                fd = g_real_open64 ? g_real_open64(path_copy, oflags, 0600) : -1;
                if (fd < 0 && !g_test_mode && errno == EINVAL && g_real_open64) {
                    fd = g_real_open64(path_copy, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
                }
                if (fd >= 0) {
                    file_opened = 1;
                } else {
                    failed = 1;
                }
            }

            /* Zero-pad any non-4K tail bytes in the final chunk slot BEFORE releasing
             * alloc_gate & calling writev() so next file's stagger starts cleanly
             * right at our writev() entry. */
            if (!failed && fd >= 0 && iovcnt > 0 && total_bytes > 0) {
                for (uint32_t k = 0; k < n; k++) {
                    if (batch[k].aligned_len > batch[k].raw_len &&
                        batch[k].aligned_len <= CHUNK_4M) {
                        memset((uint8_t *)batch[k].slot_ptr + batch[k].raw_len, 0,
                               batch[k].aligned_len - batch[k].raw_len);
                    }
                }
            }

            if (release_gate_before_writev && !failed && fd >= 0 &&
                iovcnt > 0 && total_bytes > 0) {
                pthread_mutex_lock(&g_q_mu);
                if (!j->alloc_released) {
                    j->alloc_stagger_us = ALLOC_STAGGER_HANDOFF_US;
                    j->alloc_released = 1;
                    advance_alloc_gate_locked();
                }
                pthread_mutex_unlock(&g_q_mu);
            }

            if (!failed && fd >= 0 && iovcnt > 0 && total_bytes > 0) {
                if (writev_all(fd, iov, iovcnt, total_bytes) != 0) {
                    failed = 1;
                }
            }
            if ((is_final_batch || failed) && fd >= 0) {
                if (failed && ftruncate(fd, 0) != 0) {}
                int crc = g_real_close ? g_real_close(fd) : -1;
                if (crc != 0) failed = 1;
                fd = -1;
            }
            if (failed && file_opened) {
                if (unlink(path_copy) != 0 && errno != ENOENT) {
                    __sync_fetch_and_add(&g_unlink_errors, 1U);
                }
                file_opened = 0;
            }

            /* Release non-final chunks immediately; defer final chunk's slot release
             * until AFTER done_cb & destroy_image_buffer in drain_completed_callbacks(). */
            for (uint32_t k = 0; k < n; k++) {
                int is_file_final = (batch[k].chunk_index == total_chunks);
                if (!is_file_final) {
                    if (batch[k].buf) destroy_image_buffer(batch[k].buf);
                    release_slot(batch[k].slot_idx, batch[k].pool_gen, wd_cb);
                }
            }

            pthread_mutex_lock(&g_q_mu);
            j->fd = fd;
            j->file_opened = file_opened;
            if (failed || j->aborted) {
                j->failed = 1;
            }
            int need_late_unlink = (is_final_batch && j->failed && !failed && file_opened);
            if (need_late_unlink) {
                j->file_opened = 0;
            }
            if (is_final_batch) {
                j->final_buf      = batch[n - 1].buf;
                j->final_cb       = batch[n - 1].done_cb;
                j->final_slot_idx = batch[n - 1].slot_idx;
                j->final_pool_gen = batch[n - 1].pool_gen;
            }
            j->written += n;
            if (!is_final_batch && !j->failed && j->written == j->pushed &&
                g_sync_deferred && j->seq >= g_sync_file_boundary) {
                g_sync_defer_since_ns = mono_ns();
                pthread_cond_broadcast(&g_q_cv);
            }
            if (need_late_unlink) {
                pthread_mutex_unlock(&g_q_mu);
                if (unlink(path_copy) != 0 && errno != ENOENT) {
                    __sync_fetch_and_add(&g_unlink_errors, 1U);
                }
                pthread_mutex_lock(&g_q_mu);
            }
        }

        if (!j->alloc_released) {
            j->alloc_released = 1;
            advance_alloc_gate_locked();
        }
        j->done_write = 1;
        uint32_t completed_epoch = j->failed ? 0 : j->burst_epoch;
        uint64_t completed_ns = mono_ns();
        g_last_io_activity_ns = completed_ns;
        g_active_writers--;
        pthread_cond_broadcast(&g_q_cv);
        pthread_mutex_unlock(&g_q_mu);

        nx1_oc_ping(completed_epoch,completed_ns);
        drain_completed_callbacks(0);
    }
    return NULL;
}

static void ensure_workers_started_locked(void) {
    if (g_workers_started || g_workers_starting) return;
    g_workers_starting = 1;
    if (!g_test_mode && access("/mnt/mmc/nx1_disable_qd2", F_OK) == 0) {
        g_max_writers = 1;
        g_sync_coalesce_disabled = 1;
    } else {
        g_max_writers = 2;
        g_sync_coalesce_disabled = 0;
    }
    g_workers_stop = 0;
    if (pthread_create(&g_workers[0], NULL, qd2_worker_main, (void *)(uintptr_t)0) != 0) {
        g_workers_starting = 0;
        return;
    }
    if (pthread_create(&g_workers[1], NULL, qd2_worker_main, (void *)(uintptr_t)1) != 0) {
        /* Require BOTH workers so a re-entrant done_cb on Worker 0 can never starve
         * Worker 1 from draining queued jobs (even when g_max_writers == 1). */
        g_workers_stop = 1;
        pthread_cond_broadcast(&g_q_cv);
        pthread_mutex_unlock(&g_q_mu);
        pthread_join(g_workers[0], NULL);
        pthread_mutex_lock(&g_q_mu);
        g_workers_stop = 0;
        g_workers_starting = 0;
        return;
    }
    g_workers_started  = 1;
    g_workers_starting = 0;
}

static int all_jobs_written_locked(void) {
    for (uint64_t s = g_next_cb_seq; s < g_next_file_seq; s++) {
        const file_job_t *j = &g_jobs[s & JOB_RING_MASK];
        if (j->in_use && j->seq == s && !j->done_write) {
            return 0;
        }
    }
    return 1;
}

static int oldest_incomplete_seq_locked(uint64_t *out_seq) {
    for (uint64_t s = g_next_cb_seq; s < g_next_file_seq; s++) {
        const file_job_t *j = &g_jobs[s & JOB_RING_MASK];
        if (j->in_use && j->seq == s && j->pushed < j->total_chunks && !j->aborted) {
            if (out_seq) *out_seq = s;
            return 1;
        }
    }
    return 0;
}

static int fallback_drain_done_locked(const char *path) {
    uint64_t inc_seq = g_next_file_seq;
    oldest_incomplete_seq_locked(&inc_seq);
    for (uint64_t s = g_next_cb_seq; s < g_next_file_seq; s++) {
        const file_job_t *j = &g_jobs[s & JOB_RING_MASK];
        if (!j->in_use || j->seq != s) continue;
        int same_path = (path && path[0] && strcasecmp(j->path, path) == 0);
        if (s < inc_seq || same_path) {
            if (!j->done_write) return 0;
        }
    }
    return 1;
}

/* Drain for munmap teardown: abort all incomplete jobs and wait until every
 * async writer and callback finishes completely. */
static void drain_all_jobs(int abort_incomplete) {
    pthread_mutex_lock(&g_q_mu);
    if (abort_incomplete) {
        for (uint64_t s = g_next_cb_seq; s < g_next_file_seq; s++) {
            file_job_t *j = &g_jobs[s & JOB_RING_MASK];
            if (j->in_use && j->seq == s && j->pushed < j->total_chunks) {
                j->aborted = 1;
                j->failed  = 1;
            }
        }
        pthread_cond_broadcast(&g_q_cv);
    }
    while (!all_jobs_written_locked() || g_active_writers > 0) {
        pthread_cond_wait(&g_q_cv, &g_q_mu);
    }
    pthread_mutex_unlock(&g_q_mu);
    drain_completed_callbacks(1);
}

static void record_aborted_path_locked(const char *path) {
    if (!path || !path[0]) return;
    for (uint32_t i = 0; i < ABORTED_RING_CAP; i++) {
        if (g_aborted_paths[i][0] && strcasecmp(g_aborted_paths[i], path) == 0) {
            return;
        }
    }
    uint32_t idx = (g_aborted_wr++) & (ABORTED_RING_CAP - 1U);
    strncpy(g_aborted_paths[idx], path, sizeof(g_aborted_paths[idx]) - 1U);
    g_aborted_paths[idx][sizeof(g_aborted_paths[idx]) - 1U] = '\0';
}

static int is_aborted_path_locked(const char *path) {
    if (!path || !path[0]) return 0;
    for (uint32_t i = 0; i < ABORTED_RING_CAP; i++) {
        if (g_aborted_paths[i][0] && strcasecmp(g_aborted_paths[i], path) == 0) {
            return 1;
        }
    }
    return 0;
}

static void clear_aborted_path_locked(const char *path) {
    if (!path || !path[0]) return;
    for (uint32_t i = 0; i < ABORTED_RING_CAP; i++) {
        if (g_aborted_paths[i][0] && strcasecmp(g_aborted_paths[i], path) == 0) {
            g_aborted_paths[i][0] = '\0';
        }
    }
}

static void release_fallback_reservation(void) {
    pthread_mutex_lock(&g_q_mu);
    if (g_fallback_active > 0) g_fallback_active--;
    pthread_cond_broadcast(&g_q_cv);
    pthread_mutex_unlock(&g_q_mu);
}

/* Non-destructive fallback drain: NEVER aborts unrelated incomplete files!
 * Waits for any other thread's active done_cb AND drains all ready callbacks
 * BEFORE acquiring g_fallback_active (so g_fallback_active NEVER overlaps with
 * any other thread's done_cb!), and serializes concurrent cross-thread fallbacks.
 * Returns 1 (without acquiring g_fallback_active) when !is_new_file and the path
 * matched an aborted or newly-aborted async job inside the same g_q_mu lock. */
static int drain_safe_for_fallback(const char *path, int reserve_fallback, int is_new_file) {
    int saw_aborted = 0;
    for (;;) {
        pthread_mutex_lock(&g_q_mu);
        if (path && path[0]) {
            for (uint64_t s = g_next_cb_seq; s < g_next_file_seq; s++) {
                file_job_t *j = &g_jobs[s & JOB_RING_MASK];
                if (j->in_use && j->seq == s && j->pushed < j->total_chunks &&
                    strcasecmp(j->path, path) == 0) {
                    j->aborted = 1;
                    j->failed  = 1;
                    if (!is_new_file) {
                        record_aborted_path_locked(j->path);
                        saw_aborted = 1;
                    }
                }
            }
            if (!is_new_file && is_aborted_path_locked(path)) {
                saw_aborted = 1;
            }
            pthread_cond_broadcast(&g_q_cv);
        }
        while (!fallback_drain_done_locked(path) ||
               (reserve_fallback && !saw_aborted && g_fallback_active > 0 &&
                !pthread_equal(g_fallback_owner, pthread_self()))) {
            pthread_cond_wait(&g_q_cv, &g_q_mu);
        }
        file_job_t *head = &g_jobs[g_next_cb_seq & JOB_RING_MASK];
        int has_ready_cb = (head->in_use && head->seq == g_next_cb_seq && head->done_write);
        int other_cb_running = (g_cb_active > 0 && !pthread_equal(g_cb_active_owner, pthread_self()));
        if (!has_ready_cb && !other_cb_running) {
            if (is_new_file && path && path[0]) {
                clear_aborted_path_locked(path);
            } else if (!is_new_file && path && path[0] && is_aborted_path_locked(path)) {
                saw_aborted = 1;
            }
            if (reserve_fallback && !saw_aborted) {
                g_fallback_owner = pthread_self();
                g_fallback_active++;
            }
            pthread_mutex_unlock(&g_q_mu);
            return saw_aborted;
        }
        pthread_mutex_unlock(&g_q_mu);
        drain_completed_callbacks(1);
    }
}

static file_job_t *find_incomplete_job_locked(const char *path, void *fh,
                                              uint32_t total_chunks,
                                              uint32_t expected_chunk_index) {
    if (!path) return NULL;
    for (uint64_t s = g_next_file_seq; s > g_next_cb_seq; s--) {
        file_job_t *j = &g_jobs[(s - 1) & JOB_RING_MASK];
        if (j->in_use && j->seq == (s - 1) && !j->done_write && !j->aborted &&
            j->pushed < j->total_chunks &&
            (fh == NULL || j->fh == fh) &&
            (total_chunks == 0U || j->total_chunks == total_chunks) &&
            (expected_chunk_index == 0U || j->pushed + 1U == expected_chunk_index) &&
            strcasecmp(j->path, path) == 0) {
            return j;
        }
    }
    return NULL;
}

static void run_sync_slot_fallback(void *fh, void *img_buf, struct sif_file_op *op,
                                   uint8_t stor_exc, fn_void_t wd_cb,
                                   int skip_io, int reserved_fallback, const char *path,
                                   uint64_t expected_gen,
                                   const int *slots, int slot_cnt) {
    int pinned_io = 0;
    int do_io = 0;
    pthread_mutex_lock(&g_slot_mu);
    if (g_burst_base && !g_unmapping && g_pool_gen == expected_gen) {
        g_in_fallback_io++;
        pinned_io = 1;
        do_io = (!skip_io && !stor_exc);
    }
    pthread_mutex_unlock(&g_slot_mu);

    int ok = 0;
    if (do_io && g_real_write_chunks) {
        ok = g_real_write_chunks(fh, op);
    }

    /* Drop g_in_fallback_io immediately after disk I/O (BEFORE g_cb_mu!) so a
     * second fallback waiting on g_cb_mu can NEVER hold g_in_fallback_io while
     * an earlier done_cb calls munmap(). While we hold g_cb_mu below, any other
     * thread's munmap() is blocked in drain_all_jobs(1)->drain_completed_callbacks(1)
     * before reaching g_real_munmap! */
    if (pinned_io) {
        pthread_mutex_lock(&g_slot_mu);
        g_in_fallback_io--;
        pthread_cond_broadcast(&g_slot_cv);
        pthread_mutex_unlock(&g_slot_mu);
    }

    if (reserved_fallback) {
        if (!ok && path && op->chunk_index > 0U && op->chunk_index < op->total_chunks) {
            pthread_mutex_lock(&g_q_mu);
            record_aborted_path_locked(path);
            pthread_mutex_unlock(&g_q_mu);
        }
        release_fallback_reservation();
    }

    pthread_once(&g_cb_mu_once, init_cb_mutex_once);
    pthread_mutex_lock(&g_cb_mu);
    int can_cb = 0;
    pthread_mutex_lock(&g_slot_mu);
    can_cb = (do_io && ok && g_burst_base != NULL && !g_unmapping && g_pool_gen == expected_gen);
    pthread_mutex_unlock(&g_slot_mu);

    pthread_mutex_lock(&g_q_mu);
    g_cb_active++;
    g_cb_active_owner = pthread_self();
    pthread_mutex_unlock(&g_q_mu);
    if (can_cb && op->chunk_index == op->total_chunks && op->done_cb) {
        op->done_cb(img_buf, 0, 0);
    }
    destroy_image_buffer(img_buf);
    pthread_mutex_lock(&g_q_mu);
    g_cb_active--;
    pthread_cond_broadcast(&g_q_cv);
    pthread_mutex_unlock(&g_q_mu);
    pthread_mutex_unlock(&g_cb_mu);

    /* Dekker handoff check: if a worker set g_cb_pending while we held g_cb_mu, drain now */
    pthread_mutex_lock(&g_q_mu);
    int pending = g_cb_pending;
    pthread_mutex_unlock(&g_q_mu);
    if (pending) {
        drain_completed_callbacks(0);
    }

    for (int k = 0; k < slot_cnt; k++) {
        release_slot(slots[k], expected_gen, wd_cb);
    }
}

/* ==================== Exported Interposers ==================== */

int open64(const char *path, int oflag, ...) {
    ensure_libc_syms();
    if (!g_real_open64) { errno = ENOSYS; return -1; }
    mode_t mode = 0;
    int has_mode = ((oflag & O_CREAT) != 0);
    if (has_mode) {
        va_list ap;
        va_start(ap, oflag);
        mode = (mode_t)va_arg(ap, unsigned int);
        va_end(ap);
    }
    int fd = has_mode ? g_real_open64(path, oflag, mode) : g_real_open64(path, oflag);
    if (fd >= 0 && is_active_owner()) {
        const char *burst_path = "/dev/blk_burst";
        if (g_test_mode) {
            const char *ov = getenv("NX1_BURST_TEST_DEV");
            if (ov && ov[0]) burst_path = ov;
        }
        if (strcmp(path, burst_path) == 0) {
            pthread_mutex_lock(&g_slot_mu);
            g_burst_fd = fd;
            pthread_mutex_unlock(&g_slot_mu);
        }
    }
    return fd;
}

int close(int fd) {
    ensure_libc_syms();
    if (!g_real_close) { errno = ENOSYS; return -1; }
    if (fd >= 0 && is_active_owner()) {
        pthread_mutex_lock(&g_slot_mu);
        if (fd == g_burst_fd) g_burst_fd = -1;
        pthread_mutex_unlock(&g_slot_mu);
    }
    return g_real_close(fd);
}

void *mmap64(void *addr, size_t length, int prot, int flags, int fd, int64_t offset) {
    ensure_libc_syms();
    if (!g_real_mmap64) { errno = ENOSYS; return MAP_FAILED; }
    if (is_active_owner() && fd >= 0 && offset == 0 && length == (2U * CHUNK_4M)) {
        /* Hold g_slot_mu across the burst mmap2 syscall so close(fd) cannot race
         * and reuse fd between checking g_burst_fd and executing g_real_mmap64. */
        pthread_mutex_lock(&g_slot_mu);
        if (fd == g_burst_fd && g_burst_base == NULL && !g_unmapping) {
            void *m = g_real_mmap64(addr, BURST_TOTAL_32M, prot, flags, fd, 0);
            if (m != MAP_FAILED) {
                g_burst_base       = (uint8_t *)m;
                g_burst_map_len    = BURST_TOTAL_32M;
                g_ext_fd           = -1;
                g_ext_base         = NULL;
                g_ext_slots        = 0;
                g_ext_map_len      = 0;
                g_ext_attaching    = 0;
                g_ext_last_fail_ns = 0;
                g_sem_upgraded     = 0;
                g_slot_count       = BASE_SLOTS;
                g_free_slots       = BASE_SLOTS;
                g_in_copy_slots    = 0;
                g_base_rr          = 0;
                g_ext_rr           = 0;
                g_unmapping        = 0;
                g_burst_fd         = -1; /* consume once; prevents fd-reuse mismatch */
                g_pool_gen++;
                memset(g_slot_busy, 0, sizeof(g_slot_busy));
                memset(g_slot_in_copy, 0, sizeof(g_slot_in_copy));
                memset(g_slot_copy_owner, 0, sizeof(g_slot_copy_owner));
                pthread_mutex_unlock(&g_slot_mu);
                return m;
            }
            /* Fallback: if 32 MiB failed, map requested 8 MiB and track full length for munmap */
            void *fb = g_real_mmap64(addr, length, prot, flags, fd, 0);
            if (fb != MAP_FAILED) {
                g_fb_mmap_base = fb;
                g_fb_mmap_len  = length;
                g_burst_fd     = -1;
            }
            pthread_mutex_unlock(&g_slot_mu);
            return fb;
        }
        pthread_mutex_unlock(&g_slot_mu);
    }
    return g_real_mmap64(addr, length, prot, flags, fd, offset);
}

int munmap(void *addr, size_t length) {
    ensure_libc_syms();
    if (!g_real_munmap) { errno = ENOSYS; return -1; }
    if (is_active_owner() && addr) {
        int is_ours = 0;
        int waited_our_unmap = 0;
        size_t full_len = length;
        int in_cb_on_self = 0;
        pthread_mutex_lock(&g_q_mu);
        in_cb_on_self = (g_cb_active > 0 && pthread_equal(g_cb_active_owner, pthread_self()));
        pthread_mutex_unlock(&g_q_mu);

        pthread_mutex_lock(&g_slot_mu);
        if (addr == g_fb_mmap_base && g_fb_mmap_len >= length) {
            full_len = g_fb_mmap_len;
            g_fb_mmap_base = NULL;
            g_fb_mmap_len  = 0;
            pthread_mutex_unlock(&g_slot_mu);
            return g_real_munmap(addr, full_len);
        }
        /* Prevent both same-thread AND cross-thread done_cb -> munmap deadlock:
         * if munmap is already in progress on g_burst_base and this caller is either
         * g_unmap_owner or the active done_cb thread that drain_all_jobs is waiting on,
         * return immediately so drain_all_jobs can complete! */
        if (addr == g_burst_base && g_unmapping &&
            (pthread_equal(g_unmap_owner, pthread_self()) || in_cb_on_self)) {
            pthread_mutex_unlock(&g_slot_mu);
            return 0;
        }
        while (addr == g_burst_base && g_unmapping) {
            waited_our_unmap = 1;
            pthread_cond_wait(&g_slot_cv, &g_slot_mu);
        }
        if (waited_our_unmap) {
            pthread_mutex_unlock(&g_slot_mu);
            return 0;
        }
        if (addr == g_burst_base && !g_unmapping) {
            is_ours = 1;
            g_unmapping = 1;
            g_unmap_owner = pthread_self();
            full_len = g_burst_map_len ? g_burst_map_len : length;
            pthread_cond_broadcast(&g_slot_cv);
        }
        pthread_mutex_unlock(&g_slot_mu);

        if (is_ours) {
            pthread_mutex_lock(&g_q_mu);
            g_draining_unmap = 1;
            g_ext_attach_wanted = 0;
            pthread_cond_broadcast(&g_q_cv);
            pthread_mutex_unlock(&g_q_mu);

            drain_all_jobs(1);

            /* Flush any coalesced mid-burst sync() cleanly on teardown (mode switch / shutdown). */
            int need_teardown_sync = 0;
            pthread_mutex_lock(&g_q_mu);
            while (g_sync_in_progress)
                pthread_cond_wait(&g_q_cv,&g_q_mu);
            if (g_sync_deferred) {
                g_sync_deferred = 0;
                need_teardown_sync = 1;
            }
            pthread_mutex_unlock(&g_q_mu);
            if (need_teardown_sync && g_real_sync) {
                g_real_sync();
            }
            nx1_oc_on_release(0);

            uint8_t *eb = NULL;
            size_t elen = 0;
            int efd = -1;
            int eslots = 0;
            pthread_mutex_lock(&g_slot_mu);
            /* Reclaim any slot checked out on THIS thread (cannot be copying while inside munmap!),
             * then wait UNCONDITIONALLY until every other thread's in-copy slot, fallback I/O,
             * ext attach, and pending sem_post completes (zero unmap-while-in-use UAF!). */
            for (int s = 0; s < NUM_SLOTS; s++) {
                if (g_slot_in_copy[s] && pthread_equal(g_slot_copy_owner[s], pthread_self())) {
                    clear_slot_in_copy_locked(s);
                    if (g_slot_busy[s]) {
                        g_slot_busy[s] = 0;
                        if (g_free_slots < g_slot_count) g_free_slots++;
                    }
                }
            }
            while (g_in_fallback_io > 0 || g_ext_attaching ||
                   g_in_copy_slots > 0 || g_pending_posts > 0) {
                pthread_cond_wait(&g_slot_cv, &g_slot_mu);
            }
            g_pool_gen++; /* all queued/in-copy slots & posts drained; invalidate generation */
            eb = g_ext_base;
            elen = g_ext_map_len;
            efd = g_ext_fd;
            eslots = g_ext_slots;
            g_ext_base    = NULL;
            g_ext_fd      = -1;
            g_ext_slots   = 0;
            g_ext_map_len = 0;
            pthread_mutex_unlock(&g_slot_mu);

            if (eslots > 0 && g_real_m_sem && g_real_sem_trywait) {
                for (int k = 0; k < eslots; k++) {
                    (void)g_real_sem_trywait((sem_t *)g_real_m_sem);
                }
            }
            if (eb && elen > 0) (void)g_real_munmap(eb, elen);
            if (efd >= 0 && g_real_close) g_real_close(efd);
            int rc = g_real_munmap(addr, full_len);

            pthread_mutex_lock(&g_slot_mu);
            g_burst_base       = NULL;
            g_burst_map_len    = 0;
            g_sem_upgraded     = 0;
            g_ext_last_fail_ns = 0;
            g_slot_count       = 0;
            g_free_slots       = 0;
            g_in_copy_slots    = 0;
            g_base_rr          = 0;
            g_ext_rr           = 0;
            g_unmapping        = 0;
            memset(g_slot_busy, 0, sizeof(g_slot_busy));
            memset(g_slot_in_copy, 0, sizeof(g_slot_in_copy));
            memset(g_slot_copy_owner, 0, sizeof(g_slot_copy_owner));
            pthread_cond_broadcast(&g_slot_cv);
            pthread_mutex_unlock(&g_slot_mu);

            pthread_mutex_lock(&g_q_mu);
            g_draining_unmap = 0;
            memset(g_aborted_paths, 0, sizeof(g_aborted_paths));
            pthread_cond_broadcast(&g_q_cv);
            pthread_mutex_unlock(&g_q_mu);

            return rc;
        }
    }
    return g_real_munmap(addr, length);
}

int sem_init(sem_t *sem, int pshared, unsigned int value) {
    ensure_libc_syms();
    if (!g_real_sem_init) { errno = ENOSYS; return -1; }
    if (is_active_owner() && value == 2U) {
        int have_pool = 0;
        pthread_mutex_lock(&g_slot_mu);
        have_pool = (g_slot_count == BASE_SLOTS && g_burst_base != NULL && !g_unmapping);
        pthread_mutex_unlock(&g_slot_mu);
        if (have_pool) {
            ensure_sif_syms();
            if (g_real_m_sem && (void *)sem == g_real_m_sem) {
                int rc = g_real_sem_init(sem, pshared, BASE_SLOTS);
                if (rc == 0) {
                    pthread_mutex_lock(&g_slot_mu);
                    if (g_slot_count == BASE_SLOTS && g_burst_base != NULL && !g_unmapping) {
                        g_sem_upgraded = 1;
                    }
                    pthread_mutex_unlock(&g_slot_mu);
                }
                return rc;
            }
        }
    }
    return g_real_sem_init(sem, pshared, value);
}

static void request_ext_preattach(void) {
    int need = 0;
    uint64_t pre_gen = 0;
    pthread_mutex_lock(&g_slot_mu);
    if (g_burst_base != NULL && !g_unmapping && g_sem_upgraded &&
        g_slot_count == BASE_SLOTS && g_ext_base == NULL && !g_ext_attaching) {
        uint64_t now = mono_ns();
        if (g_ext_last_fail_ns == 0 ||
            (now > g_ext_last_fail_ns &&
             (now - g_ext_last_fail_ns) >= EXT_RETRY_COOLDOWN_NS)) {
            need = 1;
            pre_gen = g_pool_gen;
        }
    }
    pthread_mutex_unlock(&g_slot_mu);
    if (!need) return;

    ensure_libc_syms();
    ensure_sif_syms();
    pthread_mutex_lock(&g_q_mu);
    if (!g_draining_unmap) {
        ensure_workers_started_locked();
        if (g_workers_started && !g_ext_attach_wanted) {
            g_ext_attach_wanted = 1;
            g_ext_attach_gen    = pre_gen;
            pthread_cond_broadcast(&g_q_cv);
        }
    }
    pthread_mutex_unlock(&g_q_mu);
}

void *_ZN7DscJPEG14getWriteBufferEv(void *self) {
    if (!is_active_owner()) {
        ensure_sif_syms();
        return g_real_get_wbuf ? g_real_get_wbuf(self) : NULL;
    }
    pthread_mutex_lock(&g_slot_mu);
    for (;;) {
        int cnt = g_slot_count;
        if (!g_burst_base || cnt < BASE_SLOTS || cnt > NUM_SLOTS || g_unmapping) {
            pthread_mutex_unlock(&g_slot_mu);
            ensure_sif_syms();
            return g_real_get_wbuf ? g_real_get_wbuf(self) : NULL;
        }
        int chosen = -1;
        /* Always prefer /dev/blk_burst base slots 0..7 (0.25 ms/MiB fast direct_IO)
         * before spilling into /dev/nx1_burst_ext slots 8..cnt-1 (1.00 ms/MiB)! */
        int bs = g_base_rr & (BASE_SLOTS - 1);
        for (int i = 0; i < BASE_SLOTS; i++) {
            if (!g_slot_busy[bs]) {
                chosen = bs;
                g_base_rr = (bs + 1) & (BASE_SLOTS - 1);
                break;
            }
            bs = (bs + 1) & (BASE_SLOTS - 1);
        }
        if (chosen < 0 && cnt > BASE_SLOTS) {
            int ecnt = cnt - BASE_SLOTS;
            int er = (g_ext_rr >= 0 && g_ext_rr < ecnt) ? g_ext_rr : 0;
            for (int i = 0; i < ecnt; i++) {
                int s = BASE_SLOTS + er;
                if (!g_slot_busy[s]) {
                    chosen = s;
                    g_ext_rr = (er + 1 >= ecnt) ? 0 : (er + 1);
                    break;
                }
                if (++er >= ecnt) er = 0;
            }
        }
        if (chosen >= 0) {
            g_slot_busy[chosen] = 1;
            if (!g_slot_in_copy[chosen]) {
                g_slot_in_copy[chosen] = 1;
                g_slot_copy_owner[chosen] = pthread_self();
                g_in_copy_slots++;
            }
            if (g_free_slots > 0) g_free_slots--;
            uint8_t *ret = slot_ptr_of_locked(chosen);
            int needs_ext = cnt==BASE_SLOTS && g_sem_upgraded && !g_ext_base && !g_ext_attaching;
            pthread_mutex_unlock(&g_slot_mu);
            if (needs_ext) request_ext_preattach();
            return (void *)ret;
        }
        pthread_cond_wait(&g_slot_cv, &g_slot_mu);
    }
}

void _ZN14DscFileHandler7operateEP13tImage_buffer(void *fh, void *img_buf) {
    ensure_libc_syms();
    ensure_sif_syms();
    pthread_once(&g_cb_mu_once, init_cb_mutex_once);

    if (!is_active_owner() || !fh || !img_buf) {
        if (g_real_operate) g_real_operate(fh, img_buf);
        return;
    }

    struct sif_file_op *op = *(struct sif_file_op **)((uint8_t *)img_buf + IMG_BUF_FILEOP_OFF);
    if (!op) {
        drain_safe_for_fallback(NULL, 1, 0);
        if (g_real_operate) g_real_operate(fh, img_buf);
        release_fallback_reservation();
        return;
    }

    fn_void_t wd_cb = *(fn_void_t *)((uint8_t *)fh + FH_WRITE_DONE_OFF);
    size_t vec_n = (op->vec_begin && op->vec_end && op->vec_end >= op->vec_begin)
                   ? (size_t)(op->vec_end - op->vec_begin) : 0;
    int fallback_slots[NUM_SLOTS];
    int fallback_slot_cnt = 0;
    int slot_idx = -1;
    int pool_ready = 0;
    int hit_unmapping_slot = 0;
    uint64_t pool_gen = 0;

    /* Single atomic g_slot_mu snapshot: zero gap between pool check and slot scan */
    pthread_mutex_lock(&g_slot_mu);
    if (g_burst_base != NULL && g_slot_count >= BASE_SLOTS) {
        pool_gen = g_pool_gen;
        for (size_t vi = 0; vi < vec_n; vi++) {
            int s = slot_index_of_locked(op->vec_begin[vi].ptr, 0);
            if (s >= 0) {
                int dup = 0;
                for (int k = 0; k < fallback_slot_cnt; k++) {
                    if (fallback_slots[k] == s) { dup = 1; break; }
                }
                if (!dup && fallback_slot_cnt < NUM_SLOTS) {
                    fallback_slots[fallback_slot_cnt++] = s;
                }
            }
        }
        if (g_unmapping) {
            hit_unmapping_slot = (fallback_slot_cnt > 0);
        } else {
            pool_ready = 1;
            if (vec_n == 1) {
                slot_idx = slot_index_of_locked(op->vec_begin[0].ptr, 1);
            }
        }
    }
    pthread_mutex_unlock(&g_slot_mu);

    if (hit_unmapping_slot) {
        /* Pool is being munmap'd right now: release in-copy slots & tokens, wake
         * munmap(), and NEVER forward old burst slot to real operate! */
        for (int k = 0; k < fallback_slot_cnt; k++) {
            release_slot(fallback_slots[k], pool_gen, wd_cb);
        }
        destroy_image_buffer(img_buf);
        return;
    }
    if (!pool_ready) {
        int is_new = (op->chunk_index == 1U);
        int saw_ab = drain_safe_for_fallback(op->path_cstr, 1, is_new);
        if (!is_new && saw_ab) {
            destroy_image_buffer(img_buf);
            return;
        }
        if (g_real_operate) g_real_operate(fh, img_buf);
        release_fallback_reservation();
        return;
    }

    const char *path = op->path_cstr;
    size_t path_len = path ? strlen(path) : 0;
    uint8_t stor_exc = *(volatile uint8_t *)((uint8_t *)fh + FH_STOR_EXC_OFF);

    int path_ok = (path != NULL) && (path_len > 0) && (path_len < 512U) &&
                  (strncmp(path, "/mnt/mmc/", 9) == 0 || (g_test_mode && path[0] == '/'));
    int non_final_aligned = (vec_n == 1) &&
                            (op->chunk_index == op->total_chunks ||
                             (op->vec_begin[0].len & 4095U) == 0U);

    int shape_ok = path_ok && (slot_idx >= 0) && non_final_aligned &&
                   (op->vec_begin[0].len <= CHUNK_4M) &&
                   (op->total_chunks >= 1U) && (op->total_chunks <= MAX_JOB_CHUNKS) &&
                   (op->chunk_index >= 1U) && (op->chunk_index <= op->total_chunks);

    if (shape_ok) {
        uint32_t raw_len = op->vec_begin[0].len;
        size_t aligned_len = (size_t)((raw_len + 4095U) & ~4095U);

        pthread_mutex_lock(&g_q_mu);
        file_job_t *mid_job = (op->chunk_index > 1U)
                              ? find_incomplete_job_locked(path, fh, op->total_chunks,
                                                           op->chunk_index)
                              : NULL;
        int is_mid_file = (mid_job != NULL);
        int blocked_by_incomplete = (op->chunk_index == 1U &&
                                     oldest_incomplete_seq_locked(NULL));

        if (!g_draining_unmap && !blocked_by_incomplete &&
            (op->chunk_index == 1U || is_mid_file) &&
            (!stor_exc || is_mid_file)) {
            ensure_workers_started_locked();
            if (g_workers_started) {
                file_job_t *j = NULL;
                int can_push = 1;
                if (op->chunk_index == 1U) {
                    while (g_next_file_seq - g_next_cb_seq >= JOB_RING_CAP &&
                           !g_draining_unmap) {
                        pthread_cond_wait(&g_q_cv, &g_q_mu);
                    }
                    if (g_draining_unmap || oldest_incomplete_seq_locked(NULL)) {
                        can_push = 0;
                    }
                } else {
                    j = find_incomplete_job_locked(path, fh, op->total_chunks, op->chunk_index);
                    if (!j) can_push = 0;
                }

                /* Final atomic check under g_q_mu -> g_slot_mu: verify pool generation
                 * has NOT changed AND clear g_slot_in_copy[slot_idx] atomically with
                 * j->pushed++ (zero window where workers see in_copy==0 before pushed++!). */
                int want_ext_attach = 0;
                if (can_push) {
                    pthread_mutex_lock(&g_slot_mu);
                    int gen_valid = (!g_unmapping && g_burst_base != NULL &&
                                     g_pool_gen == pool_gen &&
                                     slot_index_of_locked(op->vec_begin[0].ptr, 1) == slot_idx);
                    if (gen_valid) {
                        clear_slot_in_copy_locked(slot_idx);
                        if (op->chunk_index == 1U && !stor_exc &&
                            g_sem_upgraded && g_slot_count == BASE_SLOTS &&
                            g_ext_base == NULL && !g_ext_attaching) {
                            uint64_t now = mono_ns();
                            if (g_ext_last_fail_ns == 0 ||
                                (now > g_ext_last_fail_ns &&
                                 (now - g_ext_last_fail_ns) >= EXT_RETRY_COOLDOWN_NS)) {
                                want_ext_attach = 1;
                            }
                        }
                    }
                    pthread_mutex_unlock(&g_slot_mu);
                    if (!gen_valid) can_push = 0;
                }

                if (can_push) {
                    if (op->chunk_index == 1U) {
                        clear_aborted_path_locked(path);
                        uint64_t seq = g_next_file_seq++;
                        j = &g_jobs[seq & JOB_RING_MASK];
                        memset(j, 0, sizeof(*j));
                        j->in_use         = 1;
                        j->burst_epoch    = burst_epoch();
                        j->seq            = seq;
                        j->fh             = fh;
                        j->write_done_cb  = wd_cb;
                        j->total_chunks   = op->total_chunks;
                        j->fd             = -1;
                        j->final_slot_idx = -1;
                        memcpy(j->path, path, path_len + 1U);
                    }
                    qd2_chunk_t *c = &j->chunks[j->pushed];
                    c->buf         = img_buf;
                    c->slot_ptr    = op->vec_begin[0].ptr;
                    c->slot_idx    = slot_idx;
                    c->pool_gen    = pool_gen;
                    c->raw_len     = raw_len;
                    c->aligned_len = aligned_len;
                    c->chunk_index = op->chunk_index;
                    c->done_cb     = op->done_cb;
                    j->pushed++;
                    /* No per-chunk clock syscall. Until completion next_cb_seq
                     * trails next_file_seq. The worker timestamps completion. */
                    /* Backup trigger if ext CMA was still detached (e.g. cooldown elapsed) */
                    if (want_ext_attach && !g_ext_attach_wanted) {
                        g_ext_attach_wanted = 1;
                        g_ext_attach_gen    = pool_gen;
                    }

                    pthread_cond_broadcast(&g_q_cv);
                    pthread_mutex_unlock(&g_q_mu);
                    return;
                }
            }
        }
        pthread_mutex_unlock(&g_q_mu);
    }

    /* Slot(s) taking fallback are no longer in copyChunkData(): clear in_copy
     * and wake any worker waiting on producer liveness. */
    if (fallback_slot_cnt > 0) {
        pthread_mutex_lock(&g_q_mu);
        pthread_mutex_lock(&g_slot_mu);
        if (g_pool_gen == pool_gen) {
            for (int k = 0; k < fallback_slot_cnt; k++) {
                clear_slot_in_copy_locked(fallback_slots[k]);
            }
        }
        pthread_mutex_unlock(&g_slot_mu);
        pthread_cond_broadcast(&g_q_cv);
        pthread_mutex_unlock(&g_q_mu);
    }

    /* Fallback path: check if this continuation belongs to an active OR already-aborted
     * async job for the same path so late continuation chunks NEVER reach g_real_write_chunks
     * without chunk 1. Unrelated incomplete files stay alive and intact! */
    int aborted_mid = 0;
    if (op->chunk_index > 1U && path_ok) {
        pthread_mutex_lock(&g_q_mu);
        for (uint64_t s = g_next_file_seq; s > g_next_cb_seq; s--) {
            file_job_t *j = &g_jobs[(s - 1) & JOB_RING_MASK];
            if (j->in_use && j->seq == (s - 1) && !j->done_write &&
                strcasecmp(j->path, path) == 0) {
                j->aborted = 1;
                j->failed  = 1;
                record_aborted_path_locked(j->path);
                aborted_mid = 1;
                pthread_cond_broadcast(&g_q_cv);
                break;
            }
        }
        if (!aborted_mid && is_aborted_path_locked(path)) {
            aborted_mid = 1;
        }
        pthread_mutex_unlock(&g_q_mu);
    }

    int is_new_file = (op->chunk_index == 1U);
    int reserve = !aborted_mid;
    int saw_ab = drain_safe_for_fallback(path_ok ? path : NULL, reserve, is_new_file);
    if (!is_new_file && saw_ab) {
        aborted_mid = 1;
        reserve = 0; /* drain_safe_for_fallback skipped reservation when saw_ab == 1 */
    }
    int need_slot_fb = (aborted_mid || fallback_slot_cnt > 0);
    if (need_slot_fb) {
        run_sync_slot_fallback(fh, img_buf, op, stor_exc, wd_cb,
                               aborted_mid, reserve, path_ok ? path : NULL, pool_gen,
                               fallback_slots, fallback_slot_cnt);
        return;
    }
    if (g_real_operate) g_real_operate(fh, img_buf);
    if (reserve) release_fallback_reservation();
}

/* ==================== S2 Still-Capture CMA Pre-Attach & RAW+JPG Dedup ==================== */

typedef void (*fn_run_from_cap_t)(void *self);
typedef void (*fn_copy_img_data_t)(void *self, void *vec_ptr, void *gps_ptr);
static pthread_once_t     g_cap_still_once       = PTHREAD_ONCE_INIT;
static void              *g_real_capture_still   = NULL;
static pthread_once_t     g_run_cap_once         = PTHREAD_ONCE_INIT;
static fn_run_from_cap_t  g_real_run_from_cap    = NULL;
static pthread_once_t     g_copy_img_once        = PTHREAD_ONCE_INIT;
static fn_copy_img_data_t g_real_copy_img_data   = NULL;

/* Verified ARM32 libstdc++ std::vector<sCaptureInfo*> + sCaptureInfo + sImgComposition (0x68 B) */
struct sif_cap_vec {
    void **begin;
    void **end;
    void **cap;
};

struct sif_img_comp {
    uint32_t enc_type;      /* +0x00: 0=JPG, 1=SRW, 2=MPO */
    uint32_t pad04;         /* +0x04 */
    uint32_t raw_addr;      /* +0x08 */
    uint32_t pad0c[4];      /* +0x0c..+0x18 */
    uint32_t raw_size;      /* +0x1c */
    uint32_t pad20[3];      /* +0x20..+0x28 */
    uint32_t main_width;    /* +0x2c */
    uint32_t main_height;   /* +0x30 */
    uint32_t main_addr;     /* +0x34 */
    uint32_t main_size;     /* +0x38 */
    uint32_t pad3c;         /* +0x3c */
    uint32_t scr_width;     /* +0x40 */
    uint32_t scr_height;    /* +0x44 */
    uint32_t scr_addr;      /* +0x48 */
    uint32_t scr_size;      /* +0x4c */
    uint32_t pad50;         /* +0x50 */
    uint32_t thumb_width;   /* +0x54 */
    uint32_t thumb_height;  /* +0x58 */
    uint32_t thumb_addr;    /* +0x5c */
    uint32_t thumb_size;    /* +0x60 */
    uint32_t pad64;         /* +0x64 */
};
_Static_assert(sizeof(struct sif_img_comp) == 0x68U, "sImgComposition size must be 0x68");
_Static_assert(offsetof(struct sif_img_comp, raw_addr)   == 0x08U, "raw_addr off");
_Static_assert(offsetof(struct sif_img_comp, raw_size)   == 0x1cU, "raw_size off");
_Static_assert(offsetof(struct sif_img_comp, main_addr)  == 0x34U, "main_addr off");
_Static_assert(offsetof(struct sif_img_comp, main_size)  == 0x38U, "main_size off");
_Static_assert(offsetof(struct sif_img_comp, scr_addr)   == 0x48U, "scr_addr off");
_Static_assert(offsetof(struct sif_img_comp, scr_size)   == 0x4cU, "scr_size off");
_Static_assert(offsetof(struct sif_img_comp, thumb_addr) == 0x5cU, "thumb_addr off");
_Static_assert(offsetof(struct sif_img_comp, thumb_size) == 0x60U, "thumb_size off");

/* Per-shot RAW+JPG pairing tracker (strictly scoped to one ImageGenerator::runFromCapture
 * invocation on the same thread; leaf mutex never nests inside g_q_mu or g_slot_mu). */
static pthread_mutex_t g_cap_mu             = PTHREAD_MUTEX_INITIALIZER;
static int             g_cap_in_progress    = 0;
static pthread_t       g_cap_tid;
static int             g_cap_jpg_valid      = 0;
static uint32_t        g_cap_jpg_main_addr  = 0;
static uint32_t        g_cap_jpg_main_size  = 0;
static uint32_t        g_cap_jpg_scr_addr   = 0;
static uint32_t        g_cap_jpg_scr_size   = 0;
static uint32_t        g_cap_jpg_thumb_addr = 0;
static uint32_t        g_cap_jpg_thumb_size = 0;

static void resolve_cap_still_once(void) {
    g_real_capture_still = dlsym(RTLD_NEXT, "mm_camera_capture_still");
}

static void resolve_run_cap_once(void) {
    g_real_run_from_cap = (fn_run_from_cap_t)dlsym(RTLD_NEXT, "_ZN14ImageGenerator14runFromCaptureEv");
}

static void resolve_copy_img_once(void) {
    g_real_copy_img_data = (fn_copy_img_data_t)dlsym(
        RTLD_NEXT, "_ZN8DscImage13CopyImageDataERSt6vectorIP12sCaptureInfoSaIS2_EEP8sGpsInfo");
}

static int srw_dedup_disabled(void) {
    if (g_test_mode) {
        const char *dis = getenv("NX1_BURST_DISABLE_SRW_DEDUP");
        if (dis && dis[0] == '1') return 1;
    }
    return 0;
}

static void *__attribute__((used, noinline)) nx1_capture_still_prep(uint32_t cap_type) {
    ensure_libc_syms();
    if (is_active_owner()) {
        request_ext_preattach();
        nx1_oc_on_s2_press(cap_type);
    }
    pthread_once(&g_cap_still_once, resolve_cap_still_once);
    return g_real_capture_still;
}

/* Transparent ARM32 AAPCS tail-call interposer for libcapture-fw-prod.so's
 * mm_camera_capture_still (called ONLY on still-photo S2 press, BEFORE A7
 * begins shutter/sensor capture; NEVER on boot/hibernation/idle/playback/4K).
 * Passes r2 (verified di-camera-app mm_capture_type enum: 1=SINGLE,
 * 2=CONTINUOUS, 3=CONTICONTI, 4=BURST) into nx1_capture_still_prep() while
 * preserving r0..r3, all callee-saved registers, lr, AND exact caller SP so
 * large by-value struct arguments on the stack are forwarded bit-identically. */
__attribute__((naked)) void mm_camera_capture_still(void) {
    __asm__ volatile (
        "push {r0, r1, r2, r3, r4, lr}\n"
        "mov  r0, r2\n"
        "bl   nx1_capture_still_prep\n"
        "mov  ip, r0\n"
        "pop  {r0, r1, r2, r3, r4, lr}\n"
        "cmp  ip, #0\n"
        "bxne ip\n"
        "mvn  r0, #0\n"
        "bx   lr\n"
    );
}

/* Backup still-capture pre-attach hook + RAW+JPG per-shot bracket in libmm-photo.so.
 * ImageGenerator::runFromCapture saves external JPG (i=1) then companion SRW (i=2)
 * sequentially on this thread for RAW+JPG; RAW-only calls CopyImageData(SRW) once
 * with g_cap_jpg_valid == 0 and is NEVER modified. */
void _ZN14ImageGenerator14runFromCaptureEv(void *self) {
    ensure_libc_syms();
    int track = is_active_owner();
    if (track) {
        request_ext_preattach();
        nx1_oc_ping(burst_epoch(),mono_ns());
        pthread_mutex_lock(&g_cap_mu);
        g_cap_in_progress = 1;
        g_cap_tid         = pthread_self();
        g_cap_jpg_valid   = 0;
        pthread_mutex_unlock(&g_cap_mu);
    }
    pthread_once(&g_run_cap_once, resolve_run_cap_once);
    if (g_real_run_from_cap) {
        g_real_run_from_cap(self);
    }
    if (track) {
        pthread_mutex_lock(&g_cap_mu);
        if (pthread_equal(g_cap_tid, pthread_self())) {
            g_cap_in_progress = 0;
            g_cap_jpg_valid   = 0;
        }
        pthread_mutex_unlock(&g_cap_mu);
    }
}

/* RAW+JPG companion SRW embedded-preview deduplicator (r114):
 * In RAW+JPG mode, NX1 writes the exact same 6.5..11 MB 28MP SuperFine JPEG TWICE
 * (once as SAM_xxxx.JPG and again inside SAM_xxxx.SRW SubIFD[0]). In-camera playback
 * & 14x zoom read SAM_xxxx.JPG (CSDCFDir::Listup), and PC RAW converters decode the
 * untouched 12/14-bit RAW payload in SubIFD[1].
 * When a companion SRW immediately follows its matching external JPG inside the same
 * ImageGenerator::runFromCapture() call, temporarily alias SubIFD[0] main_addr/size
 * to the already-encoded 1616x1080 Screen JPEG (~450-650 KB), saving 6..10.3 MB of
 * duplicate SD writes per shot with ZERO quality loss on external JPG or RAW, while
 * leaving RAW-only (28MP in-camera 14x zoom), JPG-only, and MPO 100% untouched. */
void _ZN8DscImage13CopyImageDataERSt6vectorIP12sCaptureInfoSaIS2_EEP8sGpsInfo(
    void *self, void *vec_ptr, void *gps_ptr) {
    ensure_libc_syms();
    pthread_once(&g_copy_img_once, resolve_copy_img_once);
    if (!g_real_copy_img_data) return;

    struct sif_img_comp *comp = NULL;
    int swapped = 0;
    uint32_t orig_main_addr = 0;
    uint32_t orig_main_size = 0;

    if (is_active_owner() && !srw_dedup_disabled() && vec_ptr) {
        struct sif_cap_vec *v = (struct sif_cap_vec *)vec_ptr;
        if (v->begin != NULL && v->end == v->begin + 1 && v->begin[0] != NULL) {
            comp = *(struct sif_img_comp **)v->begin[0];
        }
        if (comp != NULL) {
            uint32_t et = comp->enc_type;
            pthread_mutex_lock(&g_cap_mu);
            int on_cap_thread = (g_cap_in_progress && pthread_equal(g_cap_tid, pthread_self()));
            if (on_cap_thread) {
                if (et == 0U) {
                    /* Iteration 1 of RAW+JPG (or JPG-only): record exact buffer signature */
                    g_cap_jpg_valid      = 1;
                    g_cap_jpg_main_addr  = comp->main_addr;
                    g_cap_jpg_main_size  = comp->main_size;
                    g_cap_jpg_scr_addr   = comp->scr_addr;
                    g_cap_jpg_scr_size   = comp->scr_size;
                    g_cap_jpg_thumb_addr = comp->thumb_addr;
                    g_cap_jpg_thumb_size = comp->thumb_size;
                } else if (et == 1U && g_cap_jpg_valid) {
                    /* Iteration 2 of RAW+JPG: consume once and verify exact match */
                    g_cap_jpg_valid = 0;
                    int exact_pair =
                        (comp->main_addr  == g_cap_jpg_main_addr  &&
                         comp->main_size  == g_cap_jpg_main_size  &&
                         comp->scr_addr   == g_cap_jpg_scr_addr   &&
                         comp->scr_size   == g_cap_jpg_scr_size   &&
                         comp->thumb_addr == g_cap_jpg_thumb_addr &&
                         comp->thumb_size == g_cap_jpg_thumb_size);
                    if (exact_pair &&
                        comp->raw_addr != 0U && comp->raw_size >= 65536U &&
                        comp->scr_addr != 0U && (comp->scr_addr & 15U) == 0U &&
                        comp->scr_addr != comp->main_addr &&
                        comp->scr_size >= 4096U && comp->scr_size < comp->main_size) {
                        const uint8_t *sp = (const uint8_t *)(uintptr_t)comp->scr_addr;
                        uint32_t slen = comp->scr_size;
                        if (sp[0] == 0xFFU && sp[1] == 0xD8U &&
                            sp[slen - 2U] == 0xFFU && sp[slen - 1U] == 0xD9U) {
                            orig_main_addr  = comp->main_addr;
                            orig_main_size  = comp->main_size;
                            comp->main_addr = comp->scr_addr;
                            comp->main_size = slen;
                            swapped = 1;
                        }
                    }
                } else {
                    g_cap_jpg_valid = 0;
                }
            }
            pthread_mutex_unlock(&g_cap_mu);
        }
    }

    g_real_copy_img_data(self, vec_ptr, gps_ptr);

    if (swapped && comp != NULL) {
        comp->main_addr = orig_main_addr;
        comp->main_size = orig_main_size;
    }
}

/* Defer only the SIF queue-empty notification. libmm-photo.so has
 * other sync calls, including another branch inside SIFListener.
 * Use the precise ARM return address relative to the relocated symbol.
 * If unavailable, preserve synchronous semantics for every caller. */
static pthread_once_t sync_site_once=PTHREAD_ONCE_INIT;
static uintptr_t sif_sync_return;
static void resolve_sync_site(void) {
    if (g_test_mode) {
        sif_sync_return=(uintptr_t)dlsym(RTLD_NEXT,"mock_sif_sync_return");
        return;
    }
    void *sif=dlsym(RTLD_NEXT,"_ZN14ImageGenerator11SIFListenerEiii");
    Dl_info info;
    if (sif && dladdr(sif,&info) && info.dli_fbase &&
        (uintptr_t)sif-(uintptr_t)info.dli_fbase==0x9b3c8U)
        sif_sync_return=(uintptr_t)sif+0x8d8U;
}

void sync(void) {
    ensure_libc_syms();
    if (!g_real_sync) return;
    if (!is_active_owner() || !burst_epoch()) {
        g_real_sync();
        return;
    }
    pthread_once(&sync_site_once,resolve_sync_site);
    uintptr_t caller=(uintptr_t)__builtin_extract_return_addr(__builtin_return_address(0));
    if (!sif_sync_return || caller!=sif_sync_return) {
        g_real_sync();
        return;
    }

    int defer = 0;
    uint64_t now = mono_ns();
    uint64_t win_ns = sync_active_window_ns();
    pthread_mutex_lock(&g_q_mu);
    if (burst_epoch() && !g_sync_coalesce_disabled && !g_draining_unmap &&
        g_workers_started && !g_workers_stop) {
        int burst_recent = (g_active_writers > 0 || g_next_cb_seq < g_next_file_seq ||
                            g_cb_active > 0 ||
                            (g_last_io_activity_ns != 0 && now >= g_last_io_activity_ns &&
                             (now - g_last_io_activity_ns) < win_ns));
        if (burst_recent) {
            g_sync_deferred = 1;
            g_sync_file_boundary = g_next_file_seq;
            g_sync_defer_since_ns = now;
            defer = 1;
            pthread_cond_broadcast(&g_q_cv);
        }
    }
    pthread_mutex_unlock(&g_q_mu);

    if (!defer) {
        g_real_sync();
    }
}
