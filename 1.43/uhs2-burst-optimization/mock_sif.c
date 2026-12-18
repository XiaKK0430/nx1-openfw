/*
 * mock_sif.c - Shared library mirroring NX1's /usr/lib/libsif.so symbol table
 * & ABI so LD_PRELOAD(libnx1_burst_qd2.so) precedes libmock_sif.so in ELF
 * lookup order (exact match to di-camera-app -> libmm-photo.so -> libsif.so).
 */
#define _GNU_SOURCE
#include <assert.h>
#include <fcntl.h>
#include <semaphore.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

uint32_t chunk_size = 16U * 1024U * 1024U;
sem_t    _ZN7DscJPEG13m_semFileSaveE;

struct sif_chunk {
    void     *ptr;
    uint32_t  len;
    uint8_t   flag0;
    uint8_t   flag1;
    uint8_t   pad[2];
};

typedef void (*fn_done_cb_t)(void *img_buf, int a, int b);
typedef void (*fn_void_t)(void);

struct sif_file_op {
    struct sif_chunk *vec_begin;
    struct sif_chunk *vec_end;
    struct sif_chunk *vec_cap;
    const char       *path_cstr;
    uint32_t          total_chunks;
    uint32_t          chunk_index;
    fn_done_cb_t      done_cb;
    struct sif_chunk  chunk_storage;
    char              path_buf[256];
};

struct mock_img_buf {
    uint8_t             pad[0x2c];
    struct sif_file_op *op;
    int                 file_id;
    uint32_t            expected_seed;
    size_t              expected_len;
};

int g_mock_fallback_operate = 0;
int g_mock_fallback_write   = 0;
int g_mock_dtor_calls       = 0;
int g_mock_delete_calls     = 0;

void _ZN7DscJPEG12fileSaveDoneEv(void) {
    assert(sem_post(&_ZN7DscJPEG13m_semFileSaveE) == 0);
}

void *_ZN7DscJPEG14getWriteBufferEv(void *self) {
    (void)self;
    fprintf(stderr, "FAIL: stock libmock_sif getWriteBuffer called instead of LD_PRELOAD!\n");
    abort();
}

void _ZN13tImage_bufferD1Ev(void *buf) {
    struct mock_img_buf *b = (struct mock_img_buf *)buf;
    free(b->op);
    b->op = NULL;
    __sync_fetch_and_add(&g_mock_dtor_calls, 1);
}

void _ZdlPv(void *p) {
    free(p);
    __sync_fetch_and_add(&g_mock_delete_calls, 1);
}

int _ZN14DscFileHandler11writeChunksEP7sFileOp(void *fh, void *op_ptr) {
    (void)fh;
    struct sif_file_op *op = (struct sif_file_op *)op_ptr;
    __sync_fetch_and_add(&g_mock_fallback_write, 1);
    if (!op || !op->path_cstr || !op->vec_begin || op->vec_end <= op->vec_begin) return 0;
    int flags = O_WRONLY | O_CREAT | ((op->chunk_index == 1U) ? O_TRUNC : O_APPEND);
    int fd = open64(op->path_cstr, flags, 0600);
    if (fd < 0) return 0;
    for (struct sif_chunk *c = op->vec_begin; c < op->vec_end; c++) {
        size_t alen = (size_t)((c->len + 4095U) & ~4095U);
        if (alen > c->len) memset((uint8_t *)c->ptr + c->len, 0, alen - c->len);
        const uint8_t *p = (const uint8_t *)c->ptr;
        size_t rem = alen;
        while (rem > 0) {
            ssize_t n = write(fd, p, rem);
            if (n <= 0) { close(fd); return 0; }
            p += n;
            rem -= (size_t)n;
        }
    }
    return close(fd) == 0 ? 1 : 0;
}

void _ZN14DscFileHandler7operateEP13tImage_buffer(void *fh, void *buf) {
    (void)fh;
    __sync_fetch_and_add(&g_mock_fallback_operate, 1);
    _ZN13tImage_bufferD1Ev(buf);
    _ZdlPv(buf);
}

struct mock_cap_param {
    uint64_t align8; /* forces ARM32 AAPCS r2:r3 + stack passing, matching di-camera-app 0x20ccd0! */
    uint32_t words[14];
};
_Static_assert(sizeof(struct mock_cap_param) == 64U, "64B by-value struct");

int   g_mock_cap_still_calls = 0;
int   g_mock_run_cap_calls   = 0;
void *g_mock_run_cap_last    = NULL;
int   g_mock_sync_calls      = 0;

typedef void (*mock_run_cap_hook_t)(void *self);
mock_run_cap_hook_t g_mock_run_cap_hook = NULL;

int      g_mock_copy_img_calls     = 0;
uint32_t g_mock_copy_enc_type      = 0xffffffffU;
uint32_t g_mock_copy_main_addr     = 0;
uint32_t g_mock_copy_main_size     = 0;
uint32_t g_mock_copy_scr_addr      = 0;
uint32_t g_mock_copy_scr_size      = 0;
uint32_t g_mock_copy_raw_addr      = 0;
uint32_t g_mock_copy_raw_size      = 0;
uint32_t g_mock_copy_main_w        = 0;
uint32_t g_mock_copy_main_h        = 0;
void    *g_mock_copy_last_gps      = NULL;

struct mock_cap_vec {
    void **begin;
    void **end;
    void **cap;
};

/* Overrides libc sync() in the test library chain (LD_PRELOAD libnx1_burst_qd2.so
 * -> libmock_sif.so -> libc.so.6) so dlsym(RTLD_NEXT, "sync") deterministically
 * hits this counter without stalling host WSL storage! */
void sync(void) {
    __sync_fetch_and_add(&g_mock_sync_calls, 1);
}

__attribute__((noinline)) void mock_sif_call_sync(void) {
    sync();
    __asm__ volatile(".global mock_sif_sync_return\nmock_sif_sync_return:" ::: "memory");
}

void _ZN8DscImage13CopyImageDataERSt6vectorIP12sCaptureInfoSaIS2_EEP8sGpsInfo(
    void *self, void *vec_ptr, void *gps_ptr) {
    (void)self;
    __sync_fetch_and_add(&g_mock_copy_img_calls, 1);
    g_mock_copy_last_gps = gps_ptr;
    struct mock_cap_vec *v = (struct mock_cap_vec *)vec_ptr;
    if (v && v->begin && v->end > v->begin && v->begin[0]) {
        uint32_t *comp = *(uint32_t **)v->begin[0];
        if (comp) {
            g_mock_copy_enc_type  = comp[0x00 / 4];
            g_mock_copy_raw_addr  = comp[0x08 / 4];
            g_mock_copy_raw_size  = comp[0x1c / 4];
            g_mock_copy_main_w    = comp[0x2c / 4];
            g_mock_copy_main_h    = comp[0x30 / 4];
            g_mock_copy_main_addr = comp[0x34 / 4];
            g_mock_copy_main_size = comp[0x38 / 4];
            g_mock_copy_scr_addr  = comp[0x48 / 4];
            g_mock_copy_scr_size  = comp[0x4c / 4];
        }
    }
}

void mock_sif_call_copy_img_data(void *self, void *vec_ptr, void *gps_ptr) {
    _ZN8DscImage13CopyImageDataERSt6vectorIP12sCaptureInfoSaIS2_EEP8sGpsInfo(self, vec_ptr, gps_ptr);
}

int mm_camera_capture_still(uint32_t handle, struct mock_cap_param p) {
    assert(handle == 0x55aa1234U);
    assert((uint32_t)(p.align8 >> 32) == 0x11223344U);
    for (uint32_t i = 0; i < 14U; i++) {
        assert(p.words[i] == 0xa0000000U + i * 0x10101U);
    }
    const char *logp = getenv("NX1_BURST_OC_LOG");
    if (logp && logp[0]) {
        int lfd = open64(logp, O_WRONLY | O_CREAT | O_APPEND, 0644);
        if (lfd >= 0) {
            const char *m = "REAL_CAPTURE_START\n";
            ssize_t w = write(lfd, m, strlen(m));
            (void)w;
            close(lfd);
        }
    }
    __sync_fetch_and_add(&g_mock_cap_still_calls, 1);
    return 0x13572468;
}

void _ZN14ImageGenerator14runFromCaptureEv(void *self) {
    g_mock_run_cap_last = self;
    __sync_fetch_and_add(&g_mock_run_cap_calls, 1);
    if (g_mock_run_cap_hook) {
        g_mock_run_cap_hook(self);
    }
}

/* Helper matching exact DscJPEG::DscJPEG calls inside libsif.so */
uint32_t mock_sif_get_chunk_size(void) { return chunk_size; }
int mock_sif_open_burst(const char *p) { return open64(p, O_RDWR); }
void *mock_sif_mmap_burst(int fd) {
    return mmap64(NULL, chunk_size << 1, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
}
int mock_sif_munmap_burst(void *p) { return munmap(p, chunk_size); }
int mock_sif_sem_init(void) { return sem_init(&_ZN7DscJPEG13m_semFileSaveE, 0, 2); }
void *mock_sif_get_wbuf(void) { return _ZN7DscJPEG14getWriteBufferEv(NULL); }
void mock_sif_operate(void *fh, void *buf) { _ZN14DscFileHandler7operateEP13tImage_buffer(fh, buf); }
int mock_sif_call_capture_still_type(uint32_t cap_type) {
    struct mock_cap_param p;
    p.align8 = (0x11223344ULL << 32) | (uint64_t)cap_type;
    for (uint32_t i = 0; i < 14U; i++) p.words[i] = 0xa0000000U + i * 0x10101U;
    return mm_camera_capture_still(0x55aa1234U, p);
}
int mock_sif_call_capture_still(void) {
    return mock_sif_call_capture_still_type(2U); /* CONTINUOUS */
}
void mock_sif_call_run_from_capture(void *self) {
    _ZN14ImageGenerator14runFromCaptureEv(self);
}
