"""Byte-bound RTOS components; instruction qualification is not camera qualification."""
import hashlib
import struct
from .patches import Patch,apply,verify,arm_branch
from .policy import BLOCKERS

STOCK_SHA="4f0ac875ea8566925b2049a3f6d582e4164e5b719e95ec725ba77d0c702d5766"
ADDITIVE_TABLE_SHA="5e356e148b4d911e56f6f708a88b235f387f422b969cfdc9dbbf2553555d9868"
GUARDED_COMPONENT_SHA="cf5dbf83dc708d448c848c1f6b76f7401553b3ec01d9e042de317e2728a0cca5"
PATCHES=(
    Patch(0xd8ae4,bytes.fromhex("0220a0e36b2040e3020050e148e3ff1a0230a0e3"),
          bytes.fromhex("6b3840e2050053e349e3ff8a00f020e300f020e3"),"Gamma tagged converter bounded0..5"),
    Patch(0x38a610,bytes.fromhex("030050e3"),bytes.fromhex("060050e3"),"reader bound6"),
    Patch(0x390884,bytes.fromhex("030050e3"),bytes.fromhex("060050e3"),"checker bound6"),
    Patch(0x39088c,bytes.fromhex("03b0a023"),bytes.fromhex("00b0a023"),"invalid checker fallback Stock, not S-Log2"),
    Patch(0x55d310,bytes.fromhex("07000000"),bytes.fromhex("3f000000"),"Gamma userdata allowed mask0..5"),
)
CORE=bytes.fromhex(
    "0c208de501c0a0e314c08de50810a0e375e90eea10402de90b0200eb1cc09de501c0cce300c08ce1"
    "1cc08de51080bde810402de9f50100eb000050e30400000a70f30deb030040e2020050e30000a093"
    "1080bd987cf30dea6af30deb030050e30000a0a31080bda80030a0e332fd00ea1c009de5010010e3"
    "0200000a030049e2020050e30200009a050059e30090a0837cf30dea530f8de22c008de5f30100ea"
    "0000000000000000000000000000000000000000000000000000000000000000000000001c009de5"
    "1d0000e20d0040e2080050e303001093ca140e0a28409de5be140eea400e9be51d0000e20d0040e2"
    "080050e30300109305a0a0013e160e0a08a0a0e132160eea6b0050e3e0f1001a6bc841e205005ce3"
    "ddf1008a000082e5001083e51ced00ea1b502de9b70100eb0500001a33f30deb030040e2020050e3"
    "032ca033012ca003000050911b50bde81eff2fe1000000000000000000000000000246e000502de9"
    "eeffffeb0100001a020050e00000a0b30050bde872d10aea00000000000000000000000000000000"
    "00000000000000000000000000000000b13084e117502de9040045e22e0000eb1750bde8000052e3"
    "020053c10320a0c100005ce3f84a0bea00000000000000000000000017502de90f0040e2040050e3"
    "0a00009aa5d60aeb0040a0e17610a0e30f0000eb010050e30400000a0400a0e16f10a0e30a0000eb"
    "160050e30600001afcf20deb5030a0e3030040e2020050e38030a0336030a0031790bde85030a0e3"
    "1790bde804402de9003090e5103093e50020a0e300208de50d20a0e133ff2fe100009de50480bde8"
    "01402de9010b89e2f402d0e1daffffeb0180bde817502de90040a0e1f603d4e1d5ffffeb500053e3"
    "1790bd08180200ea0000000000000000000000000000000000000000000000000000000000000000"
    "00000000000000000000000007402de9ebffffeb0740bde8f633d0e1c5440bea07502de9e6ffffeb"
    "0750bde8f633d0e16e450bea0b402de9010b84e2f402d0e1b9ffffeb030052e10320a0b10b40bde8"
    "cf210bea01cc4ce207005ce107c0a0b1bb5c0bea019c41e2060059e10690a0b19d5d0bea0f502de9"
    "6f440bebf603d0e1a9ffffeb500053e30300000a0332a0e1f412dde1030051e1b432cdb10f50bde8"
    "08c08de2e0430bea1e502de900400fe172ffffeb0500001a501051e20010a0b30112a0e1020051e1"
    "0210a0c1010080e004f028e11e50bde81eff2fe102402de943640bebfc10dde1eeffffeb0280bde8"
    "02402de9f413dde1eaffffeb00b0a0e10240bde882380bea00000000000000000000000000000000"
    "00000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "00000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "00000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "00000000000000001e502de900400fe10300001a130000eb000050e33000a0131000a00304f028e1"
    "1e90bde80000000000000000000000001f522de9090000eb000050e31040a0033040a013040058e1"
    "0480a0a11f92bde80000000000000000000000000000000010402de9b2f70aeb5df80aeb000050e3"
    "0000a0131080bd1852f20deb030040e2020050e30000a0831080bd889c0e0beb010b80e2f402d0e1"
    "0f0040e2040050e30c00009ae5d50aeb0040a0e17610a0e34fffffeb010050e30600000a0400a0e1"
    "6f10a0e34affffeb160050e30100a0030000a0131080bde80100a0e31080bde810402de90040a0e1"
    "36f20deb030040e2020050e30040a093010054e30040a013731d02eb4e10a0e30420a0e1161e02eb"
    "0400a0e11040bde8000050e36b0501ea70402de90050a0e14e0051e30500001a0f002de923f20deb"
    "030040e2020050e30f00bde80020a093071e02eb6b0054e37080bd180060a0e1520fa0e35c0201eb"
    "18f20deb030040e2020050e30020a0930400009a520fa0e3df4401eb010050e30120a0030020a013"
    "0500a0e14e10a0e3f51d02eb0600a0e17080bde80b402de908f20deb030040e2020050e30020a093"
    "0120a0830b40bde8e5eb00ead43290e5033043e2020053e30000a0933c01908516d80aea08402de9"
    "c2feffeb0020a0132224a001000052e30840bde81eff2fe100000000000000000000000000000000"
    "2c2084e5ef402de900700fe1880100eb090000eb07f028e1ef40bde80bb90aea2c1084e5ef402de9"
    "00700fe1ad0100eb07f028e1ef40bde820b90aeae0432de9e3ffffeb030052e3e083bd18627200e3"
    "0c50a0e3050094e7901782e0801091e20020a2e2010c52e32104a031020c80310000e023050084e7"
    "045085e2200055e32850a003300055e3f1ffff3a248094e5ff6f03e35807efe7900700e0800080e2"
    "2004a0e1060050e10600a0811087dde75800ede7900700e0800080e22004a0e1060050e10600a081"
    "1080cde7248084e5e083bde8ff502de900700fe10800a0e10a10a0e10130a0e3160000eb07f028e1"
    "ff50bde80cd08de25bd70beaff502de900700fe10400a0e10510a0e10130a0e30c0000eb07f028e1"
    "ff50bde808d08de2bfd70beaff502de900700fe130009de534109de50530a0e3020000eb07f028e1"
    "ff50bde8a45c0cea70402de90040a0e10150a0e10360a0e19dffffeb7080bd080400a0e1ba0000eb"
    "0500a0e1b80000eb284084e2285085e2016056e2f7ffff1a7080bde8000000000000000000000000"
    "00000000000000000000000000000000000000000000000000000000000000000000000000000000"
    "0000000000000000000000000000000000000000000000001e502de919d50aeb0040a0e17610a0e3"
    "83feffeb010050e30600000a0400a0e16f10a0e37efeffeb160050e30100a0030000a013010050e3"
    "1e90bde810402de96cf10deb030040e2020050e30100009a1040bde895f10deae8ffffeb1080bde8"
    "011c8fe2040059e3511f8f02050059e3621f8f024c20a0e3ac2d13eb50319de5003063e28320a0e1"
    "031082e038008de20e0080e810160de3001048e34c20a0e3991221e0690f8de2a02d13eb90019de5"
    "57120eea030057e3ff20a033002840331eff2f310a280de30f2040e3040057e36f2f4f031eff2fe1"
    "30402de914d04de20cfeffeb1c00001a42f10deb030040e21210a0e3155e8fe2905125e00d00a0e1"
    "0510a0e10820a0e165db0deb0800a0e10d10a0e11220a0e3842d13eb0d00a0e10510a0e10720a0e1"
    "5ddb0deb0700a0e10d10a0e11220a0e37c2d13eb0d00a0e10510a0e10620a0e155db0deb0600a0e1"
    "0d10a0e11220a0e3742d13eb14d08de23040bde8c1d40aea000000000c0000002600000051000000"
    "92000000fa000000a20100008f020000f8030000ec050000980800004e0b0000f00e00005d150000"
    "7a1d000080250000b22b0000682c0000ff3f0000000000000700000009000000100000001d000000"
    "340000005c000000a000000018010000e0010000430300008e05000007090000d70e0000e5160000"
    "7423000005320000413c0000ff3f0000000000000100000005000000090000000c00000015000000"
    "270000005a000000df000000f80100002c040000b9060000c20a0000c510000063190000e2260000"
    "6f330000683b0000ff3f00009100580017001400cc00200006001c00de00a600420018001600c300"
    "270009002100d600a10054000b001200eb00030004001700e5000000181090e5000051e31eff2f11"
    "1c1090e5110051e31eff2f11241090e51130a0e30ec2e0e3000091e5060170e30500000a000050e3"
    "030000da3c0250e11002a0910c00a081000081e5041081e2013053e2f3ffff1a1eff2fe1b632c4e1"
    "b832c4e1bc32c4e1b834c4e1fe11d4e1030051e1be31c4b1f012d4e1030051e1b032c4b1fc14d4e1"
    "030051e1bc34c4b11790bde830002de90020a0e14b0000e34c0040e34b1000e31e1040e3010052e3"
    "9600000398004003961000033c104003030052e3fc000003ff004003fc10000365104003023aa0e3"
    "803042e3ff4100e3ff4140e30c2093e5105093e504c002e000005ce104c0050001005c010500000a"
    "0420c2e1002082e10c2083e50450c5e1015085e1105083e53000bde81eff2fe110402de92b2912eb"
    "0040b0e10200001a93feffeb0200a0e1d5ffffeb0400a0e11080bde8000052e31eff2f01010052e3"
    "a000a001a110a0010500000a800080e0040080e2a001a0e1811081e0041081e2a111a0e1000050e3"
    "0100a003000051e30110a0031eff2fe170402de9004090e5045090e55440e9e75550e9e7056884e1"
    "026186e3f83f00e3013048e3006083e573feffeb0400a0e10510a0e1e0ffffeb073aa0e3803042e3"
    "9c2093e51020c9e79c2083e5a02093e51120c9e7a02083e57080bde8f0402de904d04de264feffeb"
    "0270a0e1f84f00e3014048e314380ae3db3148e3003093e5010013e30600000a023aa0e3803042e3"
    "005093e5010215e30100000a0700a0e199ffffebf0370ae3db3148e3003093e5010013e31300000a"
    "005094e5020115e35200a0031010a0035500e9175518e9170720a0e1b8ffffeb073aa0e3803042e3"
    "9cc093e55c20e9e7000052e110c0c9179cc08315a0c093e55c20e9e7010052e111c0c917a0c08315"
    "04d08de2f080bde808402de9041094e5082094e5021091e1cdffff0b0840bde84dfeffea70402de9"
    "0f002de930feffeb0250a0e10f00bde80260a0e1ffcf00e301c048e30020cce50f1c02eb0040a0e1"
    "f37f0aeb26feffeb050052e10200001a000056e3030052030400001af43f00e3013048e30020a0e3"
    "002083e50a20c3e5b3ffffeb0400a0e17080bde870402de90040a0e1e27f0aebadffffeb0050a0e3"
    "0060a0e312feffeb000052e30400000af43f00e3013048e30a50d3e5010055e3006093050400a0e1"
    "cb610deb010055e30300001af43f00e3013048e3006083e50a50c3e57080bde8f43f00e3013048e3"
    "0020a0e3002083e50a20c3e5f04f2de9be610deaf43f00e3013048e30020a0e3002083e50a20c3e5"
    "f0412de9bf6b0dea1f402de9f44f00e3014048e3f0fdffeb0000a0e3000052e30100000a0a9c0beb"
    "d0ae0beb000084e50120a0e30a20c4e51f80bde81f402de90040a0e1e4fdffeb030052e30100000a"
    "ecffffeb0d0000ea3c3094e5302100e3020053e10900001af99b0bebbfae0bebf43f00e3013048e3"
    "4b0f50e30000a0330020a0330120a023000083e50a20c3e51f40bde882c10cea04402de990610deb"
    "03002de9ccfdffeb030052e30300bde8d4ffff1b0480bde80a00b0e10400000af43f00e3013048e3"
    "0020a0e3002083e50a20c3e5b6cc0cea4b0f50e3dfcc0c9a3f502de9bcfdffeb000052e30300001a"
    "3f50bde8020050e1d8cc0c9a15ce0cea0250a0e1010055e3960f50032000009af44f00e3014048e3"
    "0a10d4e5000051e32000000aca9b0beb90ae0beb030055e34b2fa0039620a013020050e11600003a"
    "001094e5000051e30d00000a0520a0e391528ce08021a0e1a03ea0e1052052e00c30d3e00c00003a"
    "0320a0e391528ce08020a0e1a03fa0e1025055e003c0dce00500003a3f50bde80030a0e3083b86e5"
    "b2cc0cea3f50bde8b0cc0cea0010a0e3001084e50a10c4e53f50bde8e9cd0cea0f502de985ef0deb"
    "0020a0e3030040e2020050e3032ca033012ca00304109de5021041e004108de50f50bde8a2450bea"
    "10402de9169d0ceb0040a0e10e102de979fdffeb030052e30e10bde80400a0e11080bd18a001a0e1"
    "640050e36400a0331080bde80f502de907ffffeb0f50bde8022812ea0f502de96bfdffeb030052e3"
    "0f50bde8d9a40c1aa111a0e1640051e36410a0330140a0e1d4a40cea0f502de961fdffeb030052e3"
    "0f50bde80640a0030040a011129f0eea1f402de90040a0e159fdffeb030052e31700001a0c1094e5"
    "000051e30f00000a181091e5000051e30c00000ac01091e5000051e30900000a6b9b0beb31ae0beb"
    "4b0f50e30500003af43f00e3013048e3000083e50120a0e30a20c3e5040000eaf43f00e3013048e3"
    "0020a0e3002083e50a20c3e51f40bde8b76b0dea1f402de93bfdffeb030052e30900001a569b0beb"
    "1cae0bebf43f00e3013048e34b0f50e30000a0330020a0330120a023000083e50a20c3e51f40bde8"
    "a76b0dea")
RECORDING_PATCHES=(
    Patch(0x48b40,bytes.fromhex("490500ea"),arm_branch(0x80048b40,0x8000d8e0),
          "MCB 0x116b UserData 0x6b admission (0x006b0000..0x006b0005)"),
    Patch(0x48d68,bytes.fromhex("0120a0e3"),arm_branch(0x80048d68,0x8000ddb4),
          "alternate MCB 0x1167 accepted On conversion forces UserData 0x15 Off under custom Gamma"),
    Patch(0x4f2e4,bytes.fromhex("000050e3"),arm_branch(0x8004f2e4,0x8000dcf8),
          "Movie Smart Range 0x148 synchronizes normalized effective IQ even when UserData is unchanged; shared preference preserved"),
    Patch(0xa4a9c,bytes.fromhex("0070a0e3"),bytes.fromhex("6b7842e2"),
          "preserve Gamma ordinal 1..5 in r7 on entry to Movie Gamma PW loader"),
    Patch(0xa4ab0,bytes.fromhex("0720a0e1"),bytes.fromhex("0020a0e3"),
          "keep IQ 0x4f effect mode 0 when r7 holds Gamma ordinal"),
    Patch(0xa4ac4,bytes.fromhex(
          "0420a0e10600a0e11e1100e3f81fffeb04209de50500a0e15110a0e3a7c2ffeb"
          "0420a0e10600a0e11f1100e3f01fffeb04209de50500a0e15210a0e39fc2ffeb"
          "0420a0e10600a0e1121ea0e3e81fffeb04209de50500a0e15310a0e397c2ffeb"
          "0420a0e10600a0e1211100e3e01fffeb04209de50500a0e15510a0e3"),
          bytes.fromhex(
          "00708de50070a0e300309de5033043e2020053e30800009a000057e304708d05"
          "0600a0e1471f87e2021081e20420a0e1ef1fffeb04209de5040000ea")+
          arm_branch(0x800a4b00,0x8000e09c,link=True)+
          bytes.fromhex(
          "020000ea00f020e300f020e300f020e3511087e2030057e301108122060057e3"
          "5410a0030500a0e194c2ffeb017087e2070057e3e3ffff3a180000ea"),
          "Movie Gamma PW loader supplies unity RGB (0x080000ff), minimum sharpness (0xff6fd80a) for S-Log2/3/HLG, and neutral controls (0x000fd80a)"),
    Patch(0x0cc280,bytes.fromhex("bf24ffeb"),arm_branch(0x800cc280,0x8000e51c,link=True),
          "Movie Record Stop IQ[0x76]=0 records 0x80010fff=0, resets LOW AF VALUE backoff, clears locked_IIR1/caf_peak_locked when s changes OR s_after==3, and self-heals 3AIC and PAF Zc"),
    Patch(0x0cc548,bytes.fromhex("0d24ffeb"),arm_branch(0x800cc548,0x8000e51c,link=True),
          "Movie Record Start IQ[0x76]=1 records 0x80010fff=1, resets LOW AF VALUE backoff, preserves pre-focused locked_IIR1/caf_peak_locked when s is unchanged, and self-heals 3AIC and PAF Zc"),
    Patch(0xd9eec,bytes.fromhex("a4edfeeb"),arm_branch(0x800d9eec,0x8000dd38,link=True),
          "clamp direct Movie Smart Range IQ writes and self-heal Log and Stock IQ after Gamma commit; preserve IQ result and handle"),
    Patch(0x2bc264,bytes.fromhex("2c2084e5"),arm_branch(0x802bc264,0x8000de18),
          "VBlank self-healing AF hardware sync and linear CAF record compensation (+0x0c..+0x1c,+0x28..+0x2c,YMAX,YMIN) *610/256 (<=0x3fff; +0x20 AFCN unscaled) for S-Log2/3"),
    Patch(0x2bc2d4,bytes.fromhex("2c1084e5"),arm_branch(0x802bc2d4,0x8000de38),
          "30Hz tile (0,0) self-healing AF hardware sync and linear tiled CAF record compensation (+0x0c..+0x1c,+0x28..+0x2c,YMAX,YMIN) *610/256 (<=0x3fff; +0x20 AFCN unscaled) for S-Log2/3"),
    Patch(0x2bd1dc,bytes.fromhex("976d07ea"),arm_branch(0x802bd1dc,0x8000e388),
          "CIQ_3AIC init programs 0x2080200c/10 signed-9-bit hardware pre-brightening weights ([75,76,75,30]/[150,152,150,60]/[252,255,252,101]) after cmd 2"),
    Patch(0x2bef90,bytes.fromhex("2a6607ea"),arm_branch(0x802bef90,0x8000e824),
          "CIQ_CafIF_D5::SetCoring self-heals 3AIC & PAF Zc before mid-frame RoughScan setup"),
    Patch(0x2c1f20,bytes.fromhex("000246e0"),arm_branch(0x802c1f20,0x8000d938),
          "Movie Standby/Recording Gamma3/4 3.000 EV & Gamma5 1.000 EV physical gain cut with logical r6 publications unchanged"),
    Patch(0x2c3e40,bytes.fromhex("3c019005"),arm_branch(0x802c3e40,0x8000ddd4,condition=0),
          "effective Movie Smart Range getter checks same-object IQ Gamma before reading IQ 0x4e; photo unchanged"),
    Patch(0x2d3308,bytes.fromhex("1000a003"),arm_branch(0x802d3308,0x8000dc18,link=True),
          "BAG-off custom Movie physical EC upper +3EV; preserve incoming BAG flags"),
    Patch(0x2d5c1c,bytes.fromhex("5030a0e3"),arm_branch(0x802d5c1c,0x8000da30,link=True),
          "parameter builder regenerates all four minimum Sv banks from current Gamma"),
    Patch(0x2d620c,bytes.fromhex("500052e35020a0b3"),
          arm_branch(0x802d620c,0x8000dab4)+bytes.fromhex("00f020e3"),
          "nonzero manual Sv lower clamp follows Gamma; Auto zero remains untouched"),
    Patch(0x2db714,bytes.fromhex("562d00eb"),arm_branch(0x802db714,0x8000db5c,link=True),
          "LV_CURR metering compensation uses the statistics frame Sv reference"),
    Patch(0x2dbd90,bytes.fromhex("00b0a0e1"),arm_branch(0x802dbd90,0x8000db70),
          "normalize error once before both seed and fp so native target feedback stays in the logical domain"),
    Patch(0x2de9e0,bytes.fromhex("100058e31080a0a3"),
          arm_branch(0x802de9e0,0x8000dc48,link=True)+bytes.fromhex("00f020e3"),
          "secondary custom Movie EC limit +3EV; stock +1EV elsewhere, live registers preserved"),
    Patch(0x2deaa8,bytes.fromhex("08c08de2"),arm_branch(0x802deaa8,0x8000daf4),
          "full AE builder join clamps signed final Sv_Q8 after native adjustment or manual override"),
    Patch(0x2dedb4,bytes.fromhex("f633d0e1"),arm_branch(0x802dedb4,0x8000da8c),
          "continuous Movie dispatcher refreshes Gamma-dependent Sv floors"),
    Patch(0x2df06c,bytes.fromhex("f633d0e1"),arm_branch(0x802df06c,0x8000daa0),
          "manual/exposure Movie dispatcher refreshes Gamma-dependent Sv floors"),
    Patch(0x2e0580,bytes.fromhex("b13084e1"),arm_branch(0x802e0580,0x8000d978),
          "Movie/common/user Auto Sv floors and consistent maxima before common setup"),
    Patch(0x2e4dd0,bytes.fromhex("01cc4ce2"),arm_branch(0x802e4dd0,0x8000dad4),
          "Movie P max-minus-one-EV knee cannot fall below minimum"),
    Patch(0x2e504c,bytes.fromhex("8aebffeb"),arm_branch(0x802e504c,0x8000e7c0,link=True),
          "Movie P auto-aperture Av_1 target subtracts ei_delta (0x300 S-Log2/3, 0x100 HLG) so physical iris follows stock 1.41 Original curve"),
    Patch(0x2e5068,bytes.fromhex("83ebffeb"),arm_branch(0x802e5068,0x8000e7c0,link=True),
          "Movie P auto-aperture Av_2 knee target subtracts ei_delta (0x300 S-Log2/3, 0x100 HLG) so physical iris follows stock 1.41 Original curve"),
    Patch(0x2e5168,bytes.fromhex("019c41e2"),arm_branch(0x802e5168,0x8000dae4),
          "Movie A max-minus-one-EV knee cannot fall below minimum"),
    Patch(0x303c80,bytes.fromhex("0cd08de2"),arm_branch(0x80303c80,0x8000deec),
          "scale simple PAF reader curves <<1 (2.0x HLG), <<3 (8.0x S-Log2/3), 1.0x Stock (<=0x1fffffff)"),
    Patch(0x303e38,bytes.fromhex("08d08de2"),arm_branch(0x80303e38,0x8000df14),
          "scale merged PAF reader curves <<1 (2.0x HLG), <<3 (8.0x S-Log2/3), 1.0x Stock (<=0x1fffffff)"),
    Patch(0x304068,bytes.fromhex("618400eb"),arm_branch(0x80304068,0x8000df3c,link=True),
          "scale five batch PAF curve pairs <<1 (2.0x HLG), <<3 (8.0x S-Log2/3) (<=0x1fffffff) before cross-curve diffs"),
    Patch(0x337b28,bytes.fromhex("49f8ffeb"),arm_branch(0x80337b28,0x8000e7f0,link=True),
          "low-Y high-ISO AF_SetCoring helper (0x80337af8) ISO>=6400 gate uses physical sensor ISO (ISO>>3, >=100) for S-Log2/3; Stock & HLG 100% untouched"),
    Patch(0x3384f4,bytes.fromhex("adfdffeb"),arm_branch(0x803384f4,0x8000e834,link=True),
          "AF Init HPF_Coring calc (0x80337bb0) & subsequent AF_SetCoring (r4) use physical sensor ISO max(100,ISO>>3) for S-Log2/3 keeping 0x50002=0 Normal AF across viso 800..4800; Stock & HLG 100% untouched"),
    Patch(0x338778,bytes.fromhex("0cfdffeb"),arm_branch(0x80338778,0x8000e834,link=True),
          "per-frame Movie AF HPF_Coring calc (0x80337bb0) & subsequent AF_SetCoring (r4) use physical sensor ISO max(100,ISO>>3) for S-Log2/3 keeping 0x50002=0 Normal AF across viso 800..4800; Stock & HLG 100% untouched"),
    Patch(0x3419c0,bytes.fromhex("0a00a0e1"),arm_branch(0x803419c0,0x8000e6c8),
          "checkSubjectStable unified exit clears locked_IIR1 (0x80010ff4) and caf_peak_locked (0x80010ffe) whenever scene is unstable (sl!=0)"),
    Patch(0x341f64,bytes.fromhex("c1feff9a"),arm_branch(0x80341f64,0x8000e6e8),
          "stateful paf_ng_handoff: 2999ms Stock, 600ms/cur_IIR1>=150 HLG & 300ms/cur_IIR1>=300 S-Log2/3 with [62.5%..150%] of locked_IIR1"),
    Patch(0x3604b8,bytes.fromhex("e555ffeb"),arm_branch(0x803604b8,0x8000e7f0,link=True),
          "contrast peak validator ISO>800 gate uses physical sensor ISO (ISO>>3, >=100) for S-Log2/3; Stock & HLG 100% untouched"),
    Patch(0x366cf4,bytes.fromhex("f04f2de9"),arm_branch(0x80366cf4,0x8000e5e0),
          "RFSM::TransitionToProIDSPafInitial clears locked_IIR1 (0x80010ff4) and caf_peak_locked (0x80010ffe) on direct PAF/CAF scan aborts"),
    Patch(0x36701c,bytes.fromhex("245fffea"),arm_branch(0x8036701c,0x8000e64c),
          "State 0x608 processPeakDriveFocus arrival snapshots locked_IIR1 (0x80010ff4) and sets caf_peak_locked=1 (0x80010ffe) unconditionally for HLG and ONLY on confirmed [RFSM+0x3c]==0x0130 && cur_IIR1>=300 (else clears) for S-Log2/3"),
    Patch(0x3683fc,bytes.fromhex("1436ffeb"),arm_branch(0x803683fc,0x8000e7f0,link=True),
          "RFSM::IsHighIsoLowY ISO>5619 gate uses physical sensor ISO (ISO>>3, >=100) for S-Log2/3; Stock & HLG 100% untouched"),
    Patch(0x368b50,bytes.fromhex("3f34ffeb"),arm_branch(0x80368b50,0x8000e7f0,link=True),
          "RFSM::IsHighIsoVeryLowY ISO>5619 gate uses physical sensor ISO (ISO>>3, >=100) for S-Log2/3; Stock & HLG 100% untouched"),
    Patch(0x369514,bytes.fromhex("f0412de9"),arm_branch(0x80369514,0x8000e5fc),
          "NgDriveFocus clears locked_IIR1 (0x80010ff4) and caf_peak_locked (0x80010ffe) when scan fails without peak"),
    Patch(0x36a28c,bytes.fromhex("98f2ffea"),arm_branch(0x8036a28c,0x8000e6a8),
          "confirmed PAF arrival ([NOT PAF_UNSURE]) snapshots locked_IIR1 (HLG) and skips lock on s==3 aborts to 0x000b after 0x80366cf4"),
    Patch(0x36a4d0,bytes.fromhex("bffcffea"),arm_branch(0x8036a4d0,0x8000e8f4),
          "State 0x0121 4-sample converged PAF arrival snapshots locked_IIR1 (0x80010ff4) and sets caf_peak_locked=1 (0x80010ffe) when cur_IIR1>=300 (else clears) in S-Log2/3 before processObservation_Start; Stock & HLG 100% untouched"),
    Patch(0x36a5b4,bytes.fromhex("86fcffea"),arm_branch(0x8036a5b4,0x8000e878),
          "State 0x0120 continuous PAF motor arrival (r0==3) snapshots locked_IIR1 (0x80010ff4) and sets caf_peak_locked=1 (0x80010ffe) ONLY when ModeF!=0 && cur_IIR1>=300 (else clears) in S-Log2/3 before processObservation_Start; Stock & HLG 100% untouched"),
    Patch(0x36a9d4,bytes.fromhex("7efbffeb"),arm_branch(0x8036a9d4,0x8000e8f4,link=True),
          "Track110 evaluator (0x8036a928) r0==6 peak arrival snapshots locked_IIR1 (0x80010ff4) and sets caf_peak_locked=1 (0x80010ffe) when cur_IIR1>=300 (else clears) in S-Log2/3 before processObservation_Start; Stock & HLG 100% untouched"),
    Patch(0x36a9e8,bytes.fromhex("79fbffeb"),arm_branch(0x8036a9e8,0x8000e8f4,link=True),
          "Track110 evaluator (0x8036a928) r0==5 direct peak arrival snapshots locked_IIR1 (0x80010ff4) and sets caf_peak_locked=1 (0x80010ffe) when cur_IIR1>=300 (else clears) in S-Log2/3 before processObservation_Start; Stock & HLG 100% untouched"),
    Patch(0x36ab80,bytes.fromhex("13fbffeb"),arm_branch(0x8036ab80,0x8000e8f4,link=True),
          "Track110 step-back peak arrival (r0==6) outer confirmation snapshots locked_IIR1 (0x80010ff4) and sets caf_peak_locked=1 (0x80010ffe) when cur_IIR1>=300 (else clears) in S-Log2/3 before processObservation_Start; Stock & HLG 100% untouched"),
    Patch(0x36b2ac,bytes.fromhex("90eeffeb"),arm_branch(0x8036b2ac,0x8000e6a8,link=True),
          "processPeakCheck confirmed peak arrival snapshots locked_IIR1 (HLG) and skips lock on s==3 aborts to 0x000b after 0x80366cf4"),
    Patch(0x36bbf0,bytes.fromhex("3fecffeb"),arm_branch(0x8036bbf0,0x8000e6a8,link=True),
          "State 0x133 lock finish snapshots locked_IIR1 (HLG) and skips lock on s==3 aborts to 0x000b after 0x80366cf4"),
    Patch(0x36c134,bytes.fromhex("eeeaffea"),arm_branch(0x8036c134,0x8000e584),
          "RFSM::Initialize tail resets LOW AF VALUE backoff, self-heals AF hardware, and preserves pre-focused locked_IIR1/caf_peak_locked across TransitionToProIDSPafInitial"),
    Patch(0x36de28,bytes.fromhex("891fffeb"),arm_branch(0x8036de28,0x8000e7f0,link=True),
          "Wobble ISO>5619 SUM_Y gate uses physical sensor ISO (ISO>>3, >=100) for S-Log2/3; Stock & HLG 100% untouched"),
    Patch(0x36dee0,bytes.fromhex("5b1fffeb"),arm_branch(0x8036dee0,0x8000e7f0,link=True),
          "ScanPeakCheck::CalcStep ISO>=800 gate uses physical sensor ISO (ISO>>3, >=100) so S-Log avoids oversized 1.5x/2.0x Wobble hunting; Stock & HLG 100% untouched"),
    Patch(0x377cf8,bytes.fromhex("d5f7feeb"),arm_branch(0x80377cf8,0x8000e7f0,link=True),
          "ROI/face ISO>800 gate uses physical sensor ISO (ISO>>3, >=100) for S-Log2/3; Stock & HLG 100% untouched"),
    Patch(0x385464,bytes.fromhex("fbf7fceb"),arm_branch(0x80385464,0x8000e0c0,link=True),
          "Live-View Movie Standby 3x3 CC matrix left-multiply into S-Gamut / S-Gamut3.Cine / BT.2020"),
    Patch(0x386194,bytes.fromhex("aff4fceb"),arm_branch(0x80386194,0x8000e0c0,link=True),
          "Movie 3x3 CC matrix left-multiply into S-Gamut / S-Gamut3.Cine / BT.2020"),
    Patch(0x386578,bytes.fromhex("b6f3fceb003090e50420a0e1b610a0e3103093e533ff2fe1"),
          bytes.fromhex("281000eb000084e500f020e300f020e300f020e300f020e3"),"first luma consumer uses mediated getter"),
    Patch(0x386a30,bytes.fromhex("88f2fceb003090e5b610a0e3103093e50620a0e133ff2fe1"),
          bytes.fromhex("fa0e00eb000086e500f020e300f020e300f020e300f020e3"),"second luma consumer uses mediated getter"),
    Patch(0x38a620,bytes.fromhex("10402de9"),arm_branch(0x8038a620,0x8000d808),
          "recording-only luma neutralizer"),
    Patch(0x390740,bytes.fromhex("d4e7ffeb"),bytes.fromhex("29f4f1eb"),"recording state-key capture thunk"),
    Patch(0x3909f4,bytes.fromhex("f2dc00eb"),bytes.fromhex("77f3f1eb"),"eight-field constructor thunk"),
    Patch(0x3928f4,bytes.fromhex("59dfffeb"),arm_branch(0x803928f4,0x8000d848,link=True),
          "direct XY before all Samsung adaptive/contrast/style/movie/master-black stages"),
    Patch(0x392bb4,bytes.fromhex("28409de5"),arm_branch(0x80392bb4,0x8000d89c),
          "recording custom mode skips X17 clamp; stock replays original load"),
    Patch(0x3931a8,bytes.fromhex("08a0a0e1"),arm_branch(0x803931a8,0x8000d8bc),
          "recording custom mode skips second-half highlight remap"),
    Patch(0x3b64b4,bytes.fromhex("0040a041"),arm_branch(0x803b64b4,0x8000e85c,condition=4),
          "AF_SetCoring smoothly clamps ISO>5619 negative (r0-r5<0) underflow to floor 6 instead of snapping to r0 for S-Log2/3; Stock & HLG 100% untouched"),
    Patch(0x3bc75c,bytes.fromhex("3ce5fdeb"),arm_branch(0x803bc75c,0x8000e7f0,link=True),
          "RoughScan [continue2] ISO>1000 gate uses physical sensor ISO (ISO>>3, >=100) for S-Log2/3; Stock & HLG 100% untouched"),
    Patch(0x3bcc64,bytes.fromhex("fae3fdeb"),arm_branch(0x803bcc64,0x8000e7f0,link=True),
          "RoughScan [continue4] ISO>1000 gate uses physical sensor ISO (ISO>>3, >=100) for S-Log2/3; Stock & HLG 100% untouched"),
    Patch(0x4923c0,bytes.fromhex("073aa0e3"),arm_branch(0x804923c0,0x8000e3f0),
          "PAF subcmd 0x21 records caller base Zc at 0x80010ff8 and writes [82,16] (Stock), [41,8] (HLG), or [31,6] (S-Log2/3); PAF Shading 100% stock"),
)


def stage_known(stock):
    if len(stock)!=11751744 or hashlib.sha256(stock).hexdigest()!=STOCK_SHA:
        raise ValueError("wrong stock RTOS identity")
    if struct.unpack_from("<Q",stock,0x55d310)[0]!=7 or struct.unpack_from("<H",stock,0x55d4fa)[0]!=107:
        raise ValueError("wrong concrete-setter allowed-mask layout")
    result=apply(stock,PATCHES);proof=verify(stock,result,PATCHES)
    proof.update(flashable=False,scope="known direct edits only; NOT complete v1.42",
                 required_remaining_gates=BLOCKERS,
                 setter_chain=["0x8006cd84 -> 0x80145ee8","vptr=0x8055d3d0",
                               "[vptr+0x24]@0x8055d3f4 -> 0x80146070",
                               "0x801de6ac -> 0x801de4e0 byte copy"],
                 runtime_mask="0x81461398; supplied fresh-init CRT/table-copy trace supports ROM mask3f; retained/warm routes unqualified",
                 user_gamma_preferences_unchanged=True)
    return result,proof


def stage_recording(stock,table):
    stage_known(stock)
    if len(table)!=456 or hashlib.sha256(table).hexdigest()!=ADDITIVE_TABLE_SHA or len(CORE)!=4444:
        raise ValueError("invalid audited six-mode table/core")
    if stock[0xd7d8:0x11001]!=bytes(14377) or stock[0x11001]==0:
        raise ValueError("stock helper cave zero-run boundary changed")
    plan=(*PATCHES,*RECORDING_PATCHES,
          Patch(0xd610,bytes(456),table,"six76-byte Normal/V/DR/SLog2/SLog3/HLG rows"),
          Patch(0xd7d8,bytes(len(CORE)),CORE,"constructor/state/direct-XY/luma, Sony-EI + ITU-HLG, S-Gamut/S-Gamut3.Cine/BT.2020 CC, V16 S-Log AF remediation (s==0,1 100% frozen): signed-9-bit 3AIC 3.359x [252,255,252,101] + linear *610/256 CAF (+0x0c..+0x1c,+0x24<=0x3fff,+0x28..+0x2c; stock SetKnee; 100% stock CAF thresholds) + private cave state 0x80010ff4..0x80010fff (zero dlmalloc heap touch) + PAF Zc [82,16]/[41,8]/[31,6] + 100% stock RoughScan::Judge/tryStartPafFrom10c/Observation::IsPafZgShifted + obs_confirmed_arrival_s3 & obs_paf120_arrival_s3 (ModeF!=0 && cur_IIR1>=300) across all 5 confirmed arrival callers of 0x803697d4 (0x8036a4d0, 0x8036a5b4, 0x8036a9d4, 0x8036a9e8, 0x8036ab80; cur_IIR1>=300) + cf4_then_mark_locked s==3 non-lock + iq76_commit_sync s==3 Record-Stop clear + stock 1.0x AF_SetCoring (underflow floor 6) + 1.41-aligned Movie P physical Av (-ei_delta at 0x802e504c/5068) + physical-ISO HPF_Coring calc (r1 & r4) & 9 gates (0x80368194 stays stock), zero-touch Original Sv-floor/EC and Movie Smart Range helpers"))
    result=apply(stock,plan);proof=verify(stock,result,plan)
    proof.update(state_key_widths=[3,5,4,13,2,3,1,1],state_key_bits=32,
                 additive_table_sha256=ADDITIVE_TABLE_SHA,
                 curve_calibration="NX1_DIRECT_XY_SONY_ITU_EI_V3",
                 direct_xy_entry=0x8000d86c,
                 bypassed_stages=["adaptive exposure","BASE_Y","contrast","style",
                                  "MOVIE_X","master black","X17 clamp","second-half highlight"],
                 scope="direct spline-grid Movie Standby+Recording six-mode component",
                 cave_range=[0x8000d610,0x8000d7d8+len(CORE)],cave_occupancy_certified=False,
                 stock_core_zero_run=[0x8000d7d8,0x80011001],core_stock_bytes_all_zero=True,
                 sensor_gain_unchanged=False,ae_frontend_unchanged=False,af_engine_unchanged=False,
                 ei_recording_predicate="(raw IQ[0x76]==1 OR IQ[0x6f]==22) AND Gamma in {3,4,5}",
                 ei_delta_q8={3:0x300,4:0x300,5:0x100},
                 ei_gain_site=0x802c1f20,ei_logical_sv_publications_unchanged=True,
                 movie_p_av_quantize_sites=[0x802e504c,0x802e5068],
                 cc_gamut_sites=[0x80385464,0x80386194],
                 pw_sharpness_slog=0xff6fd80a,
                 ae_frontend_compensation_sites=[0x802db714,0x802dbd90],
                 ae_frontend_effective_delta="min(max((frame_Sv_Q4-0x50)<<4,0),ei_delta_Q8)",
                 ae_logical_fp_normalized=True,ae_main_output_stock=True,
                 ae_auxiliary_target_path_unchanged=True,ae_compensation_flags_preserved=True,
                 af_caf_thresholds_stock=True,
                 af_pp_caf_corings_stock=False,
                 af_hpf_coring_stock=False,
                 af_paf_shading_stock=True,
                 af_retired_caf_threshold_sites=[0x802bb5f0,0x802bb6e4,0x802bef64,0x802bbf48,0x802bb080,0x80338524,0x80338790,0x804931f4,0x80498070,0x80498100],
                 af_retired_s3_caf_sites=[0x803420ec,0x8035ba5c,0x80368d20,0x8036c9b8,0x8036cac4,0x8036d0c8,0x8036d0d0,0x8036da4c,0x8036dcf0,0x8036e3e4,0x8036e46c,0x803bcb98,0x803bd9c4],
                 af_coring_native_target=0x803b5d1c,
                 af_caf_knee_stock_site=0x802bb6e4,
                 af_3aic_hw_sites=[0x802bd1dc,0x802bef90,0x800cc548,0x800cc280,0x8036c134,0x802bc264,0x802bc2d4],
                 af_3aic_weights_200c_2010={0:[0x004c004b,0x001e004b],1:[0x00980096,0x003c0096],3:[0x00ff00fc,0x006500fc]},
                 af_pp_caf_coring_sites=[0x803b64b4],
                 af_pp_caf_coring_s3_underflow_floor=6,
                 af_hpf_coring_sites=[0x803384f4,0x80338778],
                 af_s3_caf_threshold_sites=[],
                 af_iq76_commit_sites=[0x800cc280,0x800cc548],
                 af_rfsm_init_tail_site=0x8036c134,
                 af_retired_v15_sites=[0x8036981c,0x8036a1a8,0x8036a1d0,0x8036cf04,0x803bd9dc],
                 af_peak_lock_lifecycle_sites=[0x8036a4d0,0x8036a5b4,0x8036a5bc,0x8036a9d4,0x8036a9e8,0x8036ab80,0x8036bc5c,0x803bb9a8,0x803bba20,0x803c2ea8],
                 af_peak_lock_608_s3_requires_nxt=0x0130,
                 af_paf_hw_sites=[0x804923c0],
                 af_paf_mode_f_publisher_stock=0x80316bd0,
                 af_roughscan_firewall_sites=[],
                 af_observation_sites=[0x8036a4d0,0x8036a5b4,0x8036a9d4,0x8036a9e8,0x8036ab80],
                 af_physical_iso_20007_sites=[0x80337b28,0x803bc75c,0x803bcc64,0x803683fc,0x80368b50,0x8036de28,0x8036dee0,0x803604b8,0x80377cf8],
                 af_paf_ng_handoff_site=0x80341f64,
                 af_paf_ng_3s_guard_site=0x80341f64,
                 af_paf_ng_unlocked_ms={0:2999,1:600,3:300},
                 af_paf_zc_targets={0:[82,16],1:[41,8],3:[31,6]},
                 af_private_state_cave=[0x80010ff4,0x80010ff8,0x80010ffe,0x80010fff],
                 af_bss_untouched=[0x81dc2f30,0x81dc2f34,0x81dc2f38,0x81dc2f3c,0x81dc2f3e,0x81dc2f3f,0x81dc2f40],
                 af_sbrk_heap_base_untouched=0x81dc2f40,
                 af_logical_iso_unchanged=True,af_state_machine_unchanged=False,
                 af_statistics_multiplier_q8={3:610,4:610,5:256},
                 af_paf_multiplier_q8={3:2048,4:2048,5:512},
                 af_statistics_multiplier_scope="V16 S-Log AF remediation (s==0 Original & s==1 HLG 100.0% frozen): signed-9-bit 3AIC 3.359x ([252,255,252,101] <= +255 avoiding s9 wrap to [-8,-1,-8]) + linear *610/256 CAF (+0x0c..+0x1c,+0x24<=0x3fff,+0x28..+0x2c -> 8.005x; +0x20 AFCN unscaled; 100% stock PP_CAF SetKnee 0x802bb6e4; 100% stock CAF thresholds across all 13 retired V8-V11 sites) + private RWX cave tail state 0x80010ff4..0x80010fff (0x81dc2f30..0x81dc2f47 dlmalloc heap 100% untouched) + PAF Zc [82,16]/[41,8]/[31,6] + 100% stock RoughScan::Judge (0x803bd9dc retired), tryStartPafFrom10c (0x8036a1a8/d0 retired, 0x8036af44 retired), and Observation::IsPafZgShifted (0x8036cf04 retired) + obs_confirmed_arrival_s3 & obs_paf120_arrival_s3 (ModeF!=0 && cur_IIR1>=300) across all 5 confirmed arrival callers of 0x803697d4 (0x8036a4d0, 0x8036a5b4, 0x8036a9d4, 0x8036a9e8, 0x8036ab80; cur_IIR1>=300; 0x8036981c retired) + cf4_then_mark_locked s==3 non-lock + iq76_commit_sync s==3 Record-Stop clear + State 0x608 [RFSM+0x3c]==0x0130 && cur_IIR1>=300 peak-lock guard + stock 1.0x AF_SetCoring (0x803b64b4 underflow floor 6, 0x803b64cc stock) + 1.41-aligned Movie P physical Av (-ei_delta at 0x802e504c/5068) + physical sensor ISO max(100,ISO>>3) HPF_Coring calc (r1 & r4) & 9 gates (incl. 0x80337b28; 0x80368194 stays 100% stock) + 2000ms backoff reset",
                 af_caf_record_sites=[0x802bc264,0x802bc2d4],
                 af_caf_amplitude_offsets=[0x0c,0x10,0x14,0x18,0x1c,0x28,0x2c],
                 af_caf_unscaled_offsets=[0x20],
                 af_packed_regression_active_max=16383,
                 af_caf_packed_offset=0x24,af_caf_packed_ymax_max=0x3fff,af_caf_packed_component_max=0x3fff,
                 af_caf_packed_max_input_bits=16,af_caf_packed_min_input_bits=14,
                 af_caf_u32_saturation=True,af_caf_not_ready_unchanged=True,
                 af_paf_reader_sites=[0x80303c80,0x80303e38,0x80304068],
                 af_paf_finite_ceiling=0x1fffffff,af_paf_overflow_sentinel=0x7fffffff,
                 af_paf_evaluator_unchanged=True,af_paf_counts_ratios_unchanged=True,
                 af_caf_count_gain_laws_qualified=False,
                 af_statistics_hardware_transfer_qualified=False,
                 gain_epoch_frame_coherence_qualified=False,
                 ae_backend_only_iso_floor_and_ec=True,ae_backend_native_uxth=True,
                 sv_floor_original_zero_touch=True,
                 af_stock_selector_sites=[0x803385d0,0x80338874,0x80366964,0x803681a4],
                 af_numeric_iso_getter_stock=0x80335c54,
                 ev_physical_limit_sites=[0x802d3308,0x802de9e0],
                 ev_physical_upper_q4=0x30,ev_bag_on_unchanged=True,ev_limit_flags_preserved=True,
                 ev_video_context="BAG==0 AND unsigned(Gamma-3)<=2 AND (unsigned(ae_mode-15)<=4 OR raw IQ[0x76]==1 OR IQ[0x6f]==22)",
                 sv_floor_fields={"native_adjustment":0x26,"movie":0x28,"common":0x2c,"user_auto":0x48},
                 sv_floor_video_context="unsigned(ae_mode-15)<=4 OR raw IQ[0x76]==1 OR IQ[0x6f]==22",
                 sv_floor_result_join=0x802deaa8,sv_floor_result_signed=True,
                 movie_floor_dispatch_sites=[0x802dedb4,0x802df06c],
                 movie_maximum_policy="raise stale maxima only to floor; clamp P/A knees, not max+1EV",
                 movie_smart_range_key=0x148,movie_smart_range_userdata_id=0x15,
                 movie_smart_range_iq_id=0x4e,movie_smart_range_custom_gamma=[3,4,5],
                 movie_smart_range_reconciled_after_gamma_commit=True,
                 movie_smart_range_stock_stale_iq_self_healed=True,
                 movie_smart_range_repeat_stale_iq_self_healed=True,
                 movie_smart_range_stock_preference_normalization="shared_userspec[0x148]==1",
                 movie_smart_range_alt_mcb_on_site=0x80048d68,
                 movie_smart_range_direct_iq_clamped=True,
                 movie_smart_range_stale_iq_self_healed=True,
                 movie_smart_range_atomic_getter_site=0x802c3e40,
                 movie_smart_range_atomic_gamma_offset=0x2d4,
                 movie_smart_range_saved_preference_unchanged=True,
                 supplied_direct_reference_scan="bounded negative evidence, not proof of unused storage",
                 fresh_init_only="ROM mask3f copied on proven fresh CRT/backend initialization route",
                 warm_resume_qualified=False,camera_qualified=False,
                 native_iq_acceptance_proven=False,flashable=False,release_status="BLOCKED")
    return result,proof


def stage_corrected(stock,table,stale_guard=False):
    _,reference=stage_recording(stock,table)
    plan=[Patch(p["offset"],bytes.fromhex(p["old"]),bytes.fromhex(p["new"]),p["purpose"])
          for p in reference["patches"]]
    plan.append(Patch(0x390864,bytes.fromhex("8be7ffeb"),
                      arm_branch(0x80390864,0x8000d7ec,link=True),
                      "QEMU-discovered alternate recording getter also captures key bit"))
    if stale_guard:
        plan.extend([
            Patch(0x4cd10,bytes.fromhex("0030a0e3"),arm_branch(0x8004cd10,0x8000d830),
                  "guard stock Gamma sync only after successful custom-mode read"),
        ])
    result=apply(stock,plan);proof=verify(stock,result,plan)
    proof.update({key:value for key,value in reference.items() if key not in proof})
    proof.update(scope="six-mode component plus actual-QEMU alternate-path correction",
                 supplied_reference_sha256=reference["patched_sha256"],
                 supplied_reference_passes_matrix=False,
                 recording_capture_sites=[0x80390740,0x80390864],
                 stale_sync_guard=stale_guard,all_gamma_writers_mediated=False,race_free=False,
                 cave_range=[0x8000d610,0x8000d7d8+len(CORE)])
    return result,proof
