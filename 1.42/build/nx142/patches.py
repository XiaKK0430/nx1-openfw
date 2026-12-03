"""Exact-width byte transactions and bounded ARM branch encoding."""
from dataclasses import dataclass
import hashlib
import struct


@dataclass(frozen=True)
class Patch:
    offset:int
    old:bytes
    new:bytes
    purpose:str


def _validate(original,patches):
    spans=[]
    for p in patches:
        if type(p.offset) is not int or p.offset<0 or not p.old or len(p.old)!=len(p.new):
            raise ValueError("patch must have a nonempty fixed-width span")
        end=p.offset+len(p.old)
        if end>len(original) or original[p.offset:end]!=p.old:
            raise ValueError(f"stock byte precondition failed at {p.offset:#x}")
        spans.append((p.offset,end))
    for a,b in zip(sorted(spans),sorted(spans)[1:]):
        if a[1]>b[0]:raise ValueError("overlapping patch spans")


def apply(original,patches):
    patches=tuple(patches);_validate(original,patches)
    result=bytearray(original)
    for p in patches:result[p.offset:p.offset+len(p.new)]=p.new
    verify(original,result,patches)
    return bytes(result)


def verify(original,patched,patches):
    patches=tuple(patches);_validate(original,patches)
    if len(original)!=len(patched):raise ValueError("patched size changed")
    complement=bytearray(patched)
    for p in patches:
        if patched[p.offset:p.offset+len(p.new)]!=p.new:raise ValueError("patched bytes differ")
        complement[p.offset:p.offset+len(p.old)]=p.old
    if complement!=original:raise ValueError("change outside authorized spans")
    return {"size":len(original),"original_sha256":hashlib.sha256(original).hexdigest(),
            "patched_sha256":hashlib.sha256(patched).hexdigest(),
            "authorized_span_bytes":sum(len(p.old) for p in patches),
            "unchanged_complement_bytes":len(original)-sum(len(p.old) for p in patches),
            "patches":[dict(offset=p.offset,old=p.old.hex(),new=p.new.hex(),purpose=p.purpose) for p in patches]}


def arm_branch(source,target,link=False,condition=14):
    if source&3 or target&3 or not 0<=condition<=14:raise ValueError("unaligned/invalid ARM branch")
    displacement=target-(source+8)
    if displacement<-(1<<25) or displacement>=(1<<25):raise ValueError("ARM branch out of range")
    return struct.pack("<I",(condition<<28)|0x0a000000|(int(link)<<24)|((displacement>>2)&0xffffff))
