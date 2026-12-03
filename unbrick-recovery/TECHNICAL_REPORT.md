# Samsung NX1 v1.41: Boot Chain & No-Disassembly Recovery Technical Report

> This technical report documents offline static binary analysis of the Samsung NX1 v1.41 firmware package (`NX1.bin`), bootloader (`02_ECEC865.bin`), recovery kernel (`rImage`), production kernel (`uImage`), and official service documentation.
>
> **Live Verification Update**: The pre-Linux four-button bootloader recovery chord documented in Section 3 (**Full Shutter + EVF + Wi-Fi + Top-LCD Backlight** on power-on → `rImage` → exFAT `/mnt/mmc/nx1.bin`) has subsequently been **verified effective on a live Samsung NX1 camera**. See [README.md](README.md) for the step-by-step recovery guide.
>
> **Evidence conventions**: **Observed** = direct bytes, decoded format, document text, or disassembled control flow; **Inferred** = interpretation supported by observations; **Not established** = requires additional live evidence or missing factory artifacts.

---

## Executive Summary

- **A live-verified no-disassembly recovery path exists in the stock bootloader: holding Full Shutter + EVF + Wi-Fi + Top-LCD Backlight on power-on selects `rImage` before normal Linux starts.** The branch and GPIO tests are observed machine code (`0x020035e4..0x0200364c`), and on a live NX1 camera it displays the blue `Recovery Mode` screen prompting the user to hold down the shutter button to proceed (`F/W Check` → `Update` → `Update Finish`). This recovers **Linux/kernel/RTOS/RootFS soft-bricks**, though it is not a remedy for damaged eMMC `boot0`/`boot1` areas.
- **A genuine Boot-ROM-compatible `downloader.bin` has not been recovered or constructed.** The similarly named `sbootloader.bin` (`21,308` bytes) found inside the updater initramfs is real, but its equivalence to the factory service downloader is **not established**. Never rename `sbootloader.bin` to `downloader.bin`.
- **Stock kernel `#1456` supports loadable modules, `/dev/mem`, and `/dev/kmem`, while stock `kexec` is unavailable (`-ENOSYS`).**

### Principal Artifact Identities (Stock v1.41 Baseline)

| Artifact | SHA-256 |
|---|---|
| `02_ECEC865.bin` (Bootloader) | `54f8ebd50a49b2f651aa137209bb3ceeefa27474a3a385ea6c58221d253cad07` |
| `03_p03.bin` (Production `uImage`) | `2341e25730331dec80530f30fdd3b813043ed87a5b977ce89624d5e7e3ebbac5` |
| Decoded production kernel (`Linux 3.5.0 #1456`) | `fd455fe785aee31e1d927207d70317c0393998a9e8f7800ffc7ece7abc2007e6` |
| `04_p04.bin` (Recovery `rImage`) | `9c8ad875aaa15f7bc09bc9a6c51c3bee35f1167195e20f400b9f77b1446cb488` |
| RootFS `libfirmware-upgrade.so` | `7be1066c84ccc4f04fc3f304f69bc57777dcd4d1fa6c6267b2037cf33fac9111` |
| Embedded `fw_recovery` (inside `rImage`) | `b47c5b1dea9cb3326d56d0dbcc6ada485dd8e7bdda12e88062e19dc36ea6c07c` |
| Embedded `sbootloader.bin` (inside `vImage`/`rImage`) | `09446aa8515c4faae44849fbde2d146e0ee460143186e300e4d13d2fd4eabf4a` |

---

## 1. Service Manual Findings & Recovery Distinctions

| Reference Section | Content | Recovery Implication |
|---|---|---|
| Section 7-1 (Product Initialization) | Powered-on DEV UI & factory settings reset | Resets user settings only; not Boot ROM repair |
| Section 7-2 (Body Firmware Update via User Menu) | SD root `nx1.bin`, menu update, two reboots (~5 min) | Standard upgrade path |
| Section 7-4 (Body Firmware Update via DEV Mode) | `nx_dev.adj` + firmware image; `FW UPDATE -> BODY F/W UPDATE` | Requires functioning UI; supports forced re-flash/downgrade |
| **Section 7-6 (Main PCB Recovery, Fig. 7-31)** | **Explicit disassembly, internal TP short, `< 1 GB` card, `downloader.bin` + `nx1.bin`** | **Factory hard-brick path; `downloader.bin` is not publicly available** |
| Section 8-4 (Entering CS Mode) | SD `Adjustment` directory & `nx_cs.adj`, Smart Auto | Factory calibration/adjustment UI |

### DEV / CS Entry vs. Pre-Linux Bootloader Recovery Chord
The service manual's powered-on DEV/CS sequence is:
1. Prepare the required service files on the SD card.
2. Power the camera on and select **Smart Auto**.
3. Press: **Down → OK → Up → OK → Right → hold EV and press OK.**

The **EV** exposure-compensation button in this powered-on sequence is **distinct from the EVF control** inferred for the pre-Linux four-input bootloader recovery branch.

---

## 2. Exact Firmware-to-Storage Mapping (10 SLP Entries ≠ 10 eMMC Partitions)

Image ordering comes from RootFS `/etc/imagetab`; destinations come from `/etc/parttab` (also embedded inside both `vImage` and `rImage` initramfs archives):

| SLP Entry | Bytes (Stock v1.41) | Logical Identity | Target Device / Role |
|---|---:|---|---|
| 1 (`01_p01.bin`) | 6,440,776 | **vImage** | Temporary upgrade Linux + initramfs; staged through the normal `uImage` target during update |
| 2 (`02_ECEC865.bin`) | 55,529 | **bootloader.bin** | **`/dev/mmcblk0boot0`** hardware boot area (written at sector 1 via `obs=512 seek=1`; sector 0 holds 512 B metadata) |
| 3 (`03_p03.bin`) | 3,248,872 | **uImage** | **`/dev/mmcblk0p6`**, normal production Linux |
| 4 (`04_p04.bin`) | 6,522,136 | **rImage** | **`/dev/mmcblk0p13`**, independent recovery Linux + initramfs |
| 5 (`05_p05.bin`) | 130,832 | **devicem4.bin** | **`/dev/mmcblk0boot1`**, early device-initialization Cortex-M4 firmware |
| 6 (`06_p06.bin`) | 11,751,744 | **rom.bin** | **`/dev/mmcblk0p7`**, A7 T-Kernel / RTOS imaging firmware |
| 7 (`07_p07.bin`) | 295,228,727 | **rootfs.img** | **`/dev/mmcblk0p10`**, LZOP-compressed ext4 RootFS |
| 8 (`08_p08.bin`) | 5,849,381 | **opt.img** | **`/dev/mmcblk0p11`**, LZOP-compressed ext4 `/opt` image |
| 9 (`09_p09.bin`) | 36,864 | **pcache.list** | **`/dev/mmcblk0p12`**, page-cache preload metadata (`PAGECACHELIST` at `0xfd8`) |
| 10 (`10_p10.bin`) | 61,612,016 | **snapshot.img** | **`/dev/mmcblk0p9`**, LZOP-encoded hibernation snapshot (`S1SUSPEND\0` at raw offset `0xff6`) |

### Additional Per-Camera Partitions (Not in `NX1.bin`)

| Device | Configured Purpose | Declared Size |
|---|---|---:|
| `mmcblk0p1` | Factory calibration / adjustment data (`adj`) | 20 MB |
| `mmcblk0p2` | User preferences (`pref`) | 10 MB |
| `mmcblk0p3` | Default preference / calibration data | 30 MB |
| `mmcblk0p4` | Extended partition container / EBR chain | — |
| `mmcblk0p5` | Recovery preference data | 20 MB |
| `mmcblk0p8` | RTOS data | 50 MB |
| `mmcblk0p14` | `opt-usr` (mounted `/opt/usr`) | Remaining space |
| `mmcblk0boot0` / `boot1` | Hardware eMMC boot areas | 4 MB each (declared) |

> **Layout discrepancy note**: `parttab` declares snapshot (`p9`) as 100 MB, whereas the embedded `vImage` repartition script allocates **150 MB** (matching decoded snapshot length `157,285,888` B and the bootloader's fixed `rImage` LBA `0x2d4801`). Always rely on the live camera's MBR/EBR and sysfs sizes when taking backups.

---

## 3. Boot-Stage Architecture & Pre-Linux Recovery Path

```text
SoC Mask ROM / Hardware Strap Selection
  [Mask ROM bytes & factory downloader.bin ABI not acquired]
       |
       v
boot0 Sector 0 Metadata (512 B) + DRIMe5 ARM Bootloader (SLP Entry 2, linked @ 0x02000200)
       |
       +-- Early Cortex-M4 init (Entry 5 / boot1), normally before recovery key check
       |
       +-- 4 active-low recovery inputs --> rImage (Entry 4 / user-area LBA 0x2d4801 = p13)
       |                                  --> embedded fw_recovery --> SD exFAT /mnt/mmc/nx1.bin
       |
       +-- Update flag active --> staged vImage via uImage target
       |                       --> make_partition + fw_upgrade --> full firmware restore
       |
       +-- A7 RTOS path (Entry 6 / p7)
       |
       +-- Invalid/missing snapshot signature --> Cold Linux uImage (Entry 3 / p6)
       |
       +-- Valid snapshot signature (S1SUSPEND\0) --> Resume hibernation image (Entry 10 / p9)
```

### 3.1 Observed Bootloader Machine Code (`02_ECEC865.bin`, linked base `0x02000200`)

| Linked Address | Observed Operation |
|---|---|
| `0x020035e4–0x020035f0` | Read **GPIO 116** (`GPIO_SHUTTER_KEY2`); skip recovery unless value is `0` |
| `0x020035f4–0x02003604` | Read shared GPIO field **`0x85180000 + 0xf4`** (`key_evf`, PR1 GPIO **179**); require `0` |
| `0x02003608–0x02003614` | Read shared GPIO field **`+0xb4`** (`wifi_key`, PR1 GPIO **50**); require `0` |
| `0x02003618–0x02003624` | Read shared GPIO field **`+0x108`** (`tnlcd_key`, PR1 GPIO **5**); require `0` |
| `0x02003628–0x02003634` | Print **`Recovery mode by KEY`**, **`Starting A9 for recovery.`** |
| `0x02003638–0x0200364c` | Load recovery `uImage` from eMMC user-area sector **`0x2d4801`** (byte offset `0x5a900200`) to `0x86007fc0`, then launch Linux at `0x86008000` |

- `0x02009e00–0x02009e34` is an active-low GPIO bit-read helper.
- **Availability boundary**: Early `boot0`, DRAM init, and early M4 (`boot1`) run before this key check; therefore this path recovers a broken production Linux kernel (`p6`), A7 RTOS (`p7`), RootFS (`p10`), or bad snapshot (`p9`), but cannot recover a destroyed `boot0`/`boot1` or shifted `p13` layout.

### 3.2 Embedded `rImage` SD Recovery Implementation (`04_p04.bin`)

| Image | Kernel Banner | Embedded Initramfs |
|---|---|---|
| `vImage` | Linux 3.5.0 `#21`, 2015-07-06 | 25,257,984 B newc CPIO (448 entries) |
| `uImage` | Linux 3.5.0 `#1456`, 2015-08-07 | None (mounts `mmcblk0p10` RootFS) |
| `rImage` | Linux 3.5.0 `#24`, 2015-07-07 | 30,820,864 B newc CPIO (454 entries) |

The active `/init` inside `rImage`:
1. Sets `slp_firmware=nx1.bin`.
2. Mounts `proc`/`sysfs`, sets up BusyBox, loads `exfat_core.ko` / `exfat_fs.ko`, and runs `mdev`.
3. Invokes **`fw_recovery nx1.bin`**.

Static Thumb disassembly of `fw_recovery` (`35,412` B, routine at `0xc094`, card mount at `0xc0f0–0xc164`) confirms:
- SD block device: **`/dev/mmcblk1p1`**
- Mount point: **`/mnt/mmc`**
- Filesystem type: **`exfat`**
- Firmware path: **`/mnt/mmc/nx1.bin`**
- Action: stages `vImage` into the `uImage` slot, writes the update flag at offset `0x1c0` of `boot0` sector 0 metadata, and reboots into `vImage`. `vImage`'s `/init` then executes `make_partition` (wiping & recreating the partition table) followed by `fw_upgrade` automatically without menu confirmation.

### 3.3 Snapshot Validity & Bootloader Serial Console
- At `0x0200450c–0x020045a0`, the bootloader reads 8 sectors starting at LBA `0x55001` and checks the 10-byte `S1SUSPEND\0` header; on mismatch, `0x020033ec–0x02003430` falls back to **cold boot** (`uImage`).
- The bootloader also contains a serial console (`console=ttyAMA0,115200n8`, triggered by CR `0x0d` on UART0 RX/TX = GPIO9(4)/(5)) supporting `boot 0` (cold), `boot 1` (snapshot), and `boot 2` (warm). No external no-disassembly UART connector is exposed on the camera exterior.

---

## 4. `downloader.bin` Audit & False Positives

Exhaustive searches across all 10 SLP payloads, decoded `vImage`/`rImage` initramfs archives, all 18,016 regular files in RootFS, and the decoded snapshot established:

1. **No genuine `downloader.bin` exists inside the stock public firmware package.**
2. **False positive resolved**: The literal string `/opt/downloader.bin` inside Entry 7 RootFS maps exclusively to `usr/bin/bluetooth-frwk-test` (offset `0x6855`) among Bluetooth OBEX test strings.
3. **`sbootloader.bin` is distinct**: Both `vImage` and `rImage` embed an identical `21,308`-byte `sbootloader.bin` (`09446aa8...`), which contains DRAM/LLI/cold-warm boot strings but is **not proven** to satisfy the Mask ROM's external downloader header, load address, signature, or transport ABI.

---

## 5. Upgrade Shared Single Points of Failure

In RootFS `libfirmware-upgrade.so`:
- `fw_get_img_info` (`0x4f14`) reads **512 bytes at offset 0** of `/dev/mmcblk0boot0`.
- `fw_set_img_info` (`0x50b8`) temporarily clears `force_ro`, writes **512 bytes at offset 0** of `/dev/mmcblk0boot0`, and restores read-only status.
- Bootloader flashing uses `obs=512 seek=1`. Therefore **sector 0 of `boot0` is live shared metadata**, and overwriting `/dev/mmcblk0boot0` from offset 0 with `02_ECEC865.bin` would destroy boot metadata.
- Normal upgrades (`fw_start_upgrade` @ `0x3548` → `fw_emmc_flash_upgrader` @ `0x65bc`) are **staged, not atomic A/B slot swaps** — interrupting power during `vImage` partition/flash writes remains a brick risk.

---

## 6. Production Kernel (`#1456`) Runtime Patchability Summary

For researchers exploring RAM-only experiments without flashing eMMC:

| Capability | Stock `#1456` Status | Verified Addresses / Notes |
|---|---|---|
| Loadable Kernel Modules | **Present** (`3.5.0 preempt mod_unload ARMv7 p2v8 `) | `sys_init_module` @ `0xc006d284`, `sys_delete_module` @ `0xc006e880`; exports `kallsyms_lookup_name` & `probe_kernel_write` |
| `/dev/mem` & `/dev/kmem` | **Compiled in** (no strict RAM filter observed) | `memory_open` @ `0xc02027f4`, `write_mem` @ `0xc0202f20`, `write_kmem` @ `0xc0202998`, `phys_mem_access_prot_allowed` @ `0xc02027b4` returns `1` |
| `kexec` | **Unavailable (`-ENOSYS`)** | `sys_kexec_load` aliases `sys_ni_syscall` @ `0xc0045048` (`mvn r0, #0x25; bx lr`) |

> **Warning on false "RAM-only" safety**: Never invoke `make_snapshot.sh`, `erase_snapshot.sh`, `hibernation.sh`, or `dfmsd` snapshot commands while testing RAM modifications, as hibernation can persist modified state or overwrite `p9`.
