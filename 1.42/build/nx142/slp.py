"""Strict, streaming SLP parser/repacker with an unconditional recovery lock."""
import hashlib
import os
from pathlib import Path
import re
import struct
import zlib

HEADER_SIZE=0x130
LOCKED=(1,2,3,4,5,8,9)
MUTABLE=frozenset({6,7,10})
FACTORY_SHA256="a88454a2e69556c2d65c89bebeb7a90eb3366671d3b2edd1abd2cd34e83e1929"
FACTORY_SIZE=390877181


def crc32_comp(data):
    return (~zlib.crc32(data))&0xffffffff


def inspect(path):
    path=Path(path);total=path.stat().st_size
    with path.open("rb") as stream:
        header=stream.read(HEADER_SIZE)
        if len(header)!=HEADER_SIZE or header[:4]!=b"SLP\0" or header[12:16]!=b"NX1\0":
            raise ValueError("not a complete NX1 SLP header")
        try:version=header[4:12].split(b"\0",1)[0].decode("ascii")
        except UnicodeDecodeError as error:raise ValueError("non-ASCII version") from error
        if not re.fullmatch(r"\d\.\d{2}",version) or header[4:12]!=version.encode().ljust(8,b"\0"):
            raise ValueError("noncanonical version field")
        if struct.unpack_from("<I",header,0x2c)[0]!=10:
            raise ValueError("SLP must contain exactly ten entries")
        whole=hashlib.sha256(header);cursor=HEADER_SIZE;entries=[]
        for index in range(10):
            size,crc,offset,flags,label=struct.unpack_from("<4I8s",header,0x40+index*24)
            if not size or offset!=cursor or offset+size>total:
                raise ValueError(f"entry {index+1}: noncontiguous, empty, overlapping or out of bounds")
            digest=hashlib.sha256();calculated=0;remaining=size
            while remaining:
                chunk=stream.read(min(1048576,remaining))
                if not chunk:raise ValueError("truncated SLP payload")
                digest.update(chunk);whole.update(chunk);calculated=zlib.crc32(chunk,calculated)
                remaining-=len(chunk)
            calculated=(~calculated)&0xffffffff
            if calculated!=crc:raise ValueError(f"entry {index+1}: complemented CRC32 mismatch")
            entries.append(dict(number=index+1,size=size,offset=offset,crc32=crc,
                                sha256=digest.hexdigest(),flags=flags,name_hex=label.hex(),
                                recovery_locked=index+1 in LOCKED))
            cursor=offset+size
        if cursor!=total:raise ValueError("trailing bytes outside SLP entries")
    return dict(version=version,bytes=total,sha256=whole.hexdigest(),
                header_hex=header.hex(),entries=entries)


def verify_factory(path):
    result=inspect(path)
    if result["version"]!="1.41" or result["bytes"]!=FACTORY_SIZE or result["sha256"]!=FACTORY_SHA256:
        raise ValueError("input is not the pinned factory NX1 v1.41 container")
    return result


def verify_recovery_lock(stock,candidate):
    for image in (stock,candidate):
        if len(image["entries"])!=10 or [e["number"] for e in image["entries"]]!=list(range(1,11)) or \
           len(bytes.fromhex(image["header_hex"]))!=HEADER_SIZE:
            raise ValueError("incomplete or reordered SLP verification metadata")
    if stock["version"]!="1.41" or candidate["version"]!="1.42":
        raise ValueError("repack must be v1.41 -> v1.42")
    before=bytes.fromhex(stock["header_hex"])[:0x40]
    after=bytearray(bytes.fromhex(candidate["header_hex"])[:0x40])
    after[4:12]=before[4:12]
    if bytes(after)!=before:raise ValueError("unapproved fixed-header edit")
    for a,b in zip(stock["entries"],candidate["entries"]):
        if a["number"]!=b["number"] or a["flags"]!=b["flags"] or a["name_hex"]!=b["name_hex"]:
            raise ValueError("entry identity/flash flags changed")
        if a["number"] in LOCKED and any(a[key]!=b[key] for key in ("size","sha256","crc32")):
            raise ValueError("immutable recovery/kernel component changed")
    return dict(status="PASS",locked_entries=list(LOCKED),
                checks=["length","SHA-256","complemented CRC32","identity/flash flags"])


def _file_identity(path):
    size=0;crc=0;digest=hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda:stream.read(1048576),b""):
            size+=len(chunk);crc=zlib.crc32(chunk,crc);digest.update(chunk)
    if not size or size>0xffffffff:raise ValueError("invalid replacement size")
    return size,(~crc)&0xffffffff,digest.hexdigest()


def repack(stock_path,replacements,output):
    stock_path,output=Path(stock_path),Path(output)
    if output.resolve()==stock_path.resolve() or output.exists() or output.is_symlink():
        raise ValueError("output must be a new file, never the stock container")
    if any(type(number) is not int or number not in MUTABLE for number in replacements):
        raise ValueError("hard recovery lock: only entries 6, 7 and 10 are mutable")
    stock=inspect(stock_path)
    if stock["version"]!="1.41":raise ValueError("repack source must be v1.41")
    identities={n:_file_identity(p) for n,p in replacements.items()}
    header=bytearray.fromhex(stock["header_hex"]);header[4:12]=b"1.42\0\0\0\0"
    cursor=HEADER_SIZE
    for index,entry in enumerate(stock["entries"]):
        number=index+1
        size,crc=(identities[number][:2] if number in identities else (entry["size"],entry["crc32"]))
        if cursor+size>0xffffffff:raise ValueError("SLP offset overflow")
        struct.pack_into("<4I",header,0x40+index*24,size,crc,cursor,entry["flags"])
        cursor+=size
    created=False
    try:
        with output.open("xb") as target,stock_path.open("rb") as original:
            created=True;target.write(header)
            for entry in stock["entries"]:
                number=entry["number"];remaining=identities[number][0] if number in identities else entry["size"]
                replacement=Path(replacements[number]).open("rb") if number in identities else None
                source=replacement or original
                if replacement is None:original.seek(entry["offset"])
                try:
                    while remaining:
                        chunk=source.read(min(1048576,remaining))
                        if not chunk:raise ValueError("source changed/truncated during repack")
                        target.write(chunk);remaining-=len(chunk)
                finally:
                    if replacement is not None:replacement.close()
            target.flush();os.fsync(target.fileno())
        candidate=inspect(output);verify_recovery_lock(stock,candidate)
        for number,(_,_,digest) in identities.items():
            if candidate["entries"][number-1]["sha256"]!=digest:
                raise ValueError("replacement changed during repack")
        return candidate
    except Exception:
        if created:output.unlink(missing_ok=True)
        raise
