"""Metadata-preserving SquashFS locale rebuild using the portable pseudo format."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import struct
import subprocess
from . import mo

MARKER=b"#\n# START OF DATA - DO NOT MODIFY\n#\n"
TARGETS={locale:f"{locale}/LC_MESSAGES/di-camera-app.mo" for locale in ("en","zh_CN")}


def _run(arguments):
    env=dict(os.environ);env.pop("SOURCE_DATE_EPOCH",None)
    result=subprocess.run(arguments,env=env,capture_output=True,check=True)
    return result.stdout


def _pseudo(path):
    data=Path(path).read_bytes();at=data.find(MARKER)
    if at<0 or at>4000000:raise ValueError("unrecognized SquashFS pseudo format")
    header=data[:at];payload=memoryview(data)[at+len(MARKER):]
    entries={};attrs={}
    for raw in header.splitlines():
        if not raw:continue
        fields=raw.decode("utf-8").split()
        if len(fields)<3:raise ValueError("bad pseudo record")
        name,kind=fields[:2]
        if kind=="x":
            attrs.setdefault(name,[]).append(raw.split(b" x ",1)[1].hex());continue
        if name in entries:raise ValueError("duplicate pseudo inode")
        if kind=="R":
            if len(fields)!=9:raise ValueError("unsupported pseudo R record")
            length,offset,sparse=map(int,fields[6:9])
            if sparse!=0 or offset<0 or offset+length>len(payload):
                raise ValueError("sparse/out-of-bounds pseudo payload")
            entries[name]=dict(kind="file",metadata=fields[2:6],bytes=length,
                               sha256=hashlib.sha256(payload[offset:offset+length]).hexdigest())
        elif kind in ("D","S","I","B","C"):
            entries[name]=dict(kind=kind,metadata=fields[2:])
        else:
            raise ValueError("unsupported pseudo inode type: "+kind)
    return data,header,entries,attrs


def rebuild(source,output_dir):
    if os.name=="nt":raise ValueError("SquashFS rebuild must run under Ubuntu-24.04")
    source,output_dir=Path(source),Path(output_dir)
    output_dir.mkdir(parents=True,exist_ok=False)
    superblock=source.open("rb")
    with superblock:
        header=superblock.read(96)
    if header[:4]!=b"hsqs" or struct.unpack_from("<H",header,0x14)[0]!=3:
        raise ValueError("expected stock LZO SquashFS")
    created,block=struct.unpack_from("<2I",header,8)
    if block!=131072 or struct.unpack_from("<2H",header,0x1c)!=(4,0):
        raise ValueError("unexpected stock locale filesystem geometry")
    original=output_dir/"stock.pseudo"
    _run(["unsquashfs","-no-progress","-pf",str(original),str(source)])
    data,pseudo,entries,attrs=_pseudo(original)
    catalogs={};replacements={}
    for locale,name in TARGETS.items():
        raw=_run(["unsquashfs","-cat",str(source),name])
        old=mo.parse(raw)
        if len(old)!=3232:raise ValueError("wrong stock gettext entry count")
        rebuilt=mo.add_tone_rows(raw,locale);new=mo.parse(rebuilt)
        destination=output_dir/(locale+".di-camera-app.mo")
        with destination.open("xb") as stream:stream.write(rebuilt)
        replacements[name]=destination
        catalogs[locale]=dict(stock_entries=len(old),new_entries=len(new),
                              all_old_pairs_identical=all(new[k]==v for k,v in old.items()),
                              sha256=hashlib.sha256(rebuilt).hexdigest())
    patched=[];changed=[]
    for raw in pseudo.splitlines():
        fields=raw.decode("utf-8").split()
        if fields and fields[0] in replacements and fields[1]=="R":
            # F retains timestamp/mode/uid/gid; xattr records remain unchanged.
            raw=(" ".join([fields[0],"F",*fields[2:6],"cat",
                           shlex.quote(str(replacements[fields[0]]))])).encode()
            changed.append(fields[0])
        patched.append(raw)
    if sorted(changed)!=sorted(TARGETS.values()):raise ValueError("locale replacement records missing")
    modified=output_dir/"patched.pseudo"
    at=data.find(MARKER)
    with modified.open("xb") as stream:
        stream.write(b"\n".join(patched)+b"\n"+MARKER);stream.write(data[at+len(MARKER):])
    empty=output_dir/"empty";empty.mkdir()
    result=output_dir/"usr_share_locale.review.squash"
    root_time,root_mode,root_uid,root_gid=entries["/"]["metadata"]
    _run(["mksquashfs",str(empty),str(result),"-pf",str(modified),"-noappend","-no-progress",
          "-processors","1","-comp","lzo","-b",str(block),"-mkfs-time",str(created),
          "-root-time",root_time,"-root-mode",root_mode,"-root-uid",root_uid,"-root-gid",root_gid])
    verification=output_dir/"rebuilt.pseudo"
    _run(["unsquashfs","-no-progress","-pf",str(verification),str(result)])
    _,_,new_entries,new_attrs=_pseudo(verification)
    if set(entries)!=set(new_entries) or attrs!=new_attrs:
        raise ValueError("locale inode/xattr inventory changed")
    for name,old in entries.items():
        new=new_entries[name]
        if old["metadata"]!=new["metadata"] or old["kind"]!=new["kind"]:
            raise ValueError("locale inode metadata changed: "+name)
        if name not in replacements and old!=new:
            raise ValueError("non-target locale data changed: "+name)
    for locale,name in TARGETS.items():
        actual=_run(["unsquashfs","-cat",str(result),name])
        if actual!=replacements[name].read_bytes():raise ValueError("rebuilt catalog readback mismatch")
    (output_dir/"stock-inventory.json").write_text(json.dumps(
        dict(entries=entries,xattrs=attrs),indent=2,sort_keys=True)+"\n")
    (output_dir/"rebuilt-inventory.json").write_text(json.dumps(
        dict(entries=new_entries,xattrs=new_attrs),indent=2,sort_keys=True)+"\n")
    return dict(status="PASS",output=str(result),sha256=hashlib.sha256(result.read_bytes()).hexdigest(),
                inode_count=len(entries),preserved_other_files=True,metadata_preserved=True,
                xattrs_preserved=True,catalogs=catalogs,compression="lzo",block_size=block,
                stock_creation_time=created,flashable=False)
