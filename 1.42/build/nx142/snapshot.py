"""Strict stock snapshot signature invalidation; not a universal cold-boot proof."""
import ctypes
import hashlib
import os
from pathlib import Path
import struct
import subprocess
import zlib

STOCK_SHA="f72d48e2e1230abeead71180719a37937a6aaa27afab0da8d106114a255bd18e"
OUTPUT_SHA="e60be9ff7df038513f5cfa89fb2ebd55b980ae436a7762e2fb1acb3ee3f6118d"
HEADER=bytes.fromhex("894c5a4f000d0a1a0a10302030094002010300000d0000000057020b6b000000000019f501bc")


def blocks(data):
    if bytes(data[:0x26])!=HEADER:raise ValueError("unexpected snapshot LZOP header")
    rows=[];at=0x26
    while True:
        if at+4>len(data):raise ValueError("missing LZOP terminator")
        raw=struct.unpack_from(">I",data,at)[0]
        if not raw:
            if at+4!=len(data):raise ValueError("trailing LZOP bytes")
            return rows
        if at+12>len(data):raise ValueError("truncated LZOP block header")
        compressed,checksum=struct.unpack_from(">II",data,at+4)
        if raw>262144 or not 0<compressed<=raw or at+12+compressed>len(data):
            raise ValueError("invalid LZOP block bounds")
        rows.append(dict(header=at,raw_bytes=raw,stored_bytes=compressed,
                         checksum=checksum,payload=at+12,end=at+12+compressed))
        at+=12+compressed


def _native_lzo(data,size):
    library=ctypes.CDLL("liblzo2.so.2")
    function=library.lzo1x_decompress_safe
    function.argtypes=[ctypes.c_void_p,ctypes.c_size_t,ctypes.c_void_p,
                       ctypes.POINTER(ctypes.c_size_t),ctypes.c_void_p]
    function.restype=ctypes.c_int
    source=ctypes.create_string_buffer(data);out=ctypes.create_string_buffer(size)
    length=ctypes.c_size_t(size)
    if function(source,len(data),out,ctypes.byref(length),None)!=0 or length.value!=size:
        raise ValueError("snapshot LZO block decompression failed")
    return out.raw


def raw_block(data,row):
    if row["header"]<0x26 or row["header"]+12>len(data) or \
       struct.unpack_from(">III",data,row["header"])!= \
       (row["raw_bytes"],row["stored_bytes"],row["checksum"]) or \
       row["payload"]!=row["header"]+12 or row["end"]!=row["payload"]+row["stored_bytes"]:
        raise ValueError("stale or invalid snapshot block descriptor")
    payload=bytes(data[row["payload"]:row["end"]])
    if len(payload)!=row["stored_bytes"]:raise ValueError("truncated snapshot payload")
    if row["stored_bytes"]==row["raw_bytes"]:
        raw=payload
    elif os.name=="nt":
        root=str(Path(__file__).resolve().parents[1])
        root="/mnt/"+root[0].lower()+root[2:].replace("\\","/")
        code=("import sys;from nx142.snapshot import _native_lzo;"
              "sys.stdout.buffer.write(_native_lzo(sys.stdin.buffer.read(),int(sys.argv[1])))")
        run=subprocess.run(["wsl","-d","Ubuntu-24.04","--cd",root,"--exec",
                            "python3","-c",code,str(row["raw_bytes"])],
                           input=payload,capture_output=True,timeout=30)
        if run.returncode:raise ValueError("WSL snapshot decompression failed: "+run.stderr.decode(errors="replace"))
        raw=run.stdout
    else:
        raw=_native_lzo(payload,row["raw_bytes"])
    if len(raw)!=row["raw_bytes"] or zlib.adler32(raw)&0xffffffff!=row["checksum"]:
        raise ValueError("snapshot raw length/Adler32 mismatch")
    return raw


def stage(stock):
    if len(stock)!=61612016 or hashlib.sha256(stock).hexdigest()!=STOCK_SHA:
        raise ValueError("snapshot requires exact factory entry10")
    rows=blocks(stock)
    if len(rows)!=600 or bytes(stock[0x26:0x32]).hex()!="000400000002a3ecf8b9242b":
        raise ValueError("unexpected stock snapshot first block")
    raw=raw_block(stock,rows[0])
    if raw[0xff6:0x1000]!=b"S1SUSPEND\0":raise ValueError("missing raw S1 signature")
    modified=bytearray(raw);modified[0xff6:0x1000]=bytes(10)
    checksum=zlib.adler32(modified)&0xffffffff
    if checksum!=0xac5d2185:raise ValueError("invalid modified block0 checksum")
    result=bytes(stock[:0x26])+struct.pack(">III",262144,262144,checksum)+bytes(modified)+bytes(stock[rows[0]["end"]:])
    if len(result)!=61701124 or hashlib.sha256(result).hexdigest()!=OUTPUT_SHA or \
       (~zlib.crc32(result))&0xffffffff!=0x07b82e52:
        raise ValueError("snapshot candidate identity mismatch")
    rebuilt=blocks(result)
    if len(rebuilt)!=600 or result[rebuilt[1]["header"]:]!=stock[rows[1]["header"]:]:
        raise ValueError("snapshot stock block suffix changed")
    return result,dict(scope="raw S1 signature invalidation only",original_sha256=STOCK_SHA,
                       patched_sha256=OUTPUT_SHA,size=len(result),complemented_crc32=0x07b82e52,
                       blocks=600,remaining_stock_blocks_identical=599,raw_changed_bytes=9,
                       raw_signature_offset=0xff6,raw_signature_bytes=10,block0_uncompressed=True,
                       all_boots_forced_fresh=False,warm_resume_qualified=False,
                       a7_fresh_initialization_proven_by_this_repack=False,
                       flashable=False,release_status="BLOCKED")
