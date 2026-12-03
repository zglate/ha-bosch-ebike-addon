"""Files from the bike: the page's values, from synthetic files laid out like
the real ones (field numbers from bosch/research; the real samples carry
serial numbers and stay out of the repo)."""
import struct

from protobuf_helpers import field, raw_field, varint

import bikefiles
import faults


def msg(number: int, payload: bytes) -> bytes:
    return raw_field(number, 2, varint(len(payload)) + payload)


def text(number: int, s: str) -> bytes:
    return msg(number, s.encode())


def zz(v: int) -> int:
    return (v << 1) ^ (v >> 63)


def stamp(number: int, unix: int) -> bytes:
    return msg(number, field(1, zz(unix)))


def packed(number: int, values) -> bytes:
    return msg(number, b"".join(varint(v) for v in values))


def f32(x: float) -> int:
    return struct.unpack("<I", struct.pack("<f", x))[0]


def mode(mode_id: str, metres: int, seconds: int) -> bytes:
    return msg(1, msg(1, text(1, mode_id)) + field(2, metres) + field(3, seconds))


POWER_W = [100, 100, 100, 100, 100, 75, 75, 50, 50]          # widths: 0..750 W
POWER_COUNTS = [                                             # 2 rows of the second axis
    [1000, 80, 50, 40, 40, 20, 10, 3, 0],
    [366, 6, 7, 1, 2, 2, 1, 0, 48]]


def du_file() -> bytes:
    header = stamp(1, 1793491200) + stamp(2, 1796074279) + text(4, "EB1110000E")
    usage = (field(2, 188067) + field(5, 152237) + field(6, 378) + field(8, 26221)
             + msg(10, mode("A100GAAAD0", 1440, 4825) + mode("A100GAAAF0", 14485, 12468)
                   + mode("A100GAAAE0", 62756, 27883) + mode("A100GAAAA0", 73556, 23825)
                   + mode("A100G0AUTO", 0, 0)))
    power = (field(1, f32(0)) + field(3, f32(750)) + field(7, 2)
             + packed(8, [f32(w) for w in POWER_W]) + packed(9, [f32(60), f32(60)])
             + packed(10, [c for row in POWER_COUNTS for c in row]))
    other = field(1, 0x3118) + msg(2, field(1, f32(0)) + packed(7, [5, 6]))
    return (msg(1, header) + msg(6, usage) + msg(9, field(1, 0x3101))
            + msg(9, field(1, bikefiles.MOTOR_POWER_HIST) + msg(2, power)) + msg(13, other))


def mk(celsius: float) -> int:
    return zz(round(celsius * 1000) + bikefiles.MILLI_KELVIN_0C)


def battery_file() -> bytes:
    temps = b"".join(msg(s, field(1, mk(lo)) + field(2, mk(hi))) for s, (lo, hi) in
                     enumerate([(11.4, 41.9), (7.4, 42.9), (11.2, 82.9), (7.5, 90.2), (9.7, 42.0)], 1))
    groups = b"".join(msg(1, field(1, lo) + field(2, hi)) for lo, hi in
                      [(2740, 4209), (2820, 4217), (2790, 4212)])
    block = msg(1, stamp(1, 1793913191) + stamp(2, 1796074282)) + msg(10, temps) + msg(14, groups)
    return msg(1, block)


def issue(code: int, unix: int, count: int) -> bytes:
    return msg(8, msg(1, msg(1, field(1, code)) + stamp(2, unix) + field(3, count)))


def snapshot_file() -> bytes:
    rc = msg(12, text(1, "BRC3200") + issue(0x112001, 1796067727, 1) + field(9, 2))
    du = msg(11, text(1, "BDU3840") + issue(0x540002, 1795991191, 4) + field(9, 2))
    head = stamp(1, 1796067745) + text(2, "LTP-LTP-NORCO") + field(5, 2850)
    return msg(1, msg(1, head + rc)) + msg(1, msg(1, head + du))


def test_the_name_gives_the_address_and_time():
    assert bikefiles.parse_name("12289_1796074281.bin") == (12289, 1796074281)
    assert bikefiles.parse_name("statistic__1_1796074284.bin") == (1, 1796074284)
    assert bikefiles.parse_name("foldercontent") is None


def test_drive_unit_usage_modes_and_motor_power():
    out = bikefiles.summarize("12289_1796074281.bin", du_file())
    assert out["kind"] == "drive_unit" and out["file_t"] == 1796074281
    assert out["period"] == [1793491200, 1796074279]
    assert (out["power_on_s"], out["motor_s"], out["assist_m"], out["off_m"]) == (
        188067, 26221, 152237, 378)
    assert sum(m["m"] for m in out["modes"]) == out["assist_m"]
    assert out["modes"][3] == {"id": "A100GAAAA0", "m": 73556, "s": 23825}
    power = out["motor_power"]
    assert power["edges"] == [0, 100, 200, 300, 400, 500, 575, 650, 700, 750]
    assert power["seconds"] == [a + b for a, b in zip(*POWER_COUNTS)]
    assert power["seconds"][-1] == 48                       # at full power


def test_battery_cells_use_the_cool_sensors_and_group_maxima():
    out = bikefiles.summarize("1_1796074284.bin", battery_file())
    assert out["cell_temp_c"] == [7.4, 42.9]                # sensors 3 and 4 (83, 90) apart
    assert out["other_sensor_max_c"] == [82.9, 90.2]
    assert out["group_top_mv"] == [4209, 4217] and out["group_bottom_mv"] == [2740, 2820]
    assert out["cell_groups"] == 3


def test_stored_issues_per_component_with_bosch_text():
    out = bikefiles.summarize("14338_1796067728.bin", snapshot_file())
    got = {i["code"]: i for i in out["issues"]}
    assert got[0x540002] == {"code": 0x540002, "component": "Drive unit",
                             "at": 1795991191, "count": 4}
    assert got[0x112001]["component"] == "Display"
    info = faults.find(0x540002)[0]
    assert info["code"] == "540002" and info["ignorable"] is True


def test_files_not_used_or_not_as_expected_give_nothing():
    assert bikefiles.summarize("14346_1796074225.bin", b"\x0a\x02\x30\x01") is None  # button log
    assert bikefiles.summarize("12289_1.bin", b"\xff\xff\xff") is None
    assert bikefiles.summarize("1_1.bin", b"") == {"kind": "battery", "period": [None, None],
                                                    "file_t": 1}


def test_mode_ids_pair_with_the_bikes_names_in_order():
    active = ["\n\nA100GAAAD0", "\n\nA100GAAAF0", "\n\nA100GAAAE0", "\n\nA100GAAAA0"]
    names = bikefiles.mode_names(active, ["OFF", "ECO", "TOUR+", "eMTB", "TURBO"])
    assert names == {"A100GAAAD0": "ECO", "A100GAAAF0": "TOUR+", "A100GAAAE0": "eMTB",
                     "A100GAAAA0": "TURBO"}
    assert bikefiles.mode_names(active[:3], ["OFF", "ECO", "TOUR+", "eMTB", "TURBO"]) == {}
    split = bikefiles.assist_split(bikefiles.summarize("12289_1.bin", du_file())["modes"], names)
    assert [(s["mode"], round(s["pct"])) for s in split] == [
        ("ECO", 1), ("TOUR+", 10), ("eMTB", 41), ("TURBO", 48)]
    assert split[3]["km"] == 73.6
