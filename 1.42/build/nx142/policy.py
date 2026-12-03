"""Release gates are separate from parser/component-test success."""
TONE_STORAGE="private libuser-spec BSS; volatile; default Stock"
BLOCKERS={
    "menu":"17-row list and capability paths pass actual ARM fixtures; native EFL interaction remains unqualified.",
    "userdata":"reviewed key229 Get/Set/default and app1f7/229 mediation exist; enable callbacks, A7/direct bypass writers and record-start acceptance remain unqualified.",
    "persistence":"Tone is private volatile BSS only; RTOS userdata dirty/save and persistence semantics remain unqualified.",
    "state-key":"actual ARM key packing and both recording capture paths pass fixture tests; native lifecycle/cache-owner and cave occupancy still require qualification.",
    "standby":"432-byte generated TC standby equivalence passes the synthetic matrix; native whole-camera standby/recording acceptance remains unqualified.",
    "snapshot":"provided fresh A7 CRT zero/init trace is distinct from retained/warm routes; no claim that S1 invalidation forces every boot fresh.",
    "rootfs":"offline filesystem/framing and updater admission are qualified separately from native boot compatibility.",
}


class BlockedBuild(ValueError):
    pass


def require_release_ready():
    raise BlockedBuild("; ".join(key+": "+value for key,value in BLOCKERS.items()))


def effective_gamma(tone,stored_gamma):
    if type(tone) is not int or type(stored_gamma) is not int or not 0<=tone<=3 or not 0<=stored_gamma<=2:
        raise ValueError("Tone must be0..3; saved Gamma must remain0..2")
    return stored_gamma if tone==0 else tone+2


def effective_luma(tone,stock_mapped_luma):
    effective_gamma(tone,0)
    if type(stock_mapped_luma) is not int or not 0<=stock_mapped_luma<=2:
        raise ValueError("mapped luma must be0..2")
    return stock_mapped_luma if tone==0 else 0


def tone_contract():
    return {
        "status":"PARTIAL_NATIVE_COMPONENTS_NOT_RELEASE_QUALIFIED",
        "key":"0x229","word":{"module":"libuser-spec.so","rva":"0x3cca8","bytes":4,
                             "default":0,"values":{"0":"Stock","1":"S-Log2","2":"S-Log3","3":"HLG"}},
        "storage":TONE_STORAGE,
        "persistence":"none; no shared-pref/NVRAM/C-mode/preset or CRC-range expansion",
        "invalid_values":"read as Stock0; setter normalizes to Stock0 without emitting an invalid tag",
        "native_components":{
            "point_menu":"reviewed hook4a84 to PIC helper40000 returns module-base+3cca8 and sanitizes unsigned>3; old bulk bounds unchanged",
            "get_value":"unchanged User_Spec_Get_Value@RVA7848 uses patched Point_Menu@PLT3510 then ldr",
            "set_value":"reviewed hook7650 to40080 clamps only229 then replays stock setter; no invented boolean return ABI",
            "default_reset":"reviewed hookc9e0 to40100 returns default0; explicit reset is Set_Value(229,0) then notify229",
            "enable":"reviewed17-row app has independent602088 mask; native Get/Pure/Set/Default fixtures keep Stock bit available without reading Gamma flags",
        },
        "notification":"reviewed app20bbdc mediates1f7/229 to raw116b tag006b0000|effective; private UIcommit2d825c bypasses DB and notifies229",
        "gamma_preference":"key1f7/pref+50c stays0..2;208/209 unchanged",
        "mediations_pending":["A7-internal stale Gamma writers","direct app bypass calls",
                              "bulk/preset synchronization","every record-start reconciliation"],
        "failed_notification":"desired private choice remains set; loader/transport failure is not accepted IQ state",
        "acceptance_evidence":"native IQ accepted effective0..5 and generated TC/version; not MCB return alone",
        "warm_boundary":"valid Tone RAM may survive resume; BSS zero applies only to proven fresh/process init",
        "fresh_a7_mask":"auditor CRT zero range813c9040..81dc6f40 includes backend81461018/mask81461398; template3f then sufficient on that route",
        "snapshot":"exact byte/hash-bound raw S1 invalidation component staged; no runtime backend edits; not proof that every boot initializes fresh",
    }
