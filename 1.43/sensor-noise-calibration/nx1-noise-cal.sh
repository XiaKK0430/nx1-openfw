#!/bin/sh
# NX1 v1.43 Sensor Noise Calibration
# Installed in RootFS at /usr/bin/nx1-pixel-map.sh (mode 0755, SMACK64 _).
#
# Capture runs VFPN/DPC mapping from the factory baseline, then captures 32
# ISO 1600 dark frames against the resulting tables. Applying calibration
# switches the pixel tables and 2D bias together; turning it off keeps both
# calibrated artifacts available for the next application.

PATH=/usr/bin:/bin:/usr/sbin:/sbin
export PATH

LOCK_DIR="${NX1_PM_LOCK_DIR:-/tmp/nx1_pixel_map.lock}"
ADJ_FILE="${NX1_PM_ADJ_FILE:-/tmp/nx1_pixel_map.adj}"
STDOUT_FILE="${NX1_PM_STDOUT_FILE:-/tmp/nx1_pixel_map.stdout}"
BAK_ROOT="${NX1_PM_BAK_ROOT:-/opt/share/dfms/nx1_pm_backup}"
FACTORY_DIR="$BAK_ROOT/factory"
FACTORY_NEW="$BAK_ROOT/factory.new"
MAPPED_DIR="$BAK_ROOT/mapped"
MAPPED_NEW="$BAK_ROOT/mapped.new"
MAPPED_OLD="$BAK_ROOT/mapped.old"
MAPPED_PARTIAL="$BAK_ROOT/mapped.partial"
LEGACY_MAPPED_FLAG="$BAK_ROOT/mapped.flag"
TXN_STATE="$BAK_ROOT/txn.state"
WORK_DIR="${NX1_PM_WORK_DIR:-/tmp/nx1_pm_work}"
LEGACY_BAK_ROOT="${NX1_PM_LEGACY_BAK_ROOT:-/opt/usr/nx1_pm_backup}"
DFMS_LOG="${NX1_PM_DFMS_LOG:-/opt/share/dfms/dfms.log}"
PREFMAN="${NX1_PM_PREFMAN:-/usr/bin/prefman}"
MD5SUM="${NX1_PM_MD5SUM:-md5sum}"
DFMSD="${NX1_PM_DFMSD:-/usr/bin/dfmsd}"
VCONFTOOL="${NX1_PM_VCONFTOOL:-/usr/bin/vconftool}"
BIAS_DAEMON="${NX1_BIAS_DAEMON_BIN:-/usr/bin/nx1-bias-daemon}"
BIAS_FILE="${NX1_BIAS_FILE_PATH:-/opt/usr/nx1_bias_cal/master_bias_14b.bin}"
BIAS_EN_FLAG="${NX1_BIAS_ENABLE_FLAG:-/opt/share/dfms/nx1_bias_enabled}"
BIAS_PREV="$BIAS_FILE.nx1-prev"
BIAS_ABSENT="$BAK_ROOT/.bias_absent"
MAX_WAIT_SEC="${NX1_PM_TIMEOUT:-600}"
POLL_SEC="${NX1_PM_POLL_SEC:-1}"
PHASE_GAP_SEC="${NX1_PM_PHASE_GAP_SEC:-2}"

# Exact byte sizes of adj_vfpn (8), adj_dpc (10), adj_dpc2 (11) verified from libprefman.so
SZ_VFPN=24064
SZ_DPC=5246976
SZ_DPC2=1049600
PREF_MAGIC="33003300"

DFMSD_PID=""
ORIG_NOLENS=""
RUN_OK=0
CAL_STARTED=0
LOCK_HELD=0
CAL_COMMITTED=0
WAS_APPLIED=0

# Production v1.43: debug logging disabled (zero log writes to SD card or internal eMMC).
log_msg() {
    :
}

acquire_lock() {
    if ! mkdir "$LOCK_DIR" 2>/dev/null; then
        [ -r "$LOCK_DIR/pid" ] || return 1
        old_pid=$(cat "$LOCK_DIR/pid" 2>/dev/null) || return 1
        case "$old_pid" in
            ''|*[!0-9]*) return 1 ;;
        esac
        kill -0 "$old_pid" 2>/dev/null && return 1
        (
            reclaim_dir="${LOCK_DIR}.reclaim.$old_pid"
            mkdir "$reclaim_dir" 2>/dev/null || exit 1
            trap 'rmdir "$reclaim_dir" 2>/dev/null' 0
            trap 'exit 1' HUP INT TERM
            [ "$(cat "$LOCK_DIR/pid" 2>/dev/null)" = "$old_pid" ] || exit 1
            kill -0 "$old_pid" 2>/dev/null && exit 1
            mv "$LOCK_DIR" "${LOCK_DIR}.stale.$$" 2>/dev/null || exit 1
            log_msg "Reclaiming stale lock from dead pid=$old_pid"
            rm -rf "${LOCK_DIR}.stale.$$" 2>/dev/null
        ) || return 1
        mkdir "$LOCK_DIR" 2>/dev/null || return 1
    fi
    if ! {
        printf '%s\n' "$$" > "$LOCK_DIR/.pid.$$" 2>/dev/null &&
            mv "$LOCK_DIR/.pid.$$" "$LOCK_DIR/pid" 2>/dev/null
    }; then
        rm -f "$LOCK_DIR/.pid.$$" 2>/dev/null
        rmdir "$LOCK_DIR" 2>/dev/null
        return 1
    fi
    LOCK_HELD=1
    return 0
}

release_lock() {
    if [ "$LOCK_HELD" -eq 1 ]; then
        rm -f "$LOCK_DIR/pid" 2>/dev/null
        rmdir "$LOCK_DIR" 2>/dev/null
        LOCK_HELD=0
    fi
}

file_size() {
    if [ ! -f "$1" ]; then
        printf '0\n'
        return
    fi
    LC_ALL=C ls -Lldn -- "$1" 2>/dev/null | awk '{print $5}'
}

file_magic4() {
    if [ ! -r "$1" ]; then
        printf '\n'
        return
    fi
    od -An -tx1 -N4 "$1" 2>/dev/null | awk '{printf "%s%s%s%s", $1, $2, $3, $4}'
}

file_md5() {
    checksum_line=$("$MD5SUM" "$1" 2>/dev/null) || return 1
    digest=$(printf '%s\n' "$checksum_line" | awk '{print $1}') || return 1
    [ "${#digest}" -eq 32 ] || return 1
    case "$digest" in
        *[!0123456789abcdefABCDEF]*) return 1 ;;
    esac
    printf '%s\n' "$digest"
}

backup_checksums() {
    for checksum_table in adj_vfpn.bin adj_dpc.bin adj_dpc2.bin; do
        table_md5=$(file_md5 "$1/$checksum_table") || return 1
        printf '%s %s\n' "$table_md5" "$checksum_table" || return 1
    done
}

write_checksums_manifest() {
    checksums=$(backup_checksums "$1") || return 1
    printf '%s\n' "$checksums" > "$1/checksums.md5"
}

verify_domain_file() {
    case "$1" in
        8) expected_size=$SZ_VFPN ;;
        10) expected_size=$SZ_DPC ;;
        11) expected_size=$SZ_DPC2 ;;
        *) return 1 ;;
    esac
    actual_size=$(file_size "$2")
    if [ "$actual_size" != "$expected_size" ]; then
        log_msg "Verify $2 failed size: $actual_size/$expected_size"
        return 1
    fi
    if [ "$(file_magic4 "$2")" != "$PREF_MAGIC" ]; then
        log_msg "Verify $2 failed magic (want $PREF_MAGIC)"
        return 1
    fi
    return 0
}

verify_backup_dir_fast() {
    if [ -x "$BIAS_DAEMON" ] && [ "${NX1_PM_FORCE_SLOW_PREFMAN:-0}" != "1" ]; then
        "$BIAS_DAEMON" --verify-prefman "$1" >/dev/null 2>&1
    else
        verify_backup_dir "$1"
    fi
}

verify_backup_dir() {
    verify_domain_file 8 "$1/adj_vfpn.bin" &&
        verify_domain_file 10 "$1/adj_dpc.bin" &&
        verify_domain_file 11 "$1/adj_dpc2.bin" || return 1
    if [ -e "$1/checksums.md5" ]; then
        if ! checksums=$(backup_checksums "$1") ||
            ! awk -v checksums="$checksums" '
                BEGIN {
                    split(checksums, entries, "\n")
                    for (entry in entries) pending[tolower(entries[entry])] = 1
                }
                {
                    key = tolower(substr($0, 1, 32)) substr($0, 33)
                    if (!(key in pending)) exit 1
                    delete pending[key]
                }
                END { if (NR != 3) exit 1 }
            ' "$1/checksums.md5"; then
            log_msg "Verify $1/checksums.md5 failed (malformed manifest or payload hash mismatch)"
            return 1
        fi
    fi
    return 0
}

prefman_reported_error() {
    printf '%s\n' "$1" | awk 'tolower($0) ~ /fail|error|invalid/ { found=1; exit } END { exit !found }'
}

load_and_save_domain() {
    dom="$1"
    src_file="$2"
    verify_domain_file "$dom" "$src_file" || return 1
    if ! src_md5=$(file_md5 "$src_file") || [ -z "$src_md5" ]; then
        log_msg "RESTORE: could not hash $src_file"
        return 1
    fi
    rb_file="$WORK_DIR/rb_dom${dom}.bin"
    rm -f "$rb_file" || return 1
    out=$("$PREFMAN" load_file "$dom" "$src_file" 2>&1)
    rc=$?
    if [ "$rc" -ne 0 ] || prefman_reported_error "$out"; then
        log_msg "RESTORE: load_file $dom failed (rc=$rc): $out"
        return 1
    fi
    out=$("$PREFMAN" save "$dom" 2>&1)
    rc=$?
    if [ "$rc" -ne 0 ] || prefman_reported_error "$out"; then
        log_msg "RESTORE: save $dom failed (rc=$rc): $out"
        return 1
    fi
    sync || return 1
    out=$("$PREFMAN" load -a "$dom" 2>&1)
    rc=$?
    if [ "$rc" -ne 0 ] || prefman_reported_error "$out"; then
        log_msg "RESTORE: active-slot load $dom failed (rc=$rc): $out"
        return 1
    fi
    out=$("$PREFMAN" save_file "$dom" "$rb_file" 2>&1)
    rb_rc=$?
    rb_md5=$(file_md5 "$rb_file")
    rm -f "$rb_file" || return 1
    if [ "$rb_rc" -ne 0 ] || prefman_reported_error "$out" ||
        [ -z "$rb_md5" ] || [ "$rb_md5" != "$src_md5" ]; then
        log_msg "RESTORE: eMMC/RAM readback failed for domain $dom (rc=$rb_rc): $out"
        return 1
    fi
    return 0
}

load_and_save_dir() {
    if [ -x "$BIAS_DAEMON" ] && [ "${NX1_PM_FORCE_SLOW_PREFMAN:-0}" != "1" ]; then
        "$BIAS_DAEMON" --switch-prefman "$1" >/dev/null 2>&1
        return $?
    fi
    verify_backup_dir "$1" || return 1
    load_and_save_domain 8 "$1/adj_vfpn.bin" &&
        load_and_save_domain 10 "$1/adj_dpc.bin" &&
        load_and_save_domain 11 "$1/adj_dpc2.bin" && sync
}

export_live_to_dir() {
    mkdir -p "$1" && rm -f "$1"/adj_*.bin &&
        "$PREFMAN" save_file 8 "$1/adj_vfpn.bin" >/dev/null 2>&1 &&
        "$PREFMAN" save_file 10 "$1/adj_dpc.bin" >/dev/null 2>&1 &&
        "$PREFMAN" save_file 11 "$1/adj_dpc2.bin" >/dev/null 2>&1 &&
        sync && verify_backup_dir "$1"
}

stop_dfmsd() {
    if [ -x "$VCONFTOOL" ]; then
        "$VCONFTOOL" set -t int memory/dfms/stop_cmd 1 -f >/dev/null 2>&1
    fi
    if [ -n "$DFMSD_PID" ]; then
        i=0
        while [ "$i" -lt 10 ]; do
            kill -0 "$DFMSD_PID" 2>/dev/null || break
            sleep 1
            i=$((i + 1))
        done
        if kill -0 "$DFMSD_PID" 2>/dev/null; then
            kill -TERM "$DFMSD_PID" 2>/dev/null
            sleep 1
            kill -KILL "$DFMSD_PID" 2>/dev/null
        fi
        wait "$DFMSD_PID" 2>/dev/null
        DFMSD_PID=""
    fi
}

restore_nolens() {
    if [ -n "$ORIG_NOLENS" ]; then
        "$PREFMAN" set 0 0x3071 l "$ORIG_NOLENS" >/dev/null 2>&1
        "$PREFMAN" save 0 >/dev/null 2>&1
    fi
}

rollback_calibration() {
    if ! disable_bias force; then
        log_msg "ROLLBACK: bias disable could not be confirmed"
        return 1
    fi
    if ! restore_previous_pair; then
        log_msg "ROLLBACK: could not recover previous mapped tables and bias file"
        return 1
    fi
    if [ "$WAS_APPLIED" -eq 1 ]; then
        mapped_is_ready && load_and_save_dir "$MAPPED_DIR" && enable_bias
    else
        load_and_save_dir "$FACTORY_DIR"
    fi
}

cleanup() {
    if [ "$MODE" = calibrate ]; then
        if [ -n "$DFMSD_PID" ]; then
            stop_dfmsd
        fi
        rm -f "$ADJ_FILE" "$STDOUT_FILE" 2>/dev/null
        if [ "$CAL_STARTED" -eq 1 ]; then
            if [ "$RUN_OK" -ne 1 ] && [ "$CAL_COMMITTED" -eq 0 ]; then
                if rollback_calibration; then
                    finish_transaction || log_msg "ROLLBACK: could not finish verified rollback"
                else
                    disable_bias force || log_msg "ROLLBACK: bias disable could not be confirmed"
                    log_msg "ROLLBACK: calibration restore failed; retaining txn.state"
                fi
            fi
            restore_nolens
        fi
    fi
    rm -rf "$WORK_DIR" 2>/dev/null
    if [ "${MODE:-}" = calibrate ] && { [ "$CAL_STARTED" -eq 1 ] || [ "$RUN_OK" -ne 1 ]; }; then
        sync
    fi
    release_lock
}

copy_backup_dir() {
    mkdir -p "$2" &&
        cp "$1/adj_vfpn.bin" "$1/adj_dpc.bin" "$1/adj_dpc2.bin" "$2/" &&
        verify_backup_dir "$2" || return 1
    for table in adj_vfpn.bin adj_dpc.bin adj_dpc2.bin; do
        source_md5=$(file_md5 "$1/$table") || return 1
        staged_md5=$(file_md5 "$2/$table") || return 1
        [ "$source_md5" = "$staged_md5" ] || return 1
    done
    sync
}

seal_factory_dir() {
    rm -rf "$FACTORY_NEW" && copy_backup_dir "$1" "$FACTORY_NEW" &&
        write_checksums_manifest "$FACTORY_NEW" && sync &&
        rm -rf "$FACTORY_DIR" && mv "$FACTORY_NEW" "$FACTORY_DIR" && sync
}

maybe_migrate_legacy_factory() {
    if [ "${1:-}" = boot ]; then
        verify_backup_dir_fast "$FACTORY_DIR" && return 0
    else
        verify_backup_dir "$FACTORY_DIR" && return 0
    fi
    if [ -d "$LEGACY_BAK_ROOT/factory" ] && verify_backup_dir "$LEGACY_BAK_ROOT/factory"; then
        seal_factory_dir "$LEGACY_BAK_ROOT/factory" || return 1
        log_msg "Migrated legacy factory backup from $LEGACY_BAK_ROOT/factory to $FACTORY_DIR"
    fi
    return 0
}

start_transaction() {
    if [ -x "$BIAS_DAEMON" ]; then
        "$BIAS_DAEMON" --write-file-sync "$TXN_STATE" "$1" >/dev/null 2>&1
        return $?
    fi
    printf '%s\n' "$1" > "$TXN_STATE" && sync
}

finish_transaction() {
    if [ -x "$BIAS_DAEMON" ]; then
        "$BIAS_DAEMON" --unlink-sync "$TXN_STATE" >/dev/null 2>&1
        return $?
    fi
    rm -f "$TXN_STATE" && sync
}

bias_pair_pending() {
    [ -e "$BIAS_PREV" ] || [ -e "$BIAS_ABSENT" ]
}

preserve_previous_bias() {
    if bias_pair_pending; then
        return 1
    fi
    if [ -e "$BIAS_FILE" ]; then
        mv "$BIAS_FILE" "$BIAS_PREV" || return 1
    else
        : > "$BIAS_ABSENT" || return 1
    fi
    sync
}

mapped_is_ready() {
    [ -r "$MAPPED_DIR/ready.flag" ] && [ -r "$BIAS_FILE" ] &&
        ! bias_pair_pending && verify_backup_dir "$MAPPED_DIR"
}

enable_bias() {
    [ -x "$BIAS_DAEMON" ] &&
        "$BIAS_DAEMON" --set-enable 1 >/dev/null 2>&1 &&
        [ -r "$BIAS_EN_FLAG" ]
}

clear_bias_enable_flag() {
    if [ -x "$BIAS_DAEMON" ]; then
        "$BIAS_DAEMON" --unlink-sync "$BIAS_EN_FLAG" >/dev/null 2>&1 && ! [ -e "$BIAS_EN_FLAG" ]
        return $?
    fi
    rm -f "$BIAS_EN_FLAG" 2>/dev/null && ! [ -e "$BIAS_EN_FLAG" ] && sync
}

disable_bias() {
    if [ -x "$BIAS_DAEMON" ] &&
        "$BIAS_DAEMON" --set-enable 0 >/dev/null 2>&1 &&
        ! [ -e "$BIAS_EN_FLAG" ]; then
        return 0
    fi
    if [ "${1:-}" = force ]; then
        clear_bias_enable_flag || log_msg "ERROR: could not clear bias enable flag"
    fi
    return 1
}

disable_bias_checked() {
    if [ -x "$BIAS_DAEMON" ]; then
        disable_bias
    else
        clear_bias_enable_flag || log_msg "ERROR: could not clear bias enable flag"
        log_msg "ERROR: bias daemon unavailable; cannot confirm RTOS bias disabled"
        return 1
    fi
}

promote_mapped() {
    ! [ -e "$MAPPED_OLD" ] || return 1
    if [ -e "$MAPPED_DIR" ]; then
        mv "$MAPPED_DIR" "$MAPPED_OLD" || return 1
    fi
    mv "$MAPPED_NEW" "$MAPPED_DIR" && sync && [ -r "$MAPPED_DIR/ready.flag" ]
}

stage_mapped() {
    copy_backup_dir "$WORK_DIR/new_mapped" "$MAPPED_NEW" &&
        write_checksums_manifest "$MAPPED_NEW" &&
        : > "$MAPPED_NEW/.bias_committed" &&
        printf 'ready\n' > "$MAPPED_NEW/ready.flag" && sync
}

replace_mapped_dir() {
    if [ -e "$MAPPED_DIR" ]; then
        ! [ -e "$MAPPED_PARTIAL" ] && mv "$MAPPED_DIR" "$MAPPED_PARTIAL" || return 1
    fi
    mv "$1" "$MAPPED_DIR" && sync
}

restore_previous_pair() {
    bias_pair_pending || return 0
    if [ -e "$MAPPED_DIR/.bias_committed" ]; then
        ! [ -e "$MAPPED_NEW" ] && mv "$MAPPED_DIR" "$MAPPED_NEW" && sync || return 1
    fi
    if ! [ -e "$MAPPED_DIR" ]; then
        if [ -e "$MAPPED_OLD" ]; then
            if [ -e "$MAPPED_OLD/ready.flag" ]; then
                [ -r "$MAPPED_OLD/ready.flag" ] && verify_backup_dir "$MAPPED_OLD" || return 1
            fi
            mv "$MAPPED_OLD" "$MAPPED_DIR" && sync || return 1
        elif [ -e "$MAPPED_PARTIAL" ]; then
            mv "$MAPPED_PARTIAL" "$MAPPED_DIR" && sync || return 1
        fi
    fi
    rm -rf "$MAPPED_NEW" && sync || return 1
    if [ -e "$BIAS_PREV" ]; then
        [ -r "$BIAS_PREV" ] && mv -f "$BIAS_PREV" "$BIAS_FILE" && sync
    else
        rm -f "$BIAS_FILE" && sync && rm -f "$BIAS_ABSENT" && sync
    fi
}

recover_mapped_swap() {
    if [ -r "$MAPPED_DIR/ready.flag" ]; then
        return 0
    fi
    if [ -r "$MAPPED_NEW/ready.flag" ] && verify_backup_dir "$MAPPED_NEW"; then
        if [ -e "$TXN_STATE" ] && bias_pair_pending && ! [ -e "$MAPPED_NEW/.bias_committed" ]; then
            : > "$MAPPED_NEW/.bias_committed" && sync || return 1
        fi
        replace_mapped_dir "$MAPPED_NEW" && [ -r "$MAPPED_DIR/ready.flag" ]
    elif [ -r "$MAPPED_OLD/ready.flag" ] && verify_backup_dir "$MAPPED_OLD"; then
        replace_mapped_dir "$MAPPED_OLD" && [ -r "$MAPPED_DIR/ready.flag" ]
    elif [ -e "$TXN_STATE" ] && bias_pair_pending; then
        return 0
    elif [ -e "$MAPPED_OLD" ] || [ -e "$MAPPED_NEW/ready.flag" ]; then
        return 1
    elif ! [ -e "$MAPPED_DIR" ] && [ -e "$MAPPED_PARTIAL" ]; then
        mv "$MAPPED_PARTIAL" "$MAPPED_DIR" && sync
    fi
}

boot_reconcile() {
    maybe_migrate_legacy_factory boot || log_msg "BOOT: legacy factory backup migration failed"
    restore_factory=0
    if [ -e "$TXN_STATE" ]; then
        log_msg "BOOT: recovering interrupted sensor noise calibration transaction"
        restore_factory=1
    elif [ -e "$LEGACY_MAPPED_FLAG" ] && ! [ -r "$MAPPED_DIR/ready.flag" ]; then
        log_msg "BOOT: restoring factory mapping from legacy mapped.flag state"
        restore_factory=1
    fi
    if [ "$restore_factory" -eq 1 ] && ! disable_bias_checked; then
        log_msg "BOOT: bias disable could not be confirmed; retaining recovery markers"
        clear_bias_enable_flag || log_msg "BOOT: could not clear bias enable flag for idle startup"
        return 1
    fi
    if [ -e "$FACTORY_NEW" ] && ! rm -rf "$FACTORY_NEW"; then
        log_msg "BOOT: could not clean staged factory backup"
        return 1
    fi
    swap_ok=1
    if ! recover_mapped_swap || { [ -e "$TXN_STATE" ] && ! restore_previous_pair; }; then
        log_msg "BOOT: paired calibration recovery incomplete; retaining txn.state if present"
        swap_ok=0
    fi
    if [ "$restore_factory" -eq 1 ]; then
        if ! mkdir -p "$WORK_DIR" || ! load_and_save_dir "$FACTORY_DIR"; then
            log_msg "BOOT: factory restore failed; retaining recovery markers"
            clear_bias_enable_flag || log_msg "BOOT: could not clear bias enable flag for idle startup"
            rm -rf "$WORK_DIR"
            return 1
        fi
        if ! rm -rf "$WORK_DIR" || ! rm -f "$LEGACY_MAPPED_FLAG" || ! sync; then
            log_msg "BOOT: could not finish verified factory restore"
            return 1
        fi
    elif [ -r "$BIAS_EN_FLAG" ] && ! {
        [ -r "$BIAS_FILE" ] && [ -r "$MAPPED_DIR/ready.flag" ] &&
            [ -r "$FACTORY_DIR/adj_vfpn.bin" ] && [ -r "$FACTORY_DIR/adj_dpc.bin" ] &&
            [ -r "$FACTORY_DIR/adj_dpc2.bin" ]
    }; then
        if ! clear_bias_enable_flag; then
            log_msg "BOOT: could not remove stale bias enable flag"
            return 1
        fi
        log_msg "Removed stale nx1_bias_enabled (missing paired 1.43 calibration)"
    fi
    [ "$swap_ok" -eq 1 ] || return 1
    if [ -e "$MAPPED_NEW" ] || [ -e "$MAPPED_OLD" ] || [ -e "$MAPPED_PARTIAL" ] ||
        [ -e "$MAPPED_DIR/.bias_committed" ]; then
        if [ -r "$MAPPED_DIR/ready.flag" ] && ! verify_backup_dir "$MAPPED_DIR"; then
            log_msg "BOOT: active mapped backup invalid; retaining staged backups"
            return 1
        fi
        if ! rm -rf "$MAPPED_NEW" "$MAPPED_OLD" "$MAPPED_PARTIAL" ||
            ! rm -f "$MAPPED_DIR/.bias_committed" || ! sync; then
            log_msg "BOOT: could not clean mapped staging; retaining txn.state if present"
            return 1
        fi
    fi
    if [ -e "$TXN_STATE" ]; then
        finish_transaction || { log_msg "BOOT: could not finish verified recovery"; return 1; }
    fi
    return 0
}

apply_calibration() {
    log_msg "APPLY $1 START"
    mkdir -p "$BAK_ROOT" "$WORK_DIR" || return 1
    if [ "$1" = 1 ]; then
        verify_backup_dir_fast "$FACTORY_DIR" &&
            [ -r "$MAPPED_DIR/ready.flag" ] && [ -r "$BIAS_FILE" ] &&
            ! bias_pair_pending && [ -x "$BIAS_DAEMON" ] || return 1
        start_transaction applying_on || return 1
        if ! load_and_save_dir "$MAPPED_DIR" || ! enable_bias; then
            log_msg "APPLY ON: failed; restoring factory mapping with bias off"
            if disable_bias force && load_and_save_dir "$FACTORY_DIR"; then
                finish_transaction || log_msg "APPLY ON: could not finish verified rollback"
            else
                log_msg "APPLY ON: factory rollback failed; retaining txn.state"
            fi
            return 1
        fi
    else
        [ -r "$FACTORY_DIR/adj_vfpn.bin" ] && [ -r "$FACTORY_DIR/adj_dpc.bin" ] &&
            [ -r "$FACTORY_DIR/adj_dpc2.bin" ] || return 1
        WAS_ENABLED=0
        if [ -r "$BIAS_EN_FLAG" ]; then
            WAS_ENABLED=1
        fi
        start_transaction applying_off || return 1
        if ! disable_bias force; then
            log_msg "APPLY OFF: bias disable failed; retaining txn.state"
            return 1
        fi
        if ! load_and_save_dir "$FACTORY_DIR"; then
            log_msg "APPLY OFF: factory restore failed"
            if [ "$WAS_ENABLED" -eq 1 ] && mapped_is_ready &&
                load_and_save_dir "$MAPPED_DIR" && enable_bias; then
                finish_transaction || log_msg "APPLY OFF: could not finish verified rollback"
            else
                disable_bias force || log_msg "APPLY OFF: bias disable could not be confirmed"
                log_msg "APPLY OFF: rollback incomplete; retaining txn.state"
            fi
            return 1
        fi
    fi
    finish_transaction || return 1
    RUN_OK=1
    log_msg "APPLY $1 DONE"
    return 0
}

if [ "${1:-}" = --boot-reconcile ]; then
    trap release_lock 0
    trap 'exit 1' HUP INT TERM
    if ! acquire_lock; then
        log_msg "WARNING: BOOT: sensor noise calibration lock busy; skipping reconciliation"
        exit 0
    fi
    boot_reconcile
    exit "$?"
fi

case "$#:${1:-}:${2:-}" in
    0::|1:--calibrate:) MODE=calibrate ;;
    2:--apply:[01]) MODE=apply ;;
    *)
        printf 'Usage: %s [--boot-reconcile|--apply 0|--apply 1|--calibrate]\n' "$0" >&2
        exit 1
        ;;
esac

trap release_lock 0
trap 'exit 1' HUP INT TERM
acquire_lock || exit 2
if [ -e "$TXN_STATE" ]; then
    log_msg "ERROR: interrupted calibration requires --boot-reconcile"
    exit 1
fi
trap cleanup 0

if [ "$MODE" = apply ]; then
    apply_calibration "$2"
    exit "$?"
fi

# Combined calibration (Phase 1 VFPN+DPC -> Phase 2 32-frame 2D bias).
if [ -e "$MAPPED_NEW" ] || [ -e "$MAPPED_OLD" ] || [ -e "$MAPPED_PARTIAL" ] ||
    [ -e "$MAPPED_DIR/.bias_committed" ] || bias_pair_pending; then
    log_msg "ERROR: leftover mapped or bias staging requires --boot-reconcile"
    exit 1
fi
mkdir -p "$BAK_ROOT" "$WORK_DIR/new_mapped" || exit 1
log_msg "COMBINED CAL START: Phase 1 (VFPN & DEFECT) + Phase 2 (32-frame 2D Bias)"
maybe_migrate_legacy_factory || exit 1

# Record the applied state only for a complete paired calibration.
if [ -r "$BIAS_EN_FLAG" ] && mapped_is_ready; then
    WAS_APPLIED=1
fi

# Record original Release w/o Lens preference (domain 0, offset 0x3071).
ORIG_NOLENS=$("$PREFMAN" get 0 0x3071 l 2>/dev/null | awk '/value =/{print $3; exit}')
case "$ORIG_NOLENS" in
    0|1) ;;
    *) ORIG_NOLENS="" ;;
esac
log_msg "Saved original nolens=$ORIG_NOLENS was_applied=$WAS_APPLIED"

if ! verify_backup_dir "$FACTORY_DIR"; then
    if [ -e "$LEGACY_MAPPED_FLAG" ] || [ -e "$MAPPED_DIR/ready.flag" ] ||
        [ -e "$BIAS_EN_FLAG" ] || [ -d "$MAPPED_DIR" ]; then
        log_msg "ERROR: factory backup missing/corrupt while prior calibration exists; aborting to protect baseline"
        exit 1
    fi
    if ! export_live_to_dir "$WORK_DIR/pre_run"; then
        log_msg "ERROR: Pre-run calibration backup incomplete or invalid magic; aborting"
        exit 1
    fi
    if ! seal_factory_dir "$WORK_DIR/pre_run"; then
        log_msg "ERROR: Failed to persist verified immutable factory backup in $FACTORY_DIR; aborting"
        exit 1
    fi
    log_msg "Saved one-time immutable factory backup in $FACTORY_DIR"
fi

start_transaction calibrating || exit 1
CAL_STARTED=1
if ! disable_bias force || ! load_and_save_dir "$FACTORY_DIR"; then
    log_msg "ERROR: Could not establish factory baseline with bias off"
    exit 1
fi

# Phase 1: Factory VFPN & defect pixel mapping via dfmsd.
printf '%s\n' \
    'control osd off' \
    'sys_param nolens on' \
    'sys_param display_save off' \
    'sys_param power_save off' \
    'vfpn adjust' \
    'defect_pixel adjust 30000 150000 1000000' \
    'osd clear all' > "$ADJ_FILE" || exit 1

LOG_START=$(file_size "$DFMS_LOG")
if [ -x "$VCONFTOOL" ]; then
    "$VCONFTOOL" set -t int memory/dfms/stop_cmd 0 -f >/dev/null 2>&1
fi

"$DFMSD" --card "$ADJ_FILE" > "$STDOUT_FILE" 2>&1 &
DFMSD_PID=$!
log_msg "PHASE 1 START: dfmsd pid=$DFMSD_PID log_start=$LOG_START"

parse_log_status() {
    cur_sz=$(file_size "$DFMS_LOG")
    if [ "$cur_sz" -lt "$LOG_START" ]; then
        skip=0
    else
        skip="$LOG_START"
    fi
    if [ "$cur_sz" -eq 0 ]; then
        printf '0 0 0 0 0\n'
        return
    fi
    dd if="$DFMS_LOG" bs=1 skip="$skip" 2>/dev/null | awk '
        BEGIN { cur=""; vfpn_ok=0; dpc_ok=0; clear_ok=0; any_ng=0; done=0 }
        /cmd\[[0-9]+\]: <card> vfpn adjust/ { cur="vfpn"; next }
        /cmd\[[0-9]+\]: <card> defect_pixel adjust/ { cur="dpc"; next }
        /cmd\[[0-9]+\]: <card> osd clear all/ { cur="clear"; next }
        /cmd\[[0-9]+\]:/ { cur="other"; next }
        /resp : OK/ {
            if (cur == "vfpn") { vfpn_ok=1; cur="" }
            else if (cur == "dpc") { dpc_ok=1; cur="" }
            else if (cur == "clear") { clear_ok=1; cur="" }
            next
        }
        /resp : NG/ { any_ng=1; cur=""; next }
        /dfms-client: thread exited/ || /dfms-client: reached to end-of-file/ { done=1 }
        END { printf "%d %d %d %d %d\n", vfpn_ok, dpc_ok, clear_ok, any_ng, done }
    '
}

stdout_is_done() {
    if [ -s "$STDOUT_FILE" ] && awk '/dfms-client: thread exited/ || /dfms-client: reached to end-of-file/ { f=1; exit } END { exit (f ? 0 : 1) }' "$STDOUT_FILE" 2>/dev/null; then
        return 0
    fi
    return 1
}

elapsed=0
ok_grace=0
VFPN_OK=0
DPC_OK=0
CLEAR_OK=0
ANY_NG=0
SCRIPT_DONE=0

while [ "$elapsed" -lt "$MAX_WAIT_SEC" ]; do
    st_line=$(parse_log_status)
    set -- $st_line
    VFPN_OK="${1:-0}"
    DPC_OK="${2:-0}"
    CLEAR_OK="${3:-0}"
    ANY_NG="${4:-0}"
    SCRIPT_DONE="${5:-0}"
    if [ "$ANY_NG" -eq 1 ]; then
        break
    fi
    if [ "$VFPN_OK" -eq 1 ] && [ "$DPC_OK" -eq 1 ] && [ "$CLEAR_OK" -eq 1 ]; then
        break
    fi
    if [ "$SCRIPT_DONE" -eq 1 ] || stdout_is_done; then
        SCRIPT_DONE=1
        break
    fi
    if [ "$VFPN_OK" -eq 1 ] && [ "$DPC_OK" -eq 1 ]; then
        ok_grace=$((ok_grace + POLL_SEC))
        if [ "$ok_grace" -ge 2 ]; then
            break
        fi
    fi
    if ! kill -0 "$DFMSD_PID" 2>/dev/null; then
        st_line=$(parse_log_status)
        set -- $st_line
        VFPN_OK="${1:-0}"
        DPC_OK="${2:-0}"
        CLEAR_OK="${3:-0}"
        ANY_NG="${4:-0}"
        SCRIPT_DONE="${5:-0}"
        break
    fi
    sleep "$POLL_SEC"
    elapsed=$((elapsed + POLL_SEC))
done

stop_dfmsd
rm -f "$ADJ_FILE" "$STDOUT_FILE" 2>/dev/null
log_msg "PHASE 1 END (${elapsed}s): vfpn_ok=$VFPN_OK dpc_ok=$DPC_OK clear_ok=$CLEAR_OK any_ng=$ANY_NG done=$SCRIPT_DONE"

if [ "$VFPN_OK" -ne 1 ] || [ "$DPC_OK" -ne 1 ] || [ "$ANY_NG" -ne 0 ]; then
    log_msg "COMBINED CAL FAIL (Phase 1): rolling back adj_vfpn/adj_dpc/adj_dpc2"
    exit 1
fi
if ! export_live_to_dir "$WORK_DIR/new_mapped"; then
    log_msg "COMBINED CAL FAIL (Phase 1): could not export calibrated tables"
    exit 1
fi

# Phase 2: 32-frame ISO 1600 2D bias against the live mapped tables.
if [ "$PHASE_GAP_SEC" -gt 0 ]; then
    sleep "$PHASE_GAP_SEC"
fi
log_msg "PHASE 2 START: running $BIAS_DAEMON --calibrate"
if [ ! -x "$BIAS_DAEMON" ]; then
    log_msg "COMBINED CAL FAIL (Phase 2): missing $BIAS_DAEMON; rolling back Phase 1"
    exit 1
fi
if ! preserve_previous_bias; then
    log_msg "COMBINED CAL FAIL (Phase 2): could not preserve the previous bias file"
    exit 1
fi

"$BIAS_DAEMON" --calibrate >/dev/null 2>&1
BIAS_RC=$?
if [ "$BIAS_RC" -ne 0 ] || [ ! -r "$BIAS_FILE" ]; then
    log_msg "COMBINED CAL FAIL (Phase 2 rc=$BIAS_RC): rolling back Phase 1 so VFPN/DPC & bias stay in sync"
    exit 1
fi
if ! "$BIAS_DAEMON" --selftest-verify "$BIAS_FILE" >/dev/null 2>&1; then
    log_msg "Phase 2 bias file readback CRC verification failed"
    exit 1
fi

if ! stage_mapped; then
    log_msg "COMBINED CAL FAIL: could not stage and verify calibrated tables"
    exit 1
fi

if [ "$WAS_APPLIED" -eq 1 ]; then
    if ! load_and_save_dir "$MAPPED_NEW" || ! enable_bias; then
        log_msg "COMBINED CAL FAIL: could not verify new applied calibration; restoring previous generation"
        exit 1
    fi
else
    if { [ -e "$BIAS_EN_FLAG" ] && ! disable_bias force; } || ! load_and_save_dir "$FACTORY_DIR"; then
        log_msg "COMBINED CAL FAIL: could not restore factory mapping with bias off after capture"
        exit 1
    fi
fi

if ! promote_mapped; then
    log_msg "COMBINED CAL FAIL: could not install verified mapped generation"
    exit 1
fi
CAL_COMMITTED=1
if ! rm -f "$BIAS_PREV" "$BIAS_ABSENT" || ! sync || ! rm -rf "$MAPPED_OLD" ||
    ! rm -f "$MAPPED_DIR/.bias_committed" "$LEGACY_MAPPED_FLAG" || ! finish_transaction; then
    log_msg "COMBINED CAL FAIL: could not finish verified commit; boot reconciliation may be required"
    exit 1
fi
RUN_OK=1
log_msg "COMBINED CAL OK: Phase 1 (VFPN+DPC) + Phase 2 (32-frame 2D Bias) complete"
exit 0
