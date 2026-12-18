#define main suite_main
#include "../r117/src/test_burst_qd2.c"
#undef main

static int stalled_writer(struct mock_fh *owner, const char *directory, unsigned chunk, const char *test) {
    int middle = !strcmp(test, "middle");
    int pending = !strcmp(test, "pending");
    char complete[512], slow[512], other[512];
    snprintf(complete, sizeof(complete), "%s/complete.bin", directory);
    snprintf(slow, sizeof(slow), "%s/slow.bin", directory);
    snprintf(other, sizeof(other), "%s/other.bin", directory);
    assert(mock_sif_call_capture_still_type(2U) == 0x13572468);
    submit_file(owner, complete, 8192U, 11, 701, 0);
    wait_cb_count(1);
    wait_sem_8();
    int before = __sync_fetch_and_add(&g_mock_sync_calls, 0);
    mock_sif_call_sync();
    assert(__sync_fetch_and_add(&g_mock_sync_calls, 0) == before);
    submit_one_chunk(owner, slow, 0, chunk, 1, 2, 12, 702, chunk + 4096U);
    wait_sem_8();
    verify_file_exact(slow, chunk, 702);
    if (pending) mock_sif_call_sync();
    int during = __sync_fetch_and_add(&g_mock_sync_calls, 0) - before;
    if (!middle) {
        usleep(100000);
        assert(__sync_fetch_and_add(&g_mock_sync_calls, 0) == before);
        usleep(550000);
        during = __sync_fetch_and_add(&g_mock_sync_calls, 0) - before;
        submit_file(owner, other, 4096U, 13, 703, 0);
        assert(g_cb_count == 2 && g_cb_order[1] == 13);
        verify_file_exact(other, 4096U, 703);
    } else {
        struct mock_fh second = {0};
        second.write_done_cb = _ZN7DscJPEG12fileSaveDoneEv;
        submit_one_chunk(&second, other, 0, chunk, 1, 3, 13, 703, 2*chunk + 4096U);
        assert(g_mock_fallback_write == 1);
        second.storage_exception = 1;
        submit_one_chunk(&second, other, chunk, chunk, 2, 3, 13, 703, 2*chunk + 4096U);
        second.storage_exception = 0;
        submit_one_chunk(&second, other, 2*chunk, 4096U, 3, 3, 13, 703, 2*chunk + 4096U);
        assert(g_cb_count == 1 && g_mock_fallback_write == 1);
        verify_file_exact(other, chunk, 703);
        submit_file(&second, other, 4096U, 14, 704, 0);
        verify_file_exact(other, 4096U, 704);
        assert(g_cb_count == 2 && g_cb_order[1] == 14);
    }
    submit_one_chunk(owner, slow, chunk, 4096U, 2, 2, 12, 702, chunk + 4096U);
    wait_cb_count(3);
    wait_sem_8();
    assert(g_cb_count == 3 && g_cb_order[0] == 11 && g_cb_order[2] == 12);
    verify_file_exact(complete, 8192U, 701);
    verify_file_exact(slow, chunk + 4096U, 702);
    fprintf(stderr, "during_pause=%d fallback_writes=%d callbacks=%d\n", during,
            g_mock_fallback_write, g_cb_count);
    return middle || during == !pending ? 0 : 22;
}

int main(int argc, char **argv) {
    assert(argc == 4);
    int fd = mock_sif_open_burst(argv[2]);
    assert(fd >= 0);
    void *base = mock_sif_mmap_burst(fd);
    assert(base != MAP_FAILED && mock_sif_sem_init() == 0);
    wait_sem_8();
    struct mock_fh owner = {0};
    owner.write_done_cb = _ZN7DscJPEG12fileSaveDoneEv;
    unsigned chunk = mock_sif_get_chunk_size();
    assert(chunk == 4194304U);
    int storage = strcmp(argv[3], "storage") == 0;
    char directory[256], path[512];
    snprintf(directory, sizeof(directory), "%s/%s", argv[1], argv[3]);
    if (!strcmp(argv[3], "pause") || !strcmp(argv[3], "middle") || !strcmp(argv[3], "pending")) {
        assert(mkdir(directory, 0700) == 0);
        int status = stalled_writer(&owner, directory, chunk, argv[3]);
        assert(mock_sif_munmap_burst(base) == 0);
        assert(__sync_fetch_and_add(&g_mock_sync_calls, 0) == 1);
        close(fd);
        if (!status) puts("PASS interleaved slow file and sync");
        return status;
    }
    snprintf(path, sizeof(path), "%s/photo.bin", directory);
    if (storage) assert(mkdir(directory, 0700) == 0);
    owner.storage_exception = storage;
    size_t first = storage ? chunk : chunk - 1U;
    submit_one_chunk(&owner, path, 0, first, 1, 2, 1, 100, first + 8192U);
    owner.storage_exception = 0;
    if (!storage) assert(mkdir(directory, 0700) == 0);
    assert(access(path, F_OK) != 0 && errno == ENOENT);
    submit_one_chunk(&owner, path, first, 8192U, 2, 2, 1, 100, first + 8192U);
    wait_sem_8();
    int photo = open(path, O_RDONLY);
    assert(photo >= 0 || errno == ENOENT);
    if (g_cb_count || photo >= 0) {
        fprintf(stderr, "FAILED %s callbacks=%d exists=%d bytes=%u\n", argv[3], g_cb_count,
                photo >= 0, photo >= 0 ? (unsigned)lseek(photo, 0, SEEK_END) : 0U);
        return 21;
    }
    submit_file(&owner, path, chunk + 4096U, 2, 123, 0);
    wait_cb_count(1);
    wait_sem_8();
    assert(g_cb_count == 1 && g_cb_order[0] == 2);
    verify_file_exact(path, chunk + 4096U, 123);
    assert(mock_sif_munmap_burst(base) == 0);
    close(fd);
    puts("PASS failure isolated, 8 slots, new file verified");
    return 0;
}