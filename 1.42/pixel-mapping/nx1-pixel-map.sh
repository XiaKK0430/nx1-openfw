#!/bin/sh
# NX1 Guided Pixel Mapping Runner (Service Manual Section 8-8: VFPN & DEFECT Adjustment)
# Installed in RootFS at /usr/bin/nx1-pixel-map.sh (mode 0755, SMACK64 _).
# Invoked from di-camera-app Setup menu -> "Pixel Mapping" after user confirms body cap.
#
# Safety guarantees:
#   1. Exclusive lock prevents concurrent runs.
#   2. Never runs system_reset (preserves all user camera settings).
#   3. Backs up adj_vfpn (ID 8, 24064B), adj_dpc (ID 10, 5246976B), adj_dpc2 (ID 11, 1049600B)
#      and verifies exact byte sizes BEFORE launching dfmsd. Also keeps a one-time factory copy.
#   4. Executes exact VFPN & DEFECT commands via dfmsd --card /tmp/nx1_pixel_map.adj (no SD card required).
#   5. Verifies explicit "resp : OK" for BOTH "vfpn adjust" AND "defect_pixel adjust 30000 150000 1000000"
#      in the new /opt/share/dfms/dfms.log segment; on ANY failure/NG/timeout, automatically restores
#      all three eMMC calibration partitions from the verified pre-run backup.

PATH=/usr/bin:/bin:/usr/sbin:/sbin
export PATH

LOCK_DIR="${NX1_PM_LOCK_DIR:-/tmp/nx1_pixel_map.lock}"
ADJ_FILE="${NX1_PM_ADJ_FILE:-/tmp/nx1_pixel_map.adj}"
STDOUT_FILE="${NX1_PM_STDOUT_FILE:-/tmp/nx1_pixel_map.stdout}"
# Store permanent factory backup under /opt/share/dfms/ (explicitly preserved across
# firmware upgrades by /usr/sbin/restore_files.sh; /opt/usr is reformatted on FW flash!).
BAK_ROOT="${NX1_PM_BAK_ROOT:-/opt/share/dfms/nx1_pm_backup}"
MAPPED_FLAG="$BAK_ROOT/mapped.flag"
WORK_DIR="${NX1_PM_WORK_DIR:-/tmp/nx1_pm_work}"
LEGACY_BAK_ROOT="${NX1_PM_LEGACY_BAK_ROOT:-/opt/usr/nx1_pm_backup}"
DFMS_LOG="${NX1_PM_DFMS_LOG:-/opt/share/dfms/dfms.log}"
PREFMAN="${NX1_PM_PREFMAN:-/usr/bin/prefman}"
DFMSD="${NX1_PM_DFMSD:-/usr/bin/dfmsd}"
VCONFTOOL="${NX1_PM_VCONFTOOL:-/usr/bin/vconftool}"
MAX_WAIT_SEC="${NX1_PM_TIMEOUT:-600}"
POLL_SEC="${NX1_PM_POLL_SEC:-1}"

# Exact byte sizes of adj_vfpn (8), adj_dpc (10), adj_dpc2 (11) verified from libprefman.so
SZ_VFPN=24064
SZ_DPC=5246976
SZ_DPC2=1049600
PREF_MAGIC="33003300"

mkdir "$LOCK_DIR" 2>/dev/null || exit 2

DFMSD_PID=""
ORIG_NOLENS=""
BACKUP_READY=0
RUN_OK=0
CAL_STARTED=0

log_msg() {
    mkdir -p "$BAK_ROOT" 2>/dev/null
    printf '%s %s\n' "$(date '+%Y%m%d %H:%M:%S' 2>/dev/null || echo '0')" "$1" >> "$BAK_ROOT/last_run.log" 2>/dev/null
}

file_size() {
    if [ ! -f "$1" ]; then
        echo 0
        return
    fi
    wc -c < "$1" 2>/dev/null | awk '{print $1+0}'
}

file_magic4() {
    if [ ! -r "$1" ]; then
        echo ""
        return
    fi
    od -An -tx1 -N4 "$1" 2>/dev/null | awk '{printf "%s%s%s%s", $1, $2, $3, $4}'
}

verify_backup_dir() {
    d="$1"
    s8=$(file_size "$d/adj_vfpn.bin")
    s10=$(file_size "$d/adj_dpc.bin")
    s11=$(file_size "$d/adj_dpc2.bin")
    if [ "$s8" -ne "$SZ_VFPN" ] || [ "$s10" -ne "$SZ_DPC" ] || [ "$s11" -ne "$SZ_DPC2" ]; then
        log_msg "Verify $d failed sizes: vfpn=$s8/$SZ_VFPN dpc=$s10/$SZ_DPC dpc2=$s11/$SZ_DPC2"
        return 1
    fi
    m8=$(file_magic4 "$d/adj_vfpn.bin")
    m10=$(file_magic4 "$d/adj_dpc.bin")
    m11=$(file_magic4 "$d/adj_dpc2.bin")
    if [ "$m8" != "$PREF_MAGIC" ] || [ "$m10" != "$PREF_MAGIC" ] || [ "$m11" != "$PREF_MAGIC" ]; then
        log_msg "Verify $d failed magic: vfpn=$m8 dpc=$m10 dpc2=$m11 (want $PREF_MAGIC)"
        return 1
    fi
    return 0
}

restore_from_dir() {
    d="$1"
    log_msg "RESTORE: loading adj_vfpn (8), adj_dpc (10), adj_dpc2 (11) from $d"
    r_ok=1
    "$PREFMAN" load_file 8 "$d/adj_vfpn.bin" >/dev/null 2>&1 || r_ok=0
    "$PREFMAN" save 8 >/dev/null 2>&1 || r_ok=0
    "$PREFMAN" load_file 10 "$d/adj_dpc.bin" >/dev/null 2>&1 || r_ok=0
    "$PREFMAN" save 10 >/dev/null 2>&1 || r_ok=0
    "$PREFMAN" load_file 11 "$d/adj_dpc2.bin" >/dev/null 2>&1 || r_ok=0
    "$PREFMAN" save 11 >/dev/null 2>&1 || r_ok=0
    sync
    log_msg "RESTORE: done from $d (ok=$r_ok)"
    [ "$r_ok" -eq 1 ]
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

restore_backups() {
    [ "$BACKUP_READY" -eq 1 ] || return 1
    restore_from_dir "$WORK_DIR/latest"
}

restore_nolens() {
    if [ -n "$ORIG_NOLENS" ]; then
        "$PREFMAN" set 0 0x3071 l "$ORIG_NOLENS" >/dev/null 2>&1
        "$PREFMAN" save 0 >/dev/null 2>&1
    fi
}

cleanup() {
    stop_dfmsd
    rm -f "$ADJ_FILE" "$STDOUT_FILE" 2>/dev/null
    if [ "$RUN_OK" -ne 1 ] && [ "$BACKUP_READY" -eq 1 ] && [ "${CAL_STARTED:-0}" -eq 1 ]; then
        restore_backups
    fi
    rm -rf "$WORK_DIR" 2>/dev/null
    restore_nolens
    sync
    rmdir "$LOCK_DIR" 2>/dev/null
}
trap cleanup EXIT INT TERM

maybe_migrate_legacy_factory() {
    if ! verify_backup_dir "$BAK_ROOT/factory" && [ -d "$LEGACY_BAK_ROOT/factory" ] && verify_backup_dir "$LEGACY_BAK_ROOT/factory"; then
        mkdir -p "$BAK_ROOT/factory" 2>/dev/null
        cp "$LEGACY_BAK_ROOT/factory/adj_vfpn.bin" "$BAK_ROOT/factory/adj_vfpn.bin" 2>/dev/null
        cp "$LEGACY_BAK_ROOT/factory/adj_dpc.bin" "$BAK_ROOT/factory/adj_dpc.bin" 2>/dev/null
        cp "$LEGACY_BAK_ROOT/factory/adj_dpc2.bin" "$BAK_ROOT/factory/adj_dpc2.bin" 2>/dev/null
        sync
        log_msg "Migrated legacy factory backup from $LEGACY_BAK_ROOT/factory to $BAK_ROOT/factory"
    fi
}

# =============================================================================
# Mode B: --restore-factory (restore immutable pre-first-mapping eMMC backup)
# =============================================================================
if [ "${1:-}" = "--restore-factory" ]; then
    mkdir -p "$BAK_ROOT" "$WORK_DIR/pre_restore" || exit 1
    : > "$BAK_ROOT/last_run.log" 2>/dev/null
    log_msg "START: NX1 Restore Factory Pixel Mapping"
    maybe_migrate_legacy_factory
    if ! verify_backup_dir "$BAK_ROOT/factory"; then
        log_msg "ERROR: No valid immutable factory backup in $BAK_ROOT/factory; aborting"
        exit 1
    fi
    # Snapshot current calibration in RAM tmpfs before overwriting, so partial write can be recovered
    rm -f "$WORK_DIR/pre_restore/adj_vfpn.bin" "$WORK_DIR/pre_restore/adj_dpc.bin" "$WORK_DIR/pre_restore/adj_dpc2.bin"
    "$PREFMAN" save_file 8 "$WORK_DIR/pre_restore/adj_vfpn.bin" >/dev/null 2>&1
    "$PREFMAN" save_file 10 "$WORK_DIR/pre_restore/adj_dpc.bin" >/dev/null 2>&1
    "$PREFMAN" save_file 11 "$WORK_DIR/pre_restore/adj_dpc2.bin" >/dev/null 2>&1
    sync
    PRE_RESTORE_OK=0
    if verify_backup_dir "$WORK_DIR/pre_restore"; then
        PRE_RESTORE_OK=1
    fi
    if restore_from_dir "$BAK_ROOT/factory"; then
        rm -f "$MAPPED_FLAG" 2>/dev/null
        sync
        RUN_OK=1
        log_msg "SUCCESS: Factory Pixel Mapping restored (factory/ preserved immutable, mapped.flag cleared)"
        exit 0
    fi
    log_msg "ERROR: prefman restore from factory/ failed"
    if [ "$PRE_RESTORE_OK" -eq 1 ]; then
        log_msg "ROLLBACK: restoring pre_restore/ snapshot"
        restore_from_dir "$WORK_DIR/pre_restore"
    fi
    exit 1
fi

mkdir -p "$BAK_ROOT" "$WORK_DIR/latest" || exit 1
: > "$BAK_ROOT/last_run.log" 2>/dev/null
log_msg "START: NX1 Pixel Mapping (VFPN & DEFECT Adjustment)"
maybe_migrate_legacy_factory

# 1. Record original Release w/o Lens preference (domain 0, offset 0x3071)
ORIG_NOLENS=$("$PREFMAN" get 0 0x3071 l 2>/dev/null | awk '/value =/{print $3; exit}')
case "$ORIG_NOLENS" in
    0|1) ;;
    *) ORIG_NOLENS="" ;;
esac
log_msg "Saved original nolens=$ORIG_NOLENS"

# 2. Verify and save pre-run 3-partition backup BEFORE touching calibration
rm -f "$WORK_DIR/latest/adj_vfpn.bin" "$WORK_DIR/latest/adj_dpc.bin" "$WORK_DIR/latest/adj_dpc2.bin"
"$PREFMAN" save_file 8 "$WORK_DIR/latest/adj_vfpn.bin" >/dev/null 2>&1
"$PREFMAN" save_file 10 "$WORK_DIR/latest/adj_dpc.bin" >/dev/null 2>&1
"$PREFMAN" save_file 11 "$WORK_DIR/latest/adj_dpc2.bin" >/dev/null 2>&1
sync

s8=$(file_size "$WORK_DIR/latest/adj_vfpn.bin")
s10=$(file_size "$WORK_DIR/latest/adj_dpc.bin")
s11=$(file_size "$WORK_DIR/latest/adj_dpc2.bin")
log_msg "Backup sizes: vfpn=$s8/$SZ_VFPN dpc=$s10/$SZ_DPC dpc2=$s11/$SZ_DPC2"
if ! verify_backup_dir "$WORK_DIR/latest"; then
    log_msg "ERROR: Pre-run calibration backup incomplete or invalid magic; aborting without modifying eMMC"
    exit 1
fi
BACKUP_READY=1

# Preserve an immutable first-run factory copy in /opt/share/dfms/nx1_pm_backup/factory/
# (automatically preserved across firmware upgrades by /usr/sbin/restore_files.sh).
if ! verify_backup_dir "$BAK_ROOT/factory"; then
    mkdir -p "$BAK_ROOT/factory" 2>/dev/null
    cp "$WORK_DIR/latest/adj_vfpn.bin" "$BAK_ROOT/factory/adj_vfpn.bin" 2>/dev/null
    cp "$WORK_DIR/latest/adj_dpc.bin" "$BAK_ROOT/factory/adj_dpc.bin" 2>/dev/null
    cp "$WORK_DIR/latest/adj_dpc2.bin" "$BAK_ROOT/factory/adj_dpc2.bin" 2>/dev/null
    sync
    if ! verify_backup_dir "$BAK_ROOT/factory"; then
        log_msg "ERROR: Failed to persist verified immutable factory backup in $BAK_ROOT/factory; aborting"
        exit 1
    fi
    log_msg "Saved one-time immutable factory backup in $BAK_ROOT/factory"
fi

# 3. Write self-contained VFPN & DEFECT adjustment script to /tmp
# Note: dfmsd --card strips directory and opens /tmp/<basename> directly (zero SD card dependency).
# control osd off suppresses dfmsd's grid OSD; osd clear all wipes RTOS IPCC factory OSD immediately
# after defect_pixel adjust completes, before stop_dfmsd calls factory_osd_deinit().
cat <<'EOF' > "$ADJ_FILE"
control osd off
sys_param nolens on
sys_param display_save off
sys_param power_save off
vfpn adjust
defect_pixel adjust 30000 150000 1000000
osd clear all
EOF

# 4. Snapshot dfms.log byte offset and reset stop_cmd before launching dfmsd
LOG_START=$(file_size "$DFMS_LOG")
: > "$STDOUT_FILE" 2>/dev/null
if [ -x "$VCONFTOOL" ]; then
    "$VCONFTOOL" set -t int memory/dfms/stop_cmd 0 -f >/dev/null 2>&1
fi

CAL_STARTED=1
"$DFMSD" --card "$ADJ_FILE" > "$STDOUT_FILE" 2>&1 &
DFMSD_PID=$!
log_msg "Launched dfmsd pid=$DFMSD_PID log_start=$LOG_START"

# 5. Poll new dfms.log segment (and stdout) until calibration+clear finishes, NG occurs, or timeout expires
parse_log_status() {
    cur_sz=$(file_size "$DFMS_LOG")
    if [ "$cur_sz" -lt "$LOG_START" ]; then
        # dfmsd rotated dfms.log -> dfms.log.old on startup; inspect from start of new log
        skip=0
    else
        skip="$LOG_START"
    fi
    if [ "$cur_sz" -eq 0 ]; then
        echo "0 0 0 0 0"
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
        /resp : NG/ {
            if (cur == "vfpn" || cur == "dpc") { any_ng=1; cur="" }
            next
        }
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
        # Re-read log once more after process exit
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
log_msg "Result after ${elapsed}s: vfpn_ok=$VFPN_OK dpc_ok=$DPC_OK clear_ok=$CLEAR_OK any_ng=$ANY_NG done=$SCRIPT_DONE"

if [ "$VFPN_OK" -eq 1 ] && [ "$DPC_OK" -eq 1 ] && [ "$ANY_NG" -eq 0 ]; then
    printf 'mapped\n' > "$MAPPED_FLAG" 2>/dev/null
    sync
    RUN_OK=1
    log_msg "SUCCESS: VFPN & DEFECT Adjustment completed and verified OK (mapped.flag set)"
    exit 0
fi

log_msg "FAIL: VFPN & DEFECT Adjustment did not pass (triggering automatic 3-partition rollback)"
exit 1
