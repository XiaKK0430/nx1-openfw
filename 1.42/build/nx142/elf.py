"""ELF32 load mapping and bounded inventory, not invented native menu handlers."""
import struct
import hashlib
from .patches import Patch,apply,verify


class Elf32:
    def __init__(self,data):
        if len(data)<52 or data[:6]!=b"\x7fELF\x01\x01" or struct.unpack_from("<H",data,18)[0]!=40:
            raise ValueError("expected little-endian ARM ELF32")
        self.data=data;self.loads=[]
        offset=struct.unpack_from("<I",data,28)[0]
        stride,count=struct.unpack_from("<HH",data,42)
        if stride<32 or offset+stride*count>len(data):raise ValueError("bad ELF program headers")
        for i in range(count):
            values=struct.unpack_from("<8I",data,offset+i*stride)
            kind,file,va,pa,filesz,memsz,flags,align=values
            if kind!=1:continue
            if filesz>memsz or file+filesz>len(data):raise ValueError("load segment out of bounds")
            if align and (align&(align-1) or file%align!=va%align):raise ValueError("bad load alignment")
            self.loads.append(dict(header=offset+i*stride,offset=file,va=va,
                                   filesz=filesz,memsz=memsz,flags=flags,align=align))

    def va_to_file(self,va,size=4):
        matches=[s["offset"]+va-s["va"] for s in self.loads
                 if s["va"]<=va and va+size<=s["va"]+s["filesz"]]
        if len(matches)!=1:raise ValueError("VA is not uniquely file-backed (possibly BSS)")
        return matches[0]

    def memory_segment(self,va,size):
        matches=[s for s in self.loads if s["va"]<=va and va+size<=s["va"]+s["memsz"]]
        if len(matches)!=1:raise ValueError("memory range is not uniquely mapped")
        return matches[0]


def inventory(app,library):
    a,l=Elf32(app),Elf32(library)
    counts=[0x51fe5c,0x52051c,0x5205ac,0x52063c]
    pointers=[x+4 for x in counts]
    if any(struct.unpack_from("<I",app,a.va_to_file(x))[0]!=16 for x in counts):
        raise ValueError("Movie descriptor count is not stock16")
    if any(struct.unpack_from("<I",app,a.va_to_file(x))[0]!=0x601e4c for x in pointers):
        raise ValueError("Movie descriptor pointer differs")
    list_segment=a.memory_segment(0x601e4c,576)
    rw=max((s for s in a.loads if s["flags"]&2),key=lambda s:s["va"]+s["memsz"])
    lrw=max((s for s in l.loads if s["flags"]&2),key=lambda s:s["va"]+s["memsz"])
    end=rw["va"]+rw["memsz"];lend=lrw["va"]+lrw["memsz"]
    if end!=0x65bde0 or lend!=0x3cca8:raise ValueError("unexpected proposed BSS allocation boundary")
    cave=app[0x4c9464:0x4ca000]
    if len(cave)!=2972 or any(cave):raise ValueError("audited RX padding is not empty")
    locations=[];start=0;needle=struct.pack("<I",0x601e4c)
    while True:
        at=app.find(needle,start)
        if at<0:break
        if not at&3:locations.append(at)
        start=at+1
    return dict(movie_list_va=0x601e4c,stock_rows=16,stock_bytes=576,
                following_object_va=0x60208c,relocation_required=True,list_segment=list_segment,
                proposed_list_va=end,proposed_list_end=end+17*36,
                private_tone_bss_rva=lend,private_tone_bytes=4,rx_cave_zero_bytes=len(cave),
                descriptor_count_vas=counts,descriptor_pointer_vas=pointers,
                direct_pointer_file_occurrences=locations,
                all_gui_consumers_verified=False,semantic_xrefs_complete=False,
                app_loads=a.loads,user_spec_loads=l.loads,flashable=False)


def reserve_private_tone(original):
    if hashlib.sha256(original).hexdigest()!="240742b2343590f4941a7f82e8ab18fc175f6f9cdcc1fe983f389129acc7dec5":
        raise ValueError("private BSS reservation requires exact stock libuser-spec")
    elf=Elf32(original)
    rw=[s for s in elf.loads if s["flags"]&2]
    if len(rw)!=1 or rw[0]["header"]+20!=0x88 or rw[0]["memsz"]!=0x43c4 or rw[0]["va"]!=0x388e4:
        raise ValueError("unexpected UserSpec RW load layout")
    shoff=struct.unpack_from("<I",original,32)[0]
    stride,count,names_index=struct.unpack_from("<3H",original,46)
    if stride!=40 or shoff+stride*count>len(original) or names_index>=count:
        raise ValueError("invalid ELF section headers")
    sections=[struct.unpack_from("<10I",original,shoff+i*stride) for i in range(count)]
    names=sections[names_index]
    def string(section,offset):
        begin=section[4]+offset;end=original.find(b"\0",begin,section[4]+section[5])
        if offset>=section[5] or end<0:raise ValueError("invalid ELF string")
        return original[begin:end].decode("ascii")
    patches=[Patch(0x88,struct.pack("<I",0x43c4),struct.pack("<I",0x43c8),"private Tone RW memsz +4")]
    bss=False;ends=set()
    expected_ends={"__end__","__bss_end__","_bss_end__","_end"}
    for i,section in enumerate(sections):
        name=string(names,section[0])
        if name==".bss":
            if section[1]!=8 or section[3]!=0x38c3c or section[5]!=0x406c:
                raise ValueError("unexpected UserSpec BSS section")
            patches.append(Patch(shoff+i*stride+20,struct.pack("<I",0x406c),
                                 struct.pack("<I",0x4070),"private Tone .bss size +4"));bss=True
        if section[1] not in (2,11):continue
        if section[9]!=16 or section[6]>=count or section[4]+section[5]>len(original):
            raise ValueError("invalid ELF symbol table")
        strings=sections[section[6]]
        for at in range(section[4],section[4]+section[5],16):
            symbol,value,_,_,_,_=struct.unpack_from("<IIIBBH",original,at)
            label=string(strings,symbol)
            if label in expected_ends:
                if value!=0x3cca8:raise ValueError("unexpected UserSpec end symbol")
                patches.append(Patch(at+4,struct.pack("<I",value),struct.pack("<I",0x3ccac),
                                     "private Tone end symbol "+label));ends.add(label)
    if not bss or ends!=expected_ends:raise ValueError("missing BSS/end metadata")
    result=apply(original,patches);proof=verify(original,result,patches)
    proof.update(old_bss_end=0x3cca8,new_bss_end=0x3ccac,bss_section_size=0x4070,
                 private_word_bytes=4,initialization="fresh ELF load zero; warm/resume not assumed",
                 key_0x229_implemented=False,flashable=False)
    return result,proof
