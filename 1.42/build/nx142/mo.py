"""Lossless raw gettext pairs; deterministic, sorted, hash-free MO output."""
import struct
import re

MAGIC=0x950412de
TONE_ROWS={
    "en":{b"Tone Mode":b"Tone Mode",b"Stock":b"Stock",b"S-Log2":b"S-Log2",
          b"S-Log3":b"S-Log3",b"HLG":b"HLG"},
    "zh_CN":{b"Tone Mode":"伽玛".encode(),b"Stock":"原始".encode(),b"S-Log2":b"S-Log2",
             b"S-Log3":b"S-Log3",b"HLG":b"HLG"},
}


def parse(blob):
    if len(blob)<28:raise ValueError("truncated MO header")
    if blob[:4]==struct.pack("<I",MAGIC):endian="<"
    elif blob[:4]==struct.pack(">I",MAGIC):endian=">"
    else:raise ValueError("invalid MO magic")
    _,revision,count,original,translated,_,_=struct.unpack_from(endian+"7I",blob)
    if revision!=0 or count>1000000:raise ValueError("unsupported MO revision/count")
    for offset in (original,translated):
        if offset<28 or offset+count*8>len(blob):raise ValueError("MO table out of bounds")
    def string(table,index):
        length,offset=struct.unpack_from(endian+"2I",blob,table+8*index)
        if offset+length>=len(blob) or blob[offset+length]!=0:raise ValueError("MO string out of bounds")
        return bytes(blob[offset:offset+length])
    result={}
    for i in range(count):
        key,value=string(original,i),string(translated,i)
        if key in result:raise ValueError("duplicate MO msgid")
        result[key]=value
    return result


def encode(pairs):
    if any(not isinstance(k,bytes) or not isinstance(v,bytes) for k,v in pairs.items()):
        raise ValueError("MO pairs must be raw bytes")
    keys=sorted(pairs);count=len(keys)
    original=28;translated=28+8*count;cursor=28+16*count
    originals=[];translations=[];strings=bytearray()
    for key in keys:
        originals.append((len(key),cursor));strings+=key+b"\0";cursor+=len(key)+1
    for key in keys:
        value=pairs[key];translations.append((len(value),cursor));strings+=value+b"\0";cursor+=len(value)+1
    header=struct.pack("<7I",MAGIC,0,count,original,translated,0,0)
    return header+b"".join(struct.pack("<2I",*p) for p in originals+translations)+strings


def add_tone_rows(original,locale):
    if locale not in TONE_ROWS:raise ValueError("unsupported Tone locale")
    old=parse(original)
    if any(key in old for key in TONE_ROWS[locale]):raise ValueError("Tone msgid already exists")
    metadata=old.get(b"",b"").lower()
    charset=re.search(rb"charset\s*=\s*([^\s;]+)",metadata)
    if charset and charset[1] not in (b"utf-8",b"utf8"):
        raise ValueError("declared locale charset is not UTF-8")
    try:
        for key,value in old.items():key.decode("utf-8");value.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError("stock locale strings are not valid UTF-8") from error
    rebuilt=encode({**old,**TONE_ROWS[locale]});new=parse(rebuilt)
    if len(new)!=len(old)+5 or any(new[key]!=value for key,value in old.items()):
        raise ValueError("stock MO pair preservation failed")
    return rebuilt
