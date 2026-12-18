"""WSL: decode both packages and independently prove the two-file ext4 delta."""
import json
import os
import mmap
from pathlib import Path
import shutil
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/'r127'))
from audit127 import BASE, DRIVER, SOURCE, TARGET, decode, readpkg, rootfs, sha

EXPECTED = '96cc96f16cbf64f7b7fce2e46e897ca464e4c2a6c2c3cfe0296e1e033aa623e5'
EXFAT = '/lib/modules/3.5.0/nx1_exfat_fast.ko'
LEGACY = Path(os.environ.get('NX1_R117_DIR', './r117-build'))


def audit(package):
    if not __debug__:
        raise RuntimeError('assertions required')
    before,after = readpkg(SOURCE),readpkg(package)
    assert before['sha256']==BASE and after['sha256']==EXPECTED
    assert before['version']==after['version']=='1.43' and before['bytes']==after['bytes']==412321160
    assert len(before['entries'])==10 and [new['id'] for old,new in zip(before['entries'],after['entries'],strict=True)
                                         if old!=new]==[7]
    assert shutil.disk_usage('/dev/shm').free>2400000000
    with tempfile.TemporaryDirectory(dir='/dev/shm',prefix='nx1-audit128-') as temp:
        images = []
        for version,source,binaries in [('r121',SOURCE,LEGACY),('r128',package,HERE/'build')]:
            folder = Path(temp)/version
            folder.mkdir()
            writer = (binaries/Path(TARGET).name).read_bytes()
            info,tree,locale,raw = decode(source,folder,writer)
            module = (binaries/Path(EXFAT).name).read_bytes()
            fs = rootfs.Ext4(raw)
            try:
                inode,meta = fs.inode(EXFAT)
                assert fs.read(EXFAT)==module and inode==45
                assert fs.read(DRIVER)==(LEGACY/Path(DRIVER).name).read_bytes()
            finally:
                fs.close()
            assert rootfs.inode_fields(meta)['blocks']==40
            info.update(module_sha256=sha(module),module_inode=inode,module_bytes=len(module))
            images.append((info,tree,locale,raw,(writer,module,meta)))
        (left,prior,old_locale,raw,original),(right,current,locale,updated,changed) = images
        assert left['inode']==right['inode'] and left['inode_sha256']==right['inode_sha256']
        assert original[2][:4]+original[2][8:]==changed[2][:4]+changed[2][8:]
        assert old_locale==locale and prior.keys()==current.keys()
        assert {name for name in prior if prior[name]!=current[name]}=={TARGET,EXFAT}
        for name,content,mode in [(TARGET,changed[0],0o100755),(EXFAT,changed[1],0o100644)]:
            assert prior[name]|dict(size=len(content),sha256=sha(content))==current[name]
            assert current[name]['mode']==mode and current[name]['smack64']=='_'
            assert current[name]['uid']==current[name]['gid']==0
        offsets = []
        with updated.open('rb') as stream,mmap.mmap(stream.fileno(),0,access=mmap.ACCESS_COPY) as view:
            for old,new in zip(original,changed,strict=True):
                offset = view.find(new)
                assert offset>=0 and view.find(new,offset+1)==-1 and len(old)<=len(new)
                offsets.append(offset)
                view[offset:offset+len(new)] = old.ljust(len(new),b'\0')
            assert sha(view)==left['sha256']==rootfs.digest(raw)
    return dict(base=BASE,sha256=EXPECTED,rootfs=[left,right],raw_offsets=offsets,restored=True,paths=len(current),
                changed={name:current[name] for name in (TARGET,EXFAT)},driver=current[DRIVER]['sha256'],
                locales=len(locale),entries=after['entries'])


if __name__=='__main__':
    print(json.dumps(audit(Path(sys.argv[1]).resolve(strict=True))))