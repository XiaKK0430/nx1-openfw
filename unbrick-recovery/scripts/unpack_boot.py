import gzip
import hashlib
import json
import os
import re
import struct
import zlib
from pathlib import Path

OUT = Path(os.environ.get("NX1_RECOVERY_OUT", "./unbrick-output"))
ROOT = Path(os.environ.get("NX1_STOCK_ROOT", "./nx1-stock"))
records = []


def parse_cpio(data):
    offset = 0
    files = []
    while data[offset:offset + 6] in [b"070701", b"070702"]:
        h = [int(data[offset + 6 + 8*i:offset + 14 + 8*i], 16) for i in range(13)]
        nsize, size, mode = h[11], h[6], h[1]
        name = data[offset + 110:offset + 110 + nsize - 1].decode("utf-8", "replace")
        begin = (offset + 110 + nsize + 3) & ~3
        body = data[begin:begin + size]
        files.append({"name": name, "mode": oct(mode), "size": size,
                      "data": body, "sha256": hashlib.sha256(body).hexdigest()})
        offset = (begin + size + 3) & ~3
        if name == "TRAILER!!!":
            break
    return files


for name in ["01_p01.bin", "03_p03.bin", "04_p04.bin"]:
    data = (ROOT / "fw" / "parts" / name).read_bytes()
    candidates = []
    for m in re.finditer(b"\x1f\x8b\x08", data):
        try:
            dc = zlib.decompressobj(31)
            raw = dc.decompress(data[m.start():])
            if dc.eof and len(raw) > 10000:
                candidates.append((m.start(), raw, len(data) - m.start() - len(dc.unused_data)))
        except zlib.error:
            pass
    if not candidates:
        raise ValueError(f"No large gzip member found: {name}")
    offset, raw, compressed = max(candidates, key=lambda x: len(x[1]))
    (OUT / (name + ".kernel")).write_bytes(raw)
    banner = re.search(rb"Linux version[^\0\n]*", raw)
    rec = {"part": name, "gzip_file_offset": offset, "compressed_bytes": compressed,
           "kernel_bytes": len(raw), "kernel_sha256": hashlib.sha256(raw).hexdigest(),
           "banner": banner.group().decode() if banner else None, "archives": []}
    print(name, rec["kernel_bytes"], rec["kernel_sha256"], rec["banner"])
    for m in re.finditer(b"\x1f\x8b\x08", raw):
        try:
            dc = zlib.decompressobj(31)
            cpio = dc.decompress(raw[m.start():])
            if not dc.eof or not cpio.startswith((b"070701", b"070702")):
                continue
        except zlib.error:
            continue
        entries = parse_cpio(cpio)
        arcname = f"{name}.initramfs-{m.start():x}"
        texts = []
        archive = {"kernel_offset": m.start(), "cpio_sha256": hashlib.sha256(cpio).hexdigest(),
                   "files": [], "selected_evidence": []}
        for ent in entries:
            body = ent.pop("data")
            archive["files"].append(ent)
            if (len(body) < 100000 and body.startswith(b"#!")) or re.search(
                    r"(?i)(^|/)(init|imagetab|parttab|.*downloader.*|.*dnloader.*|.*fw.*\.sh|.*rc.*\.sh)$", ent["name"]):
                if body and len(body) < 500000:
                    safe = re.sub(r"[^a-zA-Z0-9._-]", "_", ent["name"])
                    output = f"{arcname}__{safe}"
                    (OUT / output).write_bytes(body)
                    archive["selected_evidence"].append(output)
                    texts.append(ent["name"])
        print(" initramfs", len(cpio), len(entries), "selected", texts)
        (OUT / (arcname + ".cpio")).write_bytes(cpio)
        rec["archives"].append(archive)
    hits = [{"offset": hex(m.start()), "text": m.group().decode("ascii")}
            for m in re.finditer(rb"[\x20-\x7e]{5,}", raw)
            if re.search(rb"(?i)downloader\.bin|dnloader|nx1\.bin|nx\.bin|ColdBoot|recovery mode|/sdcard/|/dev/mmcblk0", m.group())]
    rec["interesting_strings"] = hits
    records.append(rec)
(OUT / "boot-kernels.json").write_text(json.dumps(records, indent=2), encoding="utf-8")
