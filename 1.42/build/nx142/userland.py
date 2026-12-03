"""Stock-bound userland helpers from the 7cbe7283 assembled component handoff.

These are reviewed partial components, not the final Movie menu or firmware.
"""
import hashlib
import struct

from . import elf
from .patches import Patch,apply,verify,arm_branch

LIB_STOCK="240742b2343590f4941a7f82e8ab18fc175f6f9cdcc1fe983f389129acc7dec5"
APP_STOCK="e57c34609c11a42774d2df972ebbc3d4ae74850c31d18e54926cd0bc59ffd260"
LIB_COMPONENT="b563369e13998bc29023cc4c2cd76721ae98fe9f66c090ddce1988a29bd88fef"
APP_COMPONENT="c6f2c2ba77dabd43cc0a48086cfb60d72b71c0cbed3ef8e45162575c0fe42fba"
MERGED_APP_COMPONENT="1a432f3a420b9b8b91f01d731b4a7b567275c5bdb3a11e2d4ea6c43e18fc988d"

LIB_CODE={
    0x38000:("private key229 PIC pointer and read sanitization",52,
        "29c200e30c0050e10600001a1c009fe500008fe0002090e5030052e30020a083"
        "002080851eff2fe110402de99512ffea90ccffff"),
    0x38080:("key229 public setter sanitization and stock replay",28,
        "29c200e30c0050e10100001a030051e30010a08338402de96d1dffea"),
    0x38100:("key229 default Stock and stock replay",24,
        "29c200e30c0050e10000a0031eff2f01f0412de93232ffea"),
}
APP_CODE={
    0x4c9464:("gray original enable then custom-only temporary disable",48,
        "10402de90040a0e1e251f5eb290200e33328f0eb000050e30300000a0400a0e1"
        "0010e0e30020e0e3173ff5eb1080bde8"),
    0x4c94a0:("luma argument neutralizer and record-start Tone sync preserving saved preference",32,
        "07402de9dd0000eb290200e32528f0eb000050e30530a0010030a0130780bde8"),
    0x4c94c0:("Movie Smart Range actual/pure capability tails: Stock enabled, custom Tone disabled",48,
        "290200e31f28f0eb000050e30000e0030000a013ea06f8ea"
        "290200e31928f0eb000050e30000e0030000a013fe0af8ea"),
    0x4c9800:("reconcile ISO banks before Gamma1f7/Tone229 sync, then reapply Movie Smart Range",152,
        "f7c100e30c0050e10400000a29c200e30c0050e10100000a08402de9efe8f4ea"
        "70402de9b50100eb290200e34527f0eb030050e30000a083000050e3025080120400001a"
        "f70100e33e27f0eb020050e30000a0830050a0e1280000eb0060a0e1000056e3"
        "0900000a6b0101e36b18a0e3051081e136ff2fe10040a0e1520fa0e30010a0e3"
        "d4e8f4eb0400a0e17080bde80000e0e37080bde8"),
    0x4c9900:("bounded glibc2.13 loader resolver with native capture signature",260,
        "70402de9f0009fe5006090e5000056e33700000a000096e5010050e33400001a"
        "0c0096e5000050e33100001a044096e58050a0e3000054e32d00000a040094e5"
        "000050e32700000a0010a0e1022ca0e30130d0e4000053e30400000a2f0053e3"
        "0010a001012052e2f8ffff1a200000ea88009fe50120d0e40130d1e4030052e1"
        "1800001a000052e3f9ffff1a0c2096e5000052e31600001a000094e5902205e3"
        "042040e3020080e0002090e5003804e32d394ee3030052e10d00001a042090e5"
        "04300be38d324ee3030052e10800001a082090e5133e0de34d324ee3030052e1"
        "0300001a7080bde80c4094e5015055e2cfffff1a0000a0e37080bde8b4a54d00"
        "001b4d00"),
    0x4c9b00:("exact capture DSO basename including NUL",22,
        "6c6962636170747572652d66772d70726f642e736f00"),
    0x4c9c00:("Tone UI commit bypasses its nonexistent DB key and uses common notification reconciliation",32,
        "29c200e30c0050e13c00001a70402de9b52ff0eb290200e3efe7f4eb7080bde8"),
    0x4c9d00:("stock DB-writing ISO setter trampoline",8,"08402de95519f8ea"),
    0x4c9d20:("video-only ISO and Auto-ISO menu enable floor",124,
        "0040a0e10250a0e10360a0e1470000eb010040e2020050e31500008a0210a003"
        "0e10a0130030a0030330a013842e02e3020055e10140c401e02e02e3020055e1"
        "0340c401020050e30e10a003fe1300130330a003ff30a013882e02e3020055e1"
        "0140c401e42e02e3020055e10340c401054086e70400a0e1b904f8ea"),
    0x4c9dc0:("video-only ISO physical dial floor preserving native step across calls",100,
        "01402de9210000eb0240bde8010040e2020050e31000008a0230a0030430a013"
        "04c0a0030ac0a013010051e30c30a0110620a0010520a011012042e2010043e2"
        "000052e10400002a000054e30030a013010051e30360a0010350a0110a0056e3"
        "2acbf0ea"),
    0x4c9e34:("Tone 0x229 DB getter returns private value so menu exit does not reset to Stock",20,
        "29c200e30c0050e1c125f00a30402de9d318f8ea"),
    0x4c9e50:("shared video Tone: UI mode20 or state288=6, otherwise Stock; preserve r1",52,
        "0e402de90000a0e3d4bef0eb200050e30400000a880200e3bf4ef5eb060050e3"
        "0000a0130e80bd18290200e3b125f0eb0e80bde8"),
    0x4c9f00:("video-only idempotent ISO reconciliation in RAM, mode DB and RTOS; preserve Auto zero",232,
        "70402de9d1ffffeb010040e2020050e33300008a0254000300524003045a0013"
        "025840137560efe6d100a0e38525f0eb010050e30700003a060050e10500002a"
        "d100a0e30610a0e16cffffebd100a0e30610a0e120e7f4eb5564e7e7d200a0e3"
        "7825f0eb010050e30700003a060050e10500002ad200a0e30610a0e15fffffeb"
        "d200a0e30610a0e113e7f4eb5568e7e7110100e36b25f0eb060050e10500002a"
        "110100e30610a0e154ffffeb110100e30610a0e108e7f4eb256ca0e1120100e3"
        "6025f0eb060050e10500002a120100e30610a0e149ffffeb120100e30610a0e1"
        "fde6f4eb7080bde8"),
}


def _identity(original,expected):
    if hashlib.sha256(original).hexdigest()!=expected:
        raise ValueError("userland component requires exact pinned factory input")


def _code_patches(code):
    result=[]
    for offset,(purpose,size,hex_bytes) in code.items():
        value=bytes.fromhex(hex_bytes)
        if len(value)!=size:raise ValueError("assembled helper size mismatch: "+purpose)
        result.append(Patch(offset,bytes(size),value,purpose))
    return result


def _compose(original,padded,patches,build_id_offset,expected):
    partial=apply(padded,patches)
    normalized=bytearray(partial)
    normalized[build_id_offset:build_id_offset+20]=bytes(20)
    build_id=hashlib.sha1(normalized).digest()
    patches=[*patches,Patch(build_id_offset,padded[build_id_offset:build_id_offset+20],
                           build_id,"refresh GNU build-ID after complete component composition")]
    result=apply(padded,patches)
    if hashlib.sha256(result).hexdigest()!=expected:
        raise ValueError("composed component differs from independently assembled identity")
    elf.Elf32(result)
    proof=verify(padded,result,patches)
    proof.update(source_size=len(original),source_sha256=hashlib.sha256(original).hexdigest(),
                 zero_extension_bytes=len(padded)-len(original),gnu_build_id=build_id.hex(),
                 gnu_build_id_offset=build_id_offset,
                 build_id_recipe="SHA1(entire composed candidate with its20-byte descriptor zero)",
                 release_status="BLOCKED",flashable=False,target_loader_qualified=False,
                 native_iq_acceptance_proven=False,camera_qualified=False)
    return result,proof


def stage_library(original):
    _identity(original,LIB_STOCK)
    _,metadata=elf.reserve_private_tone(original)
    patches=[Patch(p["offset"],bytes.fromhex(p["old"]),bytes.fromhex(p["new"]),p["purpose"])
             for p in metadata["patches"]]
    patches.extend([
        # Reuse PT_NOTE rather than disturbing GNU_STACK, imports or relocations.
        Patch(0xb4,bytes.fromhex(
            "04000000f4000000f4000000f400000024000000240000000400000004000000"),
            bytes.fromhex(
            "0100000000800300000004000000040018010000180100000500000000800000"),
            "new PIC helper RX PT_LOAD replacing PT_NOTE advertisement"),
        Patch(0x4a84,bytes.fromhex("10402de9"),bytes.fromhex("5ded00ea"),"Point_Menu private key hook"),
        Patch(0x7650,bytes.fromhex("38402de9"),bytes.fromhex("8ae200ea"),"Set_Value private key hook"),
        Patch(0xc9e0,bytes.fromhex("f0412de9"),bytes.fromhex("c6cd00ea"),"Default_Value private key hook"),
        *_code_patches(LIB_CODE),
    ])
    padded=original+bytes(0x38118-len(original))
    result,proof=_compose(original,padded,patches,0x104,LIB_COMPONENT)
    proof.update(private_word_rva=0x3cca8,private_word_bytes=4,helper_rva=0x40000,
                 key_0x229_implemented=True,enable_callbacks_implemented=False,
                 pt_note_advertisement_removed=True,persistence="none",
                 private_initialization="fresh ELF zero only; retained/warm RAM may persist",
                 normalization="unsigned Tone>3 becomes Stock0; other keys unchanged",
                 enumeration_and_serialization_bounds="unchanged")
    return result,proof


def stage_app(original):
    _identity(original,APP_STOCK)
    patches=[
        Patch(0xa4,struct.pack("<I",0x4c9464),struct.pack("<I",0x4ca000),"extend app RX filesz"),
        Patch(0xa8,struct.pack("<I",0x4c9464),struct.pack("<I",0x4ca000),"extend app RX memsz"),
        Patch(0x203bdc,bytes.fromhex("08402de9"),bytes.fromhex("07170bea"),"common notifier mediation hook"),
        Patch(0x2d025c,bytes.fromhex("08402de9"),bytes.fromhex("67e607ea"),"private Tone UI commit hook"),
        Patch(0x2c84e4,bytes.fromhex("80302d00"),bytes.fromhex("c0144d00"),"Movie Smart Range 0x148 actual capability dispatch"),
        Patch(0x2cb354,bytes.fromhex("e8402d00"),bytes.fromhex("d8144d00"),"Movie Smart Range 0x148 pure capability dispatch"),
        Patch(0x2cad18,bytes.fromhex("b74bfdeb"),bytes.fromhex("d1f907eb"),"Gamma gray hook"),
        Patch(0x2cad68,bytes.fromhex("a34bfdeb"),bytes.fromhex("bdf907eb"),"Master Black gray hook"),
        Patch(0x2cadb8,bytes.fromhex("8f4bfdeb"),bytes.fromhex("a9f907eb"),"Luminance gray hook"),
        Patch(0x1f59d0,bytes.fromhex("0530a0e1"),bytes.fromhex("b24e0beb"),"Luminance argument hook"),
        Patch(0x2c8b2c,bytes.fromhex("540900ea"),arm_branch(0x2d0b2c,0x4d1d20),"ISO 1-EV enable tail hook"),
        Patch(0x2c8bf0,bytes.fromhex("230900ea"),arm_branch(0x2d0bf0,0x4d1d20),"ISO 1/3-EV enable tail hook"),
        Patch(0x2c9298,bytes.fromhex("790700ea"),arm_branch(0x2d1298,0x4d1d20),"Auto-ISO 1-EV enable tail hook"),
        Patch(0x2c930c,bytes.fromhex("5c0700ea"),arm_branch(0x2d130c,0x4d1d20),"Auto-ISO 1/3-EV enable tail hook"),
        Patch(0xfcacc,bytes.fromhex("0a0056e3"),arm_branch(0x104acc,0x4d1dc0),"ISO physical dial floor hook"),
        Patch(0x2d0194,bytes.fromhex("30402de9"),arm_branch(0x2d8194,0x4d1e34),"Tone 0x229 DB getter hook"),
        Patch(0x2d1338,bytes.fromhex("789c2d00"),bytes.fromhex("089b2d00"),"UI_Send_Message_Changed_Attributes 0x229 jump table slot"),
        *_code_patches(APP_CODE),
    ]
    result,proof=_compose(original,original,patches,0x178,APP_COMPONENT)
    proof.update(notification_ids=[0x1f7,0x229],menu_integrated=False,
                 record_start_barrier_implemented=False,stored_preferences_modified=True,
                 stored_gamma_preference_modified=False,
                 movie_smart_range_key=0x148,
                 movie_smart_range_capability="Stock=-1; custom Tone=0; independent of shooting context",
                 movie_smart_range_reapplied_after_gamma=True,
                 stored_movie_smart_range_preference_modified=False,
                 iso_floor_reconciliation=["Tone commit","Gamma/Tone notifier","record-start sync"],
                 iso_floor_keys=[0xd1,0xd2,0x111,0x112],iso_floor_db_persistent=True,
                 iso_floor_video_context="UI_Get_Current_Mode(0)==0x20 OR UI_Get_Value(0x288)==6",
                 iso_floor_still_standby_unchanged=True,
                 loader_contract=dict(abi="32-bit glibc2.13 r_debug/link_map",
                                      dt_debug_value_va=0x4da5b4,max_nodes=128,max_name_bytes=512,
                                      capture_basename="libcapture-fw-prod.so",
                                      function_rva=0x45290,
                                      signature_words=[0xe92d4800,0xe28db004,0xe24dde13]),
                 notification="raw116b/tag006b0000|effective then 1400/key148; original Gamma result retained, not IQ acceptance",
                 failed_notification="desired private Tone remains set; returns failure",
                 pending=["17-row menu/labels/capabilities","record-start semantic acceptance barrier",
                          "A7-internal stale writers","real target loader","warm/resume reconciliation"])
    return result,proof


def stage_merged_app(original):
    _,helpers=stage_app(original)
    patches=[Patch(p["offset"],bytes.fromhex(p["old"]),bytes.fromhex(p["new"]),p["purpose"])
             for p in helpers["patches"] if p["offset"]!=0x178]
    code={
        0x4c9500:("Tone Movie root",36,
            "b4154d0000000000290200000400000044c0650000000000000000000000000000000000"),
        0x4c9524:("four ordinal Tone choices",144,
            "be154d0020333d0000000000000000000000000000000000000000000000000000000000"
            "c4154d0020333d0000000000000000000000000000000000000000000000000000000000"
            "cb154d0020333d0000000000000000000000000000000000000000000000000000000000"
            "d2154d0020333d0000000000000000000000000000000000000000000000000000000000"),
        0x4c95b4:("five translated msgids",34,
            "546f6e65204d6f64650053746f636b00532d4c6f673200532d4c6f673300484c4700"),
        0x4c9600:("seventeen-row and four-choice template-copy constructor",136,
            "ff5f2de9d80e0ee3510040e3e01d0be3651040e30320a0e3f80fb0e8f80fa1e8"
            "012052e2fbffff1a000501e34d0040e3f80fb0e8f80fa1e8440f0ee3510040e3"
            "0d20a0e3f80fb0e8f80fa1e8012052e2fbffff1a240501e34d0040e30420a0e3"
            "f80fb0e8f80fa1e8012052e2fbffff1a880002e3600040e30f10a0e3001080e5"
            "ff5fbde87120fbea"),
        0x4c9700:("Get229 capability and unwind",32,
            "14309fe5000093e50f0000e2010080e3000083e508d08de27080bde888206000"),
        0x4c9720:("Pure229 capability and unwind",28,
            "10309fe5000093e50f0000e2010080e3000083e50880bde888206000"),
        0x4c9740:("Set229 capability preserving Stock bit",24,
            "0f1001e2011081e304309fe5001083e51eff2fe188206000"),
        0x4c9760:("Default229 capability",8,"0f00a0e37080bde8"),
    }
    patches.extend(_code_patches(code))
    for at in (0x503b74,0x503c04,0x503c94,0x503d24):
        patches.append(Patch(at,bytes.fromhex("10000000d0715d00"),
                             bytes.fromhex("11000000e0bd6500"),"CAPPGUIMenuView Movie17 count/list parent"))
    for at in (0x50fe5c,0x51051c,0x5105ac,0x51063c):
        patches.append(Patch(at,bytes.fromhex("100000004c1e6000"),
                             bytes.fromhex("11000000e0bd6500"),"Movie17 count/list parent"))
    for at in (0x1e390,0x31640,0x34600,0x4d9f0):
        patches.append(Patch(at,bytes.fromhex("e0bd6500"),bytes.fromhex("d4c06500"),"relocated list end symbol"))
    for at,old,new,purpose in [
            (0x3915f0,"635e8ce2","02e004ea","Movie constructor branch"),
            (0xc8,"e01d1800","d4201800","RW memsz grows 756 bytes"),
            (0x5253c8,"686f1200","5c721200","BSS size grows 756 bytes"),
            (0x45380,"4c1e600040020000","e0bd650064020000","exported Movie list address/size"),
            (0x2c8868,"80302d00","00174d00","Get229 dispatch pointer"),
            (0x2cb6d8,"e8402d00","20174d00","Pure229 dispatch pointer"),
            (0x2cc684,"38502d00","40174d00","Set229 dispatch pointer"),
            (0x2cd5f8,"04572d00","60174d00","Default229 dispatch pointer")]:
        patches.append(Patch(at,bytes.fromhex(old),bytes.fromhex(new),purpose))
    result,proof=_compose(original,original,patches,0x178,MERGED_APP_COMPONENT)
    proof.update(menu_integrated=True,movie_rows=17,movie_list_va=0x65bde0,
                 mask_va=0x602088,stock_bit_always_available=True,
                 helper_only_sha256=APP_COMPONENT,record_start_barrier_implemented=False,
                 movie_smart_range_key=helpers["movie_smart_range_key"],
                 movie_smart_range_capability=helpers["movie_smart_range_capability"],
                 movie_smart_range_reapplied_after_gamma=True,
                 stored_movie_smart_range_preference_modified=False,
                 bounded_ownership="old list normal initializer skipped; parents/export redirected; computed/warm aliases unqualified",
                 pending=["native EFL screen","record-start semantic admission","real loader","warm/resume"])
    return result,proof
