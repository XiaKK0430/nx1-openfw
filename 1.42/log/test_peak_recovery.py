"""Replay the captured CAF history at the native PeakCheck decision boundary."""

import pytest

from test_slog_caf_fix import EndToEndCafNative, MASTER, REGS, images, machine, u32, word, words

HISTORY = 0x81CAA440
STRIDE = 0x9F0
OBJ = 0x81E57000
AF_CFG = 0x81E53000
AF_BANK = 0x81E53100
AF_WORDS = 0x81E53200
RETURN_Z = AF_WORDS + 0x26 * 4
PEAK_CHECK = 0x10E
RESUME = 0x803BD99C
MOVIE = 0x81E58000
MOVIE_VTABLE = 0x81E58180

# Verified native ring slots 281..298 of clip_368 (SAM_2168): z, IIR1, IIR2, FIR3, Y.
BRIGHT = (
    (1292, 0, 4, 92597, 361469),
    (1299, 0, 3, 95451, 361416),
    (1305, 0, 3, 95155, 361337),
    (1339, 0, 5, 95226, 361487),
    (1404, 0, 3, 93607, 361467),
    (1480, 0, 4, 92543, 361279),
    (1557, 0, 3, 91763, 361522),
    (1633, 0, 3, 92708, 361382),
    (1709, 0, 2, 95132, 361204),
    (1786, 0, 7, 92170, 361172),
    (1862, 0, 3, 94335, 361276),
    (1938, 0, 5, 96473, 361995),
    (2015, 0, 10, 104619, 362362),
    (2091, 15809, 22875, 129239, 362207),
    (2167, 0, 8, 101609, 362098),
    (2210, 0, 5, 99160, 361619),
    (2250, 0, 5, 95753, 361608),
    (2313, 0, 5, 94700, 361410),
)

# Verified native ring slots 148..166 and 232..250 of clip_365 (SAM_2166).
DARK_FORWARD = (
    (1388, 2447, 2831, 8886, 47947),
    (1402, 2444, 2822, 8365, 48094),
    (1434, 2439, 2771, 8220, 47820),
    (1475, 2486, 2907, 8590, 48306),
    (1517, 2533, 2929, 8803, 48580),
    (1558, 2570, 2913, 10027, 48662),
    (1599, 2783, 3141, 9813, 49087),
    (1641, 2708, 3080, 9842, 48679),
    (1681, 2733, 3189, 8757, 49043),
    (1723, 2711, 3153, 8989, 48824),
    (1764, 2752, 3119, 8933, 49346),
    (1805, 2775, 3162, 9677, 49403),
    (1847, 2650, 3018, 9370, 48920),
    (1888, 2717, 3077, 8446, 49215),
    (1929, 2717, 3114, 8581, 49449),
    (1971, 2639, 3024, 8552, 49145),
    (2012, 2567, 2949, 8319, 49016),
    (2053, 2607, 2998, 8081, 49194),
    (2102, 2560, 2930, 8106, 49040),
)
DARK_REVERSE = (
    (2093, 2653, 3023, 7936, 49553),
    (2081, 2600, 2993, 8649, 48964),
    (2050, 2565, 2965, 8610, 49268),
    (2008, 2616, 3037, 8274, 49348),
    (1966, 2679, 3053, 8692, 49283),
    (1926, 2641, 2977, 8032, 49340),
    (1884, 2767, 3147, 8463, 49276),
    (1842, 2704, 3087, 8610, 49207),
    (1801, 2697, 3110, 9008, 49220),
    (1759, 2684, 3132, 8984, 49027),
    (1718, 2818, 3256, 8918, 49179),
    (1677, 2726, 3133, 9223, 48890),
    (1635, 2671, 3073, 9026, 48880),
    (1594, 2583, 2979, 9645, 48785),
    (1553, 2598, 2953, 8556, 48434),
    (1511, 2554, 2955, 8963, 48222),
    (1470, 2509, 2873, 8652, 48308),
    (1429, 2422, 2784, 8659, 48251),
    (1382, 2440, 2793, 9065, 48568),
)

# Committed S-Log2 clip_371 (SAM_2172), native slots 64..95 and 160..196.
# Each pair contains a native wait (0x608) between two passes.
FAINT_DARK_FIRST = (
    (1601, 825, 1234, 20340, 33946),
    (1614, 828, 1215, 19895, 34284),
    (1651, 825, 1172, 20042, 34125),
    (1698, 895, 1270, 19951, 34426),
    (1747, 875, 1288, 19758, 34460),
    (1794, 863, 1249, 21470, 34294),
    (1842, 850, 1256, 18659, 34705),
    (1890, 867, 1241, 19859, 34549),
    (1938, 848, 1247, 20181, 34431),
    (1985, 856, 1286, 19699, 34406),
    (2033, 818, 1224, 19967, 34329),
    (2080, 816, 1204, 20113, 34573),
    (2155, 831, 1200, 20213, 34278),
    (2155, 814, 1225, 18729, 34622),
    (2146, 748, 1173, 19768, 34281),
    (2133, 782, 1230, 19217, 34370),
    (2097, 819, 1214, 20436, 34411),
    (2050, 759, 1171, 20132, 34277),
    (2004, 828, 1241, 19907, 34226),
    (1958, 805, 1219, 19968, 34268),
    (1909, 848, 1247, 19784, 34637),
    (1861, 834, 1253, 19304, 34454),
    (1813, 866, 1285, 20087, 34218),
    (1765, 823, 1254, 20489, 34202),
    (1717, 815, 1227, 19858, 33957),
    (1671, 848, 1252, 19246, 34104),
    (1623, 802, 1227, 20041, 34159),
    (1575, 779, 1211, 20829, 33996),
    (1527, 739, 1175, 19537, 33859),
    (1479, 769, 1136, 19584, 33987),
    (1432, 763, 1179, 20385, 34024),
    (1361, 671, 1091, 21012, 33542),
)

FAINT_DARK_SECOND = (
    (1385, 726, 1161, 18868, 33358),
    (1398, 739, 1160, 20280, 33243),
    (1434, 734, 1150, 20270, 33486),
    (1481, 696, 1116, 20253, 33529),
    (1529, 720, 1142, 19558, 33307),
    (1577, 736, 1163, 21221, 33351),
    (1625, 741, 1174, 21322, 33474),
    (1674, 780, 1212, 21732, 33608),
    (1721, 823, 1232, 20797, 33883),
    (1769, 823, 1238, 19556, 34068),
    (1817, 774, 1183, 20307, 33754),
    (1864, 835, 1211, 20599, 33627),
    (1912, 787, 1211, 21754, 33621),
    (1959, 797, 1196, 21485, 33837),
    (2007, 757, 1193, 20902, 33784),
    (2054, 737, 1191, 20665, 33831),
    (2102, 759, 1178, 21086, 33755),
    (2154, 760, 1194, 20717, 33770),
    (2154, 789, 1212, 19582, 33949),
    (2146, 770, 1218, 20444, 33834),
    (2132, 744, 1174, 20210, 34036),
    (2096, 730, 1132, 19671, 33875),
    (2050, 775, 1230, 19741, 33919),
    (2004, 799, 1199, 20631, 33969),
    (1957, 780, 1193, 20006, 33706),
    (1909, 783, 1204, 21228, 33905),
    (1861, 760, 1197, 20617, 33881),
    (1813, 770, 1196, 20197, 33831),
    (1765, 851, 1288, 19075, 34050),
    (1717, 775, 1187, 21441, 33655),
    (1670, 815, 1244, 20862, 33671),
    (1623, 749, 1180, 21105, 33460),
    (1575, 766, 1193, 19482, 33684),
    (1527, 768, 1178, 19919, 33397),
    (1479, 740, 1134, 18991, 33607),
    (1431, 734, 1162, 21891, 33190),
    (1361, 694, 1122, 19758, 33250),
)


def replay(image, frames, *, rc=0, gamma=3, app=22, rec=1, phase=0, roi=0,
           first=292, sweep_frames=None, boundaries=(1280, 2420), old_state_slot=None,
           frames_written=300, split_publication=False, bank_present=True, native=None,
           turn=None, af_iso=6400):
    n = native if native is not None else machine(image, gamma=gamma, app=app, recording=rec)
    m = n.mu
    n.af_properties[0x60062] = roi
    n.af_properties[0x20007] = af_iso
    word(m, AF_CFG + 0x1C, AF_BANK)
    word(m, AF_BANK + 8, 0x98 if bank_present else 0)
    word(m, AF_BANK + 0x14, AF_WORDS)
    word(m, RETURN_Z, 1705)
    for offset, value in ((0x60, 1), (0x64, 0), (0xC64, boundaries[0]), (0xC70, boundaries[1])):
        word(m, MASTER + offset, value)
    word(m, OBJ + 0x08, AF_CFG)
    word(m, OBJ + 0x0C, HISTORY)
    word(m, OBJ + 0xD4, len(frames) if sweep_frames is None else sweep_frames)
    word(m, OBJ + 0xE8, phase)
    for i, (z, i1, i2, f3, y) in enumerate(frames):
        state = 0x110 if i == old_state_slot else PEAK_CHECK
        if i == turn:
            state = 0x608
        slot = (first + i) % 300
        m.mem_write(HISTORY + slot * STRIDE + 0x18, words(z, z, state, 1, 0, i1, i2, f3, y))
    head = (first + len(frames) - 1) % 300
    m.mem_write(HISTORY + 4, words(head, frames_written, (head - 1) % 300 if split_publication else head))
    m.reg_write(REGS[0], rc)
    m.reg_write(REGS[4], OBJ)
    saved = [m.reg_read(reg) for reg in REGS[4:12]]
    sp = m.reg_read(REGS[13])
    assert n.run(0x803BD998, RESUME, count=10_000) == RESUME
    assert [m.reg_read(reg) for reg in REGS[4:12]] == saved
    assert m.reg_read(REGS[13]) == sp
    assert m.mem_read(OBJ + 0x38, 1)[0] == m.reg_read(REGS[0])
    return m.reg_read(REGS[0]), u32(m, RETURN_Z)


@pytest.mark.parametrize("trace,rc,mode,z", (
    (BRIGHT, 0, 3, 2091),
    (DARK_FORWARD, 5, 4, 1681),
    (DARK_REVERSE, 10, 4, 1718),
))
def test_missing_native_confirmation_recovers_logged_peaks(images, trace, rc, mode, z):
    assert replay(images[1], trace, rc=rc, gamma=mode) == (19, z)


@pytest.mark.parametrize("kwargs,rc", (
    ({"gamma": 0}, 0), ({"gamma": 5}, 0), ({"app": 2, "rec": 0}, 0),
    ({"phase": 2}, 0), ({"rc": 20}, 20), ({"rc": 19}, 19), ({"roi": 1}, 0),
    ({"old_state_slot": 14}, 0), ({"sweep_frames": 4}, 0),
    ({"frames_written": 4}, 0), ({"split_publication": True}, 0),
    ({"bank_present": False}, 0),
    ({"boundaries": (1280, 2080)}, 0),
))
def test_preserves_native_decision_if_peak_recovery_is_inapplicable(images, kwargs, rc):
    assert replay(images[1], BRIGHT, **kwargs) == (rc, 1705)


@pytest.mark.parametrize("trace", (
    BRIGHT[:14],  # Still rising/at the endpoint: no observed fall.
    tuple((z, 2500, 2950, f3, y) for z, _, _, f3, y in BRIGHT),
    tuple((z, i1, i2, f3, y * (2 if z >= 2091 else 1)) for z, i1, i2, f3, y in BRIGHT),
    tuple((1705, i1, i2, f3, y) for _, i1, i2, f3, y in BRIGHT),
    BRIGHT[:14] + BRIGHT[11:5:-1],  # Reversal before the peak was bracketed on the far side.
    tuple((z, i1, i2, 94_000, y) for z, i1, i2, _, y in BRIGHT),
    tuple((z, 2500, 2950 + (400 if z == 1681 else 0), 9000, y)
          for z, _, _, _, y in DARK_FORWARD),
))
def test_motion_fir_noise_and_unbracketed_or_transient_samples_do_not_move_lens(images, trace):
    assert replay(images[1], trace, rc=10) == (10, 1705)


# Faster SAM_2179-shaped double pass (7 Pass-1 pts from Z_start=1651 + 1 wait + 12 Pass-2 pts = 19 PeakCheck evals < 21).
FAINT_DARK_NEAR_START_19 = (
    FAINT_DARK_FIRST[2], FAINT_DARK_FIRST[3], FAINT_DARK_FIRST[4], FAINT_DARK_FIRST[5],
    FAINT_DARK_FIRST[10], FAINT_DARK_FIRST[11], FAINT_DARK_FIRST[12],
    FAINT_DARK_FIRST[13],  # 0x608 wait at 2155 (idx 7)
    FAINT_DARK_FIRST[14], FAINT_DARK_FIRST[15], FAINT_DARK_FIRST[17], FAINT_DARK_FIRST[19],
    FAINT_DARK_FIRST[21], FAINT_DARK_FIRST[22], FAINT_DARK_FIRST[23], FAINT_DARK_FIRST[24],
    FAINT_DARK_FIRST[26], FAINT_DARK_FIRST[29], FAINT_DARK_FIRST[30], FAINT_DARK_FIRST[31],
)


@pytest.mark.parametrize("trace,turn,gamma,rc", (
    (FAINT_DARK_FIRST, 13, 3, 0),
    (FAINT_DARK_SECOND, 18, 4, 5),
    (FAINT_DARK_FIRST[2:], 11, 3, 4),
    (FAINT_DARK_NEAR_START_19, 7, 3, 4),
))
def test_faint_peak_repeated_across_native_reversal_reaches_fine_af(images, trace, turn, gamma, rc):
    result, z = replay(images[1], trace, turn=turn, gamma=gamma, rc=rc,
                       sweep_frames=len(trace) - 1, boundaries=(1360, 2157))
    assert result == 19
    assert 1700 <= z <= 1794  # Both passes see structure here; the stock pair peaks at 1752/1766.
    assert z in {sample[0] for sample in trace[turn + 1:]}


def test_unbracketed_single_step_start_does_not_recover_faint_peak(images):
    # Starting only 1 step from the peak leaves zero pre-peak flank sample outside the 3-point window.
    unbracketed = FAINT_DARK_FIRST[3:]
    assert replay(images[1], unbracketed, turn=10, rc=4,
                  sweep_frames=len(unbracketed) - 1, boundaries=(1360, 2157)) == (4, 1705)


@pytest.mark.parametrize("opts", (
    {"sweep_frames": 18},  # The corroborating sweep would lie outside this native attempt.
    {"turn": None},
    {"old_state_slot": 13},
    {"phase": 2},
    {"gamma": 0},
    {"af_iso": 8000},
))
def test_faint_peak_cannot_borrow_confirmation_from_an_ineligible_sweep(images, opts):
    assert replay(images[1], FAINT_DARK_SECOND, rc=5, **({"turn": 18} | opts)) == (5, 1705)


def test_faint_peaks_at_disagreeing_positions_do_not_dispatch_drive(images):
    # Keep the second pass's exposure and endpoints, shift the first pass's detail
    # out of the region that the second pass independently corroborates.
    first = FAINT_DARK_SECOND[:18]
    moved = tuple((z, *first[max(0, i - 4)][1:3], f3, y)
                  for i, (z, _, _, f3, y) in enumerate(first))
    assert replay(images[1], moved + FAINT_DARK_SECOND[18:], rc=5, turn=18) == (5, 1705)


class MovieDriveReplay(EndToEndCafNative):
    def _code(self, m, address, size, user):
        if address == 0x80335C54 and m.reg_read(REGS[1]) == 0x60026:
            return  # Read the position from the actual native property bank.
        if address == 0x8033EDF8:
            self.event("lens-drive-boundary")
            self.ret()
        else:
            super()._code(m, address, size, user)


def test_native_dispatch_uses_recovered_z_and_enters_confirmation(images):
    for trace, rc, turn, expected_z in (
        (BRIGHT, 0, None, (2091, 2091)), (DARK_REVERSE, 10, None, (1718, 1718)),
        (FAINT_DARK_SECOND, 5, 18, (1700, 1794)),
    ):
        n = MovieDriveReplay(images[1], gamma=3, recording=1, app=22, guard=1)
        decision, z = replay(images[1], trace, rc=rc, turn=turn, native=n,
                             sweep_frames=len(trace) - (turn is not None))
        assert decision == 19 and expected_z[0] <= z <= expected_z[1]
        m = n.mu
        n.set_state_boundary = True
        n.af_properties.update({0x40012: 0, 0x1000A: 1, 0x60005: 40})
        for offset, value in ((0, MOVIE_VTABLE), (4, HISTORY), (8, AF_CFG), (0x38, PEAK_CHECK)):
            word(m, MOVIE + offset, value)
        word(m, MOVIE_VTABLE + 0x2C, 0x8033ECB4)
        m.reg_write(REGS[4], MOVIE)
        m.reg_write(REGS[5], m.reg_read(REGS[0]))
        assert n.run(0x8036B484, 0x8036B570, count=10_000) == 0x8036B570
        assert [e["args"][3] for e in n.events if e["name"] == "lens-drive-boundary"] == [z]
        assert [e["args"][1] for e in n.events if e["name"] == "native-SetStateNext-entry"] == [0x608, 0x10F]
