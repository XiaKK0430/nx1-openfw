#define main run_r80_scenarios
#include "qemu_r80_harness.c"
#undef main

extern void bias_rtos_boot_hook(void);

static unsigned int g_boot_init_calls;

void hal_stock_boot_init(void) {
    g_boot_init_calls++;
}

static void check_unacknowledged_epoch(void) {
    g_cap_info_buf[0x48] = 4U;
    g_cap_info_buf[0x49] = 0U;
    *(uint32_t *)(g_cap_info_buf + 0x80) = 176U;

    bias_bg_recv_hook((void *)1);
    CHECK(g_mbox.res_cap_pa == 0U && g_mbox.load_req_seq == 0U && g_cap_alloc_balance == 0,
          "unacknowledged epoch blocks background CAP_MEM preload");

    g_lrc_called_mode = -1;
    bias_normal_recipe_pp_hook((void *)1, 0U);
    CHECK(g_mbox.post_shot_pending == 0U && g_mbox.normal_shot_armed == 0U && g_lrc_called_mode == 4,
          "unacknowledged epoch keeps ISO 6400 RAW on the stock path");
        assert_host_region_untouched("unacknowledged epoch");

        g_mbox.cal_cmd = BIAS_CAL_CMD_START;
        g_mbox.cal_cmd_seq = 7U;
        snapshot_host_region();
        *(uint32_t *)(g_cap_info_buf + 0x194) = 1U;
        CHECK(bias_cal_imgopt_hook(g_cap_info_buf) == 1U, "unacknowledged epoch keeps stock imgOpt");
        CHECK(bias_cal_nonadjust_mode_hook((void *)1, 1U) == 0x00010006U,
            "unacknowledged epoch keeps stock ADJUST_MODE");
        g_last_damp_shift_arg = NULL;
        g_last_damp_ctrl_arg = NULL;
        g_stock_is_bulb_ret = 1U;
        CHECK(bias_cal_damp_shift_hook(g_pp_core_if_buf + 0x18U) == 0 &&
              g_last_damp_shift_arg == (void *)(g_pp_core_if_buf + 0x18U),
            "unacknowledged epoch keeps stock DSH ptr");
        CHECK(bias_cal_damp_ctrl_hook(g_pp_core_if_buf + 0x04U) == 0 &&
              g_last_damp_ctrl_arg == (void *)(g_pp_core_if_buf + 0x04U),
            "unacknowledged epoch keeps stock DAMP ptr");
        CHECK(bias_cal_not_bulb_hook((void *)1) == 1U,
            "unacknowledged epoch keeps stock is_bulb_mode");
        setup_stock_still_regs(0U, 4741U, 0U, 0U);
        bias_post_hook();
        CHECK(g_mbox.cal_state == BIAS_CAL_IDLE && g_mbox.cal_ack_seq == 0U,
            "unacknowledged epoch does not process a stale calibration command");
        assert_host_region_untouched("stale calibration command");
}

    static void check_str_wake_up(void) {
        memset(&g_mbox, 0, sizeof(g_mbox));
        memset((uint8_t *)&g_mbox + 0x80, 0xa5, 0x170);
    g_mbox.magic = BIAS_MAILBOX_MAGIC;
    g_mbox.bias_enabled = 1U;
    g_mbox.bias_ready = 1U;
    g_mbox.bias_buf_mode = BIAS_BUF_CAP_ONDEMAND;
        g_mbox.bias_gen = 1U;
        g_mbox.cal_gain_q12 = 4741U;
        g_mbox.host_ack_epoch = 1U;
        g_mbox.rtos_boot_epoch = 1U;
        g_mbox.res_cap_pa = 0xf6580000U;
        g_mbox.res_cap_gen = 1U;
        g_mbox.load_req_seq = 3U;
        g_mbox.load_done_seq = 3U;
        g_mbox.shots_applied = 5U;
        g_mbox.res_cap_busy = 1U;
        g_mbox.bg_last_ticks = 0x12345678U;
        g_mbox.mailbox_pad[0] = 0xa5a5a5a5U;
        g_overlap_ptr_tag = (void *)(uintptr_t)0xf6580000U;
        g_overlap_freed = 0;
        g_ondemand_src_buf = NULL;
        g_ticks = 1000000ULL;
        snapshot_host_region();

        bias_rtos_boot_hook();
        CHECK(g_boot_init_calls == 1U, "reset hook calls stock boot initialization once");
        CHECK(g_mbox.rtos_boot_epoch == 2U && g_mbox.rtos_boot_tag == 0x52383048U,
            "STR reset increments the epoch and writes the boot tag");
        const uint8_t cleared[0x1f0 - 0x84] = {0};
        CHECK(memcmp((const uint8_t *)&g_mbox + 0x84, cleared, sizeof(cleared)) == 0,
            "STR reset clears all stale Region B state before the epoch");
        CHECK(g_mbox.mailbox_pad[0] == 0xa5a5a5a5U, "STR reset stops at the boot epoch");
        CHECK(g_overlap_freed == 0 && g_cap_alloc_balance == 0, "STR reset never frees the stale CAP_MEM PA");
        assert_host_region_untouched("STR reset");
        if (g_fail != 0) return;

    check_unacknowledged_epoch();
        if (g_fail != 0) return;

        g_mbox.cal_cmd = BIAS_CAL_CMD_IDLE;
        g_mbox.cal_cmd_seq = 0U;
        g_mbox.load_done_seq = 0U;
        g_mbox.host_ack_epoch = 2U;
        snapshot_host_region();
        g_ticks += 26ULL * 20000U;
        bias_bg_recv_hook((void *)1);
        CHECK(g_mbox.res_cap_pa != 0U && g_mbox.res_cap_pa != 0xf6580000U &&
            g_mbox.load_req_pa == g_mbox.res_cap_pa && g_mbox.load_req_seq == 1U &&
            g_cap_alloc_balance == 1, "acknowledgment starts a fresh CAP_MEM load at seq 1");
        assert_host_region_untouched("post-ack preload");
        if (g_fail != 0) return;

        uint8_t *shot_buf = (uint8_t *)calloc(1, BIAS_RAW_BYTES);
        CHECK(shot_buf != NULL, "allocate the post-STR ISO 6400 frame");
        if (shot_buf) {
            setup_stock_still_regs((uint32_t)(uintptr_t)shot_buf, 4741U, 2U, 0U);
            uint32_t load_pa = g_mbox.load_req_pa;
            check_unready_shot("post-STR ISO 6400 RAW while loading");
            g_cap_info_buf[0x48] = 1U;
            check_unready_shot("post-STR ISO 6400 JPG while loading");
            CHECK(g_mbox.load_req_pa == load_pa && g_mbox.load_req_seq == 1U &&
                g_mbox.load_done_seq != g_mbox.load_req_seq && g_mbox.res_cap_gen == 0U &&
                g_cap_alloc_balance == 1, "post-STR shots leave the fresh preload in flight");

            memset((void *)(uintptr_t)load_pa, 0, BIAS_RAW_BYTES);
            g_mbox.load_status = 0U;
            g_mbox.load_done_seq = g_mbox.load_req_seq;
            snapshot_host_region();
            g_cap_info_buf[0x48] = 4U;
            bias_normal_recipe_pp_hook((void *)1, 0U);
            CHECK(g_mbox.res_cap_gen == 1U && g_mbox.load_req_pa == 0U &&
                g_lrc_called_mode == 2 && g_mbox.post_shot_pending == 1U,
                "first ready post-STR shot promotes generation 1 and arms RAW");
            bias_post_hook();
            CHECK(g_mbox.last_shot_iso == 6400U && g_mbox.shots_applied == 1U &&
                g_mbox.res_cap_hits == 1U && g_mbox.shots_skipped_notready == 2U,
                "first ISO 6400 shot after load completion applies bias from the fresh buffer");
            assert_host_region_untouched("post-STR ISO 6400 shot");
            free(shot_buf);
        }

        g_mbox.bias_enabled = 0U;
        snapshot_host_region();
        g_ticks += 26ULL * 20000U;
        bias_bg_recv_hook((void *)1);
          CHECK(g_mbox.res_cap_pa == 0U && g_mbox.load_req_pa == 0U && g_cap_alloc_balance == 0,
              "cleanup frees only the fresh buffer and leaves no load destination");
        CHECK(g_overlap_freed == 0, "no STR path frees the stale CAP_MEM PA");
        g_overlap_ptr_tag = NULL;

        g_mbox.rtos_boot_epoch = UINT32_MAX;
        bias_rtos_boot_hook();
        CHECK(g_mbox.rtos_boot_epoch == 1U && g_boot_init_calls == 2U,
            "boot epoch wraps from UINT32_MAX to 1, never 0");
        assert_host_region_untouched("epoch wraparound");
    }

    int main(void) {
        if (run_r80_scenarios() != 0) return 1;
        check_str_wake_up();
        if (g_fail != 0) return 1;
        puts("PASS: Scenario 7 (STR Wake-Up Epoch Reset & Handshake)");
        return 0;
}