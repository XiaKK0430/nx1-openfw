"""Offline ext4 edits through libext2fs, preserving original inodes and xattrs."""
import ctypes
import hashlib
import json
import mmap
import os
from pathlib import Path
import struct
import subprocess
import zlib

from .snapshot import _native_lzo

HEADER=bytes.fromhex("894c5a4f000d0a1a0a10302060094002010300000d000000005702089b00000000001f200219")
STOCK_SHA="51e30ff124067484ab89f888af18a8b5f39c069c82ea275cf514ce71baf7cdee"
RAW_SHA="a3619a8d7dcacf7633a1112dfe8833bdaf9c8517f666052bf66c83e5ca2a231b"
RAW_BYTES=560189440
TARGETS=("/usr/apps/com.samsung.di-camera-app/bin/di-camera-app",
         "/usr/lib/libuser-spec.so","/usr/share/usr_share_locale.squash","/etc/version.info")
STOCK_DI_CAMERA_SERVICE_SHA="5f7824afd875a7073618401d3e157af1f909530be12f1db7dee179c2a79d7f5c"
STOCK_HIB_POST_SERVICE_SHA="9fc3e5aa13b282b63a68c45bb7277497b61195aac0a8c585dd9d189553cfe4f8"
STOCK_SYSTEMD_UNITS={
    "/usr/lib/systemd/system/di-camera-app.service":STOCK_DI_CAMERA_SERVICE_SHA,
    "/usr/lib/systemd/system/hib_post.service":STOCK_HIB_POST_SERVICE_SHA,
}
AF_WATCH_SERVICE_PATH="/usr/lib/systemd/system/nx1-af-watch.service"
AF_WATCH_WANTS_PATHS=(
    "/usr/lib/systemd/system/default.target.wants/nx1-af-watch.service",
    "/usr/lib/systemd/system/multi-user.target.wants/nx1-af-watch.service",
)
AF_WATCH_LINK_TARGET="../nx1-af-watch.service"
AF_WATCH_UNIT_BYTES=(
    b"[Unit]\n"
    b"Description=NX1 AF Live Telemetry Watcher\n"
    b"DefaultDependencies=no\n"
    b"After=local-fs.target deviced.service di-camera-app.service\n"
    b"\n"
    b"[Service]\n"
    b"Type=simple\n"
    b'ExecStart=/bin/sh -c "while :; do '
    b"if [ -f /opt/storage/sdcard/nx1-af-diag/ENABLE ] && [ -f /opt/storage/sdcard/nx1-af-diag/auto_start.sh ]; then "
    b"/bin/sh /opt/storage/sdcard/nx1-af-diag/auto_start.sh; "
    b"elif [ -f /mnt/mmc/nx1-af-diag/ENABLE ] && [ -f /mnt/mmc/nx1-af-diag/auto_start.sh ]; then "
    b"/bin/sh /mnt/mmc/nx1-af-diag/auto_start.sh; "
    b'fi; /bin/sleep 5; done"\n'
    b"Restart=always\n"
    b"RestartSec=5\n"
    b"KillMode=process\n"
    b"StandardInput=null\n"
    b"StandardOutput=null\n"
    b"StandardError=null\n"
)
AF_WATCH_UNIT_SHA=hashlib.sha256(AF_WATCH_UNIT_BYTES).hexdigest()


def validate_af_watch_unit(unit_bytes=AF_WATCH_UNIT_BYTES):
    if not isinstance(unit_bytes,(bytes,bytearray)) or len(unit_bytes)==0 or len(unit_bytes)>=4096:
        raise ValueError("invalid nx1-af-watch.service size")
    if b"\r" in unit_bytes or b"$" in unit_bytes or b"%" in unit_bytes or not unit_bytes.endswith(b"\n"):
        raise ValueError("invalid specifiers or line endings in nx1-af-watch.service")
    if b"Type=simple\n" not in unit_bytes or b"ExecStartPost" in unit_bytes:
        raise ValueError("nx1-af-watch.service must be standalone Type=simple without ExecStartPost")
    return bytes(unit_bytes)


def inline_xattr_smack64(meta):
    if len(meta)<256:raise ValueError("short ext4 inode buffer")
    extra_isize=struct.unpack_from("<H",meta,128)[0]
    base=128+extra_isize
    if base+8>len(meta):return None
    if struct.unpack_from("<I",meta,base)[0]!=0xea020000:return None
    pos=base+4;val_base=base+4
    while pos+16<=len(meta):
        name_len,name_idx,val_offs,val_blk,val_size,_=struct.unpack_from("<BBHIII",meta,pos)
        if name_len==0 and name_idx==0 and val_offs==0 and val_size==0:break
        name=meta[pos+16:pos+16+name_len]
        if name_idx==6 and name==b"SMACK64" and val_blk==0:
            return meta[val_base+val_offs:val_base+val_offs+val_size].decode("latin1")
        pos+=((16+name_len+3)&~3)
    return None


def inode_fields(meta):
    mode=struct.unpack_from("<H",meta,0)[0]
    uid=struct.unpack_from("<H",meta,2)[0]|(struct.unpack_from("<H",meta,120)[0]<<16)
    size=struct.unpack_from("<I",meta,4)[0]
    gid=struct.unpack_from("<H",meta,24)[0]|(struct.unpack_from("<H",meta,122)[0]<<16)
    blocks=struct.unpack_from("<I",meta,28)[0]
    extra_isize=struct.unpack_from("<H",meta,128)[0]
    fast_link=meta[40:40+size].decode("utf-8") if (mode&0o170000)==0o120000 and blocks==0 and size<=60 else None
    return dict(mode=mode,uid=uid,gid=gid,size=size,blocks=blocks,extra_isize=extra_isize,
                smack64=inline_xattr_smack64(meta),fast_link=fast_link)


def digest(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as f:
        for b in iter(lambda:f.read(1048576),b""):h.update(b)
    return h.hexdigest()


def records(data):
    if bytes(data[:38])!=HEADER:raise ValueError("unexpected rootfs LZOP header")
    at=38
    while True:
        if at+4>len(data):raise ValueError("missing rootfs terminator")
        n=struct.unpack_from(">I",data,at)[0]
        if not n:
            if at+4!=len(data):raise ValueError("trailing rootfs LZOP data")
            return
        if at+12>len(data):raise ValueError("truncated rootfs header")
        c,a=struct.unpack_from(">II",data,at+4)
        if not 0<c<=n<=262144 or at+12+c>len(data):raise ValueError("invalid rootfs record bounds")
        yield dict(offset=at,length=n,stored=c,adler=a,end=at+12+c)
        at+=12+c


def raw_record(data,row):
    packed=bytes(data[row["offset"]+12:row["end"]])
    raw=packed if row["stored"]==row["length"] else _native_lzo(packed,row["length"])
    if len(raw)!=row["length"] or zlib.adler32(raw)&0xffffffff!=row["adler"]:
        raise ValueError("rootfs decoded Adler/length mismatch")
    return raw


def decode(source,output,expected=None):
    h=hashlib.sha256();total=0;count=0
    with Path(source).open("rb") as f,mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as data,Path(output).open("xb") as out:
        for row in records(data):
            raw=raw_record(data,row);out.write(raw);h.update(raw);total+=len(raw);count+=1
        out.flush();os.fsync(out.fileno())
    if count!=2137 or total!=RAW_BYTES or expected and h.hexdigest()!=expected:
        raise ValueError("rootfs whole-stream identity mismatch")
    return dict(blocks=count,bytes=total,sha256=h.hexdigest())


class Ext4:
    def __init__(self,path,writable=False):
        self.lib=ctypes.CDLL("libext2fs.so.2");self.fs=ctypes.c_void_p()
        self.writable=writable
        for name,args in {
            "ext2fs_open":[ctypes.c_char_p,ctypes.c_int,ctypes.c_int,ctypes.c_uint,ctypes.c_void_p,ctypes.POINTER(ctypes.c_void_p)],
            "ext2fs_read_bitmaps":[ctypes.c_void_p],
            "ext2fs_namei":[ctypes.c_void_p,ctypes.c_uint,ctypes.c_uint,ctypes.c_char_p,ctypes.POINTER(ctypes.c_uint)],
            "ext2fs_read_inode_full":[ctypes.c_void_p,ctypes.c_uint,ctypes.c_void_p,ctypes.c_int],
            "ext2fs_file_open":[ctypes.c_void_p,ctypes.c_uint,ctypes.c_int,ctypes.POINTER(ctypes.c_void_p)],
            "ext2fs_file_read":[ctypes.c_void_p,ctypes.c_void_p,ctypes.c_uint,ctypes.POINTER(ctypes.c_uint)],
            "ext2fs_file_write":[ctypes.c_void_p,ctypes.c_void_p,ctypes.c_uint,ctypes.POINTER(ctypes.c_uint)],
            "ext2fs_file_set_size2":[ctypes.c_void_p,ctypes.c_uint64],
            "ext2fs_file_close":[ctypes.c_void_p],
            "ext2fs_close":[ctypes.c_void_p],
        }.items():
            fn=getattr(self.lib,name);fn.argtypes=args;fn.restype=ctypes.c_long
        io=ctypes.c_void_p.in_dll(self.lib,"unix_io_manager")
        self.check(self.lib.ext2fs_open(os.fsencode(path),1 if writable else 0,0,0,io,ctypes.byref(self.fs)))
        if writable:self.check(self.lib.ext2fs_read_bitmaps(self.fs))

    @staticmethod
    def check(code):
        if code:raise ValueError("libext2fs error "+str(code))

    def inode(self,path):
        ino=ctypes.c_uint();self.check(self.lib.ext2fs_namei(self.fs,2,2,path.encode(),ctypes.byref(ino)))
        data=ctypes.create_string_buffer(256)
        self.check(self.lib.ext2fs_read_inode_full(self.fs,ino.value,data,256))
        return ino.value,data.raw

    def read(self,path):
        ino,meta=self.inode(path);size=struct.unpack_from("<I",meta,4)[0]
        handle=ctypes.c_void_p();self.check(self.lib.ext2fs_file_open(self.fs,ino,0,ctypes.byref(handle)))
        try:
            buffer=ctypes.create_string_buffer(size);got=ctypes.c_uint()
            self.check(self.lib.ext2fs_file_read(handle,buffer,size,ctypes.byref(got)))
            if got.value!=size:raise ValueError("short ext4 read")
            return buffer.raw
        finally:self.check(self.lib.ext2fs_file_close(handle))

    def write(self,path,data):
        if not self.writable:raise ValueError("read-only ext4")
        ino,_=self.inode(path);handle=ctypes.c_void_p()
        self.check(self.lib.ext2fs_file_open(self.fs,ino,1,ctypes.byref(handle)))
        try:
            written=ctypes.c_uint();buffer=ctypes.create_string_buffer(data)
            self.check(self.lib.ext2fs_file_write(handle,buffer,len(data),ctypes.byref(written)))
            if written.value!=len(data):raise ValueError("short ext4 write")
            self.check(self.lib.ext2fs_file_set_size2(handle,len(data)))
        finally:self.check(self.lib.ext2fs_file_close(handle))

    def close(self):
        if self.fs:self.check(self.lib.ext2fs_close(self.fs));self.fs=None


def inode_metadata(meta):
    # Exclude only size, sector count and extent/block mapping.
    return (meta[:4]+meta[8:28]+meta[32:40]+meta[100:108]+meta[112:]).hex()


def fsck(path,log,repair=False):
    run=subprocess.run(["e2fsck","-fy" if repair else "-fn",str(path)],capture_output=True,text=True)
    text=run.stdout+run.stderr;Path(log).write_text(text)
    return dict(exit_code=run.returncode,output=text,repair=repair,
                log_sha256=hashlib.sha256(text.encode()).hexdigest())


def install_af_watch_service(raw,output_dir):
    unit_bytes=validate_af_watch_unit(AF_WATCH_UNIT_BYTES)
    staged_unit=Path(output_dir)/"nx1-af-watch.service"
    staged_unit.write_bytes(unit_bytes)
    ts="20160404142222"
    script="\n".join([
        "cd /usr/lib/systemd/system",
        f"write {staged_unit} nx1-af-watch.service",
        "set_inode_field nx1-af-watch.service mode 0100644",
        "set_inode_field nx1-af-watch.service uid 0",
        "set_inode_field nx1-af-watch.service gid 0",
        "set_inode_field nx1-af-watch.service extra_isize 28",
        f"set_inode_field nx1-af-watch.service ctime {ts}",
        f"set_inode_field nx1-af-watch.service mtime {ts}",
        f"set_inode_field nx1-af-watch.service atime {ts}",
        f"set_inode_field nx1-af-watch.service crtime {ts}",
        "ea_set nx1-af-watch.service security.SMACK64 _",
        f"set_inode_field . ctime {ts}",
        f"set_inode_field . mtime {ts}",
        f"set_inode_field . atime {ts}",
        "cd /usr/lib/systemd/system/default.target.wants",
        f"symlink nx1-af-watch.service {AF_WATCH_LINK_TARGET}",
        "set_inode_field nx1-af-watch.service uid 0",
        "set_inode_field nx1-af-watch.service gid 0",
        "set_inode_field nx1-af-watch.service extra_isize 28",
        f"set_inode_field nx1-af-watch.service ctime {ts}",
        f"set_inode_field nx1-af-watch.service mtime {ts}",
        f"set_inode_field nx1-af-watch.service atime {ts}",
        f"set_inode_field nx1-af-watch.service crtime {ts}",
        "ea_set nx1-af-watch.service security.SMACK64 _",
        f"set_inode_field . ctime {ts}",
        f"set_inode_field . mtime {ts}",
        f"set_inode_field . atime {ts}",
        "cd /usr/lib/systemd/system/multi-user.target.wants",
        f"symlink nx1-af-watch.service {AF_WATCH_LINK_TARGET}",
        "set_inode_field nx1-af-watch.service uid 0",
        "set_inode_field nx1-af-watch.service gid 0",
        "set_inode_field nx1-af-watch.service extra_isize 28",
        f"set_inode_field nx1-af-watch.service ctime {ts}",
        f"set_inode_field nx1-af-watch.service mtime {ts}",
        f"set_inode_field nx1-af-watch.service atime {ts}",
        f"set_inode_field nx1-af-watch.service crtime {ts}",
        "ea_set nx1-af-watch.service security.SMACK64 _",
        f"set_inode_field . ctime {ts}",
        f"set_inode_field . mtime {ts}",
        f"set_inode_field . atime {ts}",
        "",
    ])
    env=dict(os.environ,TZ="UTC")
    run=subprocess.run(["debugfs","-w",str(raw)],input=script,env=env,capture_output=True,text=True)
    if run.returncode!=0 or "error" in (run.stdout+run.stderr).lower():
        raise ValueError("debugfs nx1-af-watch.service install failed: "+run.stdout+run.stderr)


def debugfs_smack64(raw,path):
    run=subprocess.run(["debugfs","-R",f"ea_get {path} security.SMACK64",str(raw)],
                       capture_output=True,text=True)
    if run.returncode!=0:
        raise ValueError("debugfs ea_get failed for "+path+": "+run.stdout+run.stderr)
    return run.stdout


def stage(source,output_dir,replacements):
    if os.name=="nt":raise ValueError("ext4 editing runs only in the project WSL workspace")
    source,output_dir=Path(source),Path(output_dir)
    if source.stat().st_size!=295228727 or digest(source)!=STOCK_SHA:raise ValueError("wrong factory rootfs carrier")
    output_dir.mkdir(parents=True,exist_ok=False)
    raw=output_dir/"rootfs.img";decoded=decode(source,raw,RAW_SHA)
    baseline=fsck(raw,output_dir/"stock-e2fsck.log")
    if baseline["exit_code"]!=0:raise ValueError("factory filesystem baseline needs separate repair review: "+baseline["output"])
    before_sb=raw.open("rb")
    with before_sb as f:f.seek(1024);superblock=f.read(1024)
    fs=Ext4(raw,True);originals={};stock_units={};targets={}
    try:
        for path in TARGETS:
            ino,meta=fs.inode(path);old=fs.read(path)
            originals[path]=(ino,meta,old)
        for path,expected_sha in STOCK_SYSTEMD_UNITS.items():
            ino,meta=fs.inode(path);old=fs.read(path)
            if hashlib.sha256(old).hexdigest()!=expected_sha:
                raise ValueError("unexpected factory systemd unit: "+path)
            stock_units[path]=(ino,meta,old)
        _,di_want_meta=fs.inode("/usr/lib/systemd/system/default.target.wants/di-camera-app.service")
        if inode_fields(di_want_meta)["fast_link"]!="../di-camera-app.service":
            raise ValueError("unexpected di-camera-app.service target wants link")
        version=originals[TARGETS[3]][2]
        if version.splitlines()[0]!=b"1.41":raise ValueError("unexpected rootfs version")
        new_version=b"1.42"+version[4:]
        generated={TARGETS[3]:new_version}
        for path in TARGETS:
            data=generated[path] if path in generated else Path(replacements[path]).read_bytes()
            ino,meta,old=originals[path];fs.write(path,data)
            targets[path]=dict(inode=ino,old_sha256=hashlib.sha256(old).hexdigest(),
                               new_sha256=hashlib.sha256(data).hexdigest(),new_bytes=len(data))
    finally:fs.close()
    install_af_watch_service(raw,output_dir)
    before_finalize=fsck(raw,output_dir/"edited-before-finalize-e2fsck.log")
    if before_finalize["exit_code"]!=0 or "warning" in before_finalize["output"].lower() or \
       "error" in before_finalize["output"].lower():
        raise ValueError("edited filesystem needs structural repair; refusing automatic repair: "+before_finalize["output"])
    finalize=fsck(raw,output_dir/"finalize-e2fsck.log",repair=True)
    if finalize["exit_code"] not in (0,1):raise ValueError("candidate finalize failed: "+finalize["output"])
    checked=fsck(raw,output_dir/"candidate-e2fsck.log")
    if checked["exit_code"]!=0 or "warning" in checked["output"].lower() or "error" in checked["output"].lower():
        raise ValueError("candidate e2fsck failed: "+checked["output"])
    fs=Ext4(raw);stock_systemd_report={};af_watch_report={}
    try:
        for path in TARGETS:
            ino,meta=fs.inode(path);oldino,oldmeta,_=originals[path]
            if ino!=oldino or inode_metadata(meta)!=inode_metadata(oldmeta):
                raise ValueError("target inode/security metadata changed: "+path)
            if hashlib.sha256(fs.read(path)).hexdigest()!=targets[path]["new_sha256"]:
                raise ValueError("candidate file readback mismatch: "+path)
            targets[path]["preserved_metadata_hex"]=inode_metadata(meta)
        for path,(oldino,oldmeta,oldbytes) in stock_units.items():
            ino,meta=fs.inode(path);cur=fs.read(path)
            if ino!=oldino or meta!=oldmeta or cur!=oldbytes:
                raise ValueError("factory systemd unit was modified: "+path)
            info=inode_fields(meta)
            stock_systemd_report[path]=dict(inode=ino,sha256=hashlib.sha256(cur).hexdigest(),
                                            bytes=len(cur),mode=info["mode"],uid=info["uid"],
                                            gid=info["gid"],smack64=info["smack64"],bit_identical=True)
        w_ino,w_meta=fs.inode(AF_WATCH_SERVICE_PATH)
        w_bytes=fs.read(AF_WATCH_SERVICE_PATH)
        w_info=inode_fields(w_meta)
        w_ea=debugfs_smack64(raw,AF_WATCH_SERVICE_PATH)
        if w_bytes!=AF_WATCH_UNIT_BYTES or hashlib.sha256(w_bytes).hexdigest()!=AF_WATCH_UNIT_SHA:
            raise ValueError("nx1-af-watch.service content readback mismatch")
        if w_info["mode"]!=0o100644 or w_info["uid"]!=0 or w_info["gid"]!=0 or \
           w_info["smack64"]!="_" or '="_"' not in w_ea.replace(" ",""):
            raise ValueError("nx1-af-watch.service mode/owner/SMACK mismatch")
        wants_report={}
        for wpath in AF_WATCH_WANTS_PATHS:
            s_ino,s_meta=fs.inode(wpath)
            s_info=inode_fields(s_meta)
            s_ea=debugfs_smack64(raw,wpath)
            if s_info["mode"]!=0o120777 or s_info["uid"]!=0 or s_info["gid"]!=0 or \
               s_info["smack64"]!="_" or s_info["fast_link"]!=AF_WATCH_LINK_TARGET or \
               '="_"' not in s_ea.replace(" ",""):
                raise ValueError("nx1-af-watch.service wants symlink mismatch: "+wpath)
            wants_report[wpath]=dict(inode=s_ino,mode=s_info["mode"],uid=s_info["uid"],gid=s_info["gid"],
                                     smack64=s_info["smack64"],target=s_info["fast_link"])
        af_watch_report=dict(path=AF_WATCH_SERVICE_PATH,inode=w_ino,sha256=AF_WATCH_UNIT_SHA,
                             bytes=len(w_bytes),mode=w_info["mode"],uid=w_info["uid"],gid=w_info["gid"],
                             extra_isize=w_info["extra_isize"],smack64=w_info["smack64"],
                             wants_symlinks=wants_report)
    finally:fs.close()
    with raw.open("rb") as f:f.seek(1024);new_sb=f.read(1024)
    for a,b in [(4,8),(20,44),(76,78),(88,90),(92,120),(120,136)]:
        if superblock[a:b]!=new_sb[a:b]:raise ValueError("ext4 UUID/geometry/features changed")
    if not struct.unpack_from("<H",new_sb,58)[0]&1:
        raise ValueError("finalized filesystem is not marked clean by e2fsck")
    packed=output_dir/"07_p07.REVIEW.bin";changed=[];raw_at=0;count=0
    with source.open("rb") as f,mmap.mmap(f.fileno(),0,access=mmap.ACCESS_READ) as data,raw.open("rb") as image,packed.open("xb") as out:
        out.write(HEADER)
        for count,row in enumerate(records(data),1):
            old=raw_record(data,row);new=image.read(row["length"])
            if len(new)!=len(old):raise ValueError("short candidate raw image")
            if new==old:out.write(data[row["offset"]:row["end"]])
            else:
                out.write(struct.pack(">III",len(new),len(new),zlib.adler32(new)&0xffffffff));out.write(new)
                changed.append(dict(index=count-1,raw_offset=raw_at,bytes=len(new)))
            raw_at+=len(new)
        out.write(bytes(4));out.flush();os.fsync(out.fileno())
    verified=output_dir/"rootfs-independent-readback.img";readback=decode(packed,verified,digest(raw))
    if readback["sha256"]!=digest(raw):raise ValueError("repacked whole-image mismatch")
    verified.unlink()
    with source.open("rb") as a,packed.open("rb") as b, \
         mmap.mmap(a.fileno(),0,access=mmap.ACCESS_READ) as old_data, \
         mmap.mmap(b.fileno(),0,access=mmap.ACCESS_READ) as new_data:
        old_rows,new_rows=list(records(old_data)),list(records(new_data))
        changed_indices={entry["index"] for entry in changed}
        if len(old_rows)!=len(new_rows):raise ValueError("repacked record count changed")
        for index,(old,new) in enumerate(zip(old_rows,new_rows)):
            if old["length"]!=new["length"]:raise ValueError("raw frame boundaries changed")
            if index not in changed_indices and \
               old_data[old["offset"]:old["end"]]!=new_data[new["offset"]:new["end"]]:
                raise ValueError("unchanged compressed record was altered")
    report=dict(status="PASS",blocks=count,raw_bytes=decoded["bytes"],stock_raw_sha256=RAW_SHA,
                raw_sha256=digest(raw),packed_sha256=digest(packed),packed_bytes=packed.stat().st_size,
                output=str(packed),raw_output=str(raw),baseline_fsck=baseline,
                edited_before_finalize_fsck=before_finalize,finalize_fsck=finalize,
                candidate_fsck=checked,metadata_preserved=True,targets=targets,
                stock_systemd_units=stock_systemd_report,af_watch_unit=af_watch_report,
                changed_records=changed,
                all_output_adlers_verified=True,unchanged_records_bit_identical=True,
                version_file_original_bytes=len(version),version_file_new_bytes=len(new_version),
                version_first_line="1.42",camera_qualified=False)
    (output_dir/"rootfs-report.json").write_text(json.dumps(report,indent=2)+"\n")
    root=Path(__file__).resolve().parents[1]
    (root/"build/latest-rootfs.json").write_text(json.dumps(report,indent=2)+"\n")
    return report
