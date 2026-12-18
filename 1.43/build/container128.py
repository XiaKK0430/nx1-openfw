"""Build an r121 delta in two pre-existing uncompressed ext4 records."""
import hashlib
import os
from pathlib import Path
import struct
import tempfile
import zlib

from build128 import BUILD, HERE, ORIGINAL, SONAME, derive, digest, need, read
from exfat128 import MODULE, OLD_MODULE, derive_exfat
from container127 import BASE, CRC, LEGACY, LENGTH, P7, POSITION, RTOS, SOURCE, rootfs, slp

LIBRARY = '00f35c6794e4dd240366e72ef8114e1c5968ace215ddf46926b8093256fd104f'
EXFAT = 'a69aa68ad901c217dc107dd32bd982903d011631fd5626730779041af5b2ee82'


def payloads():
    changes = []
    for name,manifest,old,new,generate,code,delta in (
        (SONAME,'library.json',ORIGINAL,LIBRARY,derive,'nx1_burst_qd2.c','source.diff'),
        (MODULE,'exfat.json',OLD_MODULE,EXFAT,derive_exfat,'nx1_exfat_fast.c','exfat.diff')):
        report = read(HERE/manifest)
        need(report['sha256']==new and report['old']==old and report['tests'] and
             all(digest(HERE/key)==value for key,value in report['inputs'].items()),manifest)
        need(generate()==((BUILD/code).read_bytes(),(BUILD/delta).read_bytes()),'derived source drift')
        before,after = (LEGACY/name).read_bytes(),(BUILD/name).read_bytes()
        need(hashlib.sha256(before).hexdigest()==old and hashlib.sha256(after).hexdigest()==new,'payload hash')
        changes.append((before,after))
    return changes


def save(path):
    (old_lib,library),(old_ko,module) = payloads()
    need(len(old_lib)==len(library)==38176 and len(old_ko)==19212 and len(module)==19348,'payload lengths')
    info = slp.inspect(SOURCE)
    entries = info['entries']
    need(info['sha256']==BASE and info['version']=='1.43' and len(entries)==10 and entries[5]['sha256']==RTOS
         and entries[6]['offset']==P7 and entries[6]['size']==LENGTH,'reference image')
    data = bytearray(SOURCE.read_bytes())
    need(hashlib.sha256(data).hexdigest()==BASE,'source changed')
    partition = memoryview(data)[P7:P7+LENGTH]
    records = list(rootfs.records(partition))
    need(len(records)==2137,'record count')
    spans = []

    def replace(offset,before,after):
        need(len(before)==len(after) and data[offset:offset+len(before)]==before and before!=after,'changed preimage')
        spans.append(dict(offset=offset,length=len(before),changed=sum(left!=right for left,right in zip(before,after))))
        data[offset:offset+len(after)] = after

    def edit_record(index,expected,updates):
        row = records[index]
        need(row['offset']==expected and row['length']==row['stored']==262144 and
             sum(item['length'] for item in records[:index])==index*262144,'record layout')
        rootfs.raw_record(partition,row)
        body = expected+12
        for relative,before,after in updates:
            need(0<=relative and relative+len(after)<=row['length'],'out of record')
            replace(P7+body+relative,before,after)
        checksum = zlib.adler32(partition[body:row['end']])
        replace(P7+expected+8,struct.pack('>I',row['adler']),struct.pack('>I',checksum))
        rootfs.raw_record(partition,dict(row,adler=checksum))

    inode = 334848-262144
    inode_meta = partition[262194+12+inode:262194+12+inode+256]
    fields = rootfs.inode_fields(bytes(inode_meta))
    need(fields['mode']==0o100644 and fields['blocks']==40 and fields['size']==len(old_ko) and
         fields['smack64']=='_' and fields['uid']==fields['gid']==0,'module inode')
    edit_record(1,262194,[(inode+4,struct.pack('<I',len(old_ko)),struct.pack('<I',len(module)))])
    edit_record(41,2754835,[(POSITION-2754835-12,old_lib,library),
                            (10883072-41*262144,old_ko.ljust(len(module),b'\0'),module)])
    crc = slp.crc32_comp(partition)
    replace(CRC,struct.pack('<I',entries[6]['crc32']),struct.pack('<I',crc))
    entries[6].update(crc32=crc,sha256=hashlib.sha256(partition).hexdigest())
    expected = hashlib.sha256(data).hexdigest()
    with path.open('xb') as stream:
        need(stream.write(data)==len(data),'short package write')
        stream.flush()
        os.fsync(stream.fileno())
    del inode_meta,partition,data
    actual = slp.inspect(path)
    need(actual['sha256']==expected and actual['entries']==entries and actual['version']=='1.43','package readback')
    return dict(sha256=expected,bytes=path.stat().st_size,spans=sorted(spans,key=lambda row:row['offset']),
                entry_crc=hex(crc),entry_sha256=entries[6]['sha256'],unchanged_entries=[1,2,3,4,5,6,8,9,10])


if __name__=='__main__':
    with tempfile.TemporaryDirectory(dir=BUILD) as folder:
        print(save(Path(folder)/'trial.bin'))