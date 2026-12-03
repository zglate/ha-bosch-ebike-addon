"""
Files from the bike: the few values the page shows, read from the statistic
and collected-data-set files the bike pushes over LBT (the ones the Flow app
forwards to Bosch unread).

There is no published schema. The field meanings come from decoding real
files against values the same bike reported over the message bus at the same
time (research: bosch/research/BIKE_FILES.md, kept outside this repo because
the sample files carry serial numbers). Only fields that matched exactly, or
that several independent checks support, are used here:

- drive-unit statistic (file address 0x3001): power-on time, time with motor
  help, distance with assist on / in OFF mode (these two add up to the
  odometer), distance per assist mode (adds up to the assist-on distance),
  and the motor-power histogram (its 0..750 W axis ends at the drive unit's
  750 W maximum; time at >= 100 W matches time with motor help to 0.4 %).
- battery statistic (0x0001): min/max temperature per sensor (signed
  milli-kelvin) and min/max voltage per cell group (mV).
- system snapshot (0x3802): stored issues per component (code, time, count).

Every reader returns None (or skips the part) when a file doesn't look as
expected: a firmware change must never break the bridge.
"""
from __future__ import annotations

import re
import struct

import protowire as pw

NAME_RE = re.compile(r"(\d+)_(\d+)(?:\.bin)?$")
DU_STATISTIC, BATTERY_STATISTIC, SNAPSHOT = 0x3001, 0x0001, 0x3802
MOTOR_POWER_HIST = 0x3109
# Battery temperature sensors read as cells: 1, 2 and 5 peak at 42-43 degC in
# the sample; 3 and 4 reach 83 and 90 degC, which looks like the electronics.
CELL_SENSORS = (1, 2, 5)
COMPONENTS = {11: "Drive unit", 12: "Display", 16: "Battery"}
MILLI_KELVIN_0C = 273150


def parse_name(name: str) -> tuple[int, int] | None:
    """'12289_1796074281.bin' -> (address 12289, unix time 1796074281)."""
    m = NAME_RE.search(name or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


# ── wire helpers ─────────────────────────────────────────────────────────────

def _first(fields, number: int, wire_type: int | None = None, default=None):
    for f in fields:
        if f.number == number and (wire_type is None or f.wire_type == wire_type):
            return f.value
    return default


def _all(fields, number: int) -> list[bytes]:
    return [f.value for f in fields if f.number == number and f.wire_type == 2]


def _sub(fields, number: int) -> list:
    b = _first(fields, number, 2)
    return pw.decode(b) if b is not None else []


def _packed(b: bytes | None) -> list[int]:
    out, pos = [], 0
    while b and pos < len(b):
        v, pos = pw.read_varint(b, pos)
        out.append(v)
    return out


def _f32(v: int) -> float:
    """Histogram limits are float32 bit patterns stored in varints."""
    return float(f"{struct.unpack('<f', struct.pack('<I', v & 0xFFFFFFFF))[0]:.7g}")


def _timestamp(b: bytes | None) -> int | None:
    """Bosch's Timestamp {1: sint64 Unix seconds}."""
    if b is None:
        return None
    v = _first(pw.decode(b), 1, 0)
    return pw.zigzag(v) if v is not None else None


def _period(header: list) -> list:
    return [_timestamp(_first(header, 1, 2)), _timestamp(_first(header, 2, 2))]


# ── drive unit ───────────────────────────────────────────────────────────────

def _motor_power(entries: list[bytes]) -> dict | None:
    """The 2-D motor-power histogram, summed over its second (unknown) axis:
    seconds per power band."""
    for e in entries:
        f = pw.decode(e)
        if _first(f, 1, 0) != MOTOR_POWER_HIST:
            continue
        body = _sub(f, 2)
        float_bits = _first(body, 7, 0) == 2
        num = _f32 if float_bits else (lambda v: v)
        widths = [num(v) for v in _packed(_first(body, 8, 2))]
        ny = len(_packed(_first(body, 9, 2)))
        counts = _packed(_first(body, 10, 2))
        nx = len(widths)
        if not nx or len(counts) != nx * ny:
            return None
        edges = [num(_first(body, 1, 0, 0))]
        for w in widths:
            edges.append(round(edges[-1] + w, 3))
        seconds = [sum(counts[iy * nx + ix] for iy in range(ny)) for ix in range(nx)]
        return {"edges": edges, "seconds": seconds}
    return None


def drive_unit(data: bytes) -> dict:
    top = pw.decode(data)
    usage = _sub(top, 6)
    modes = []
    for e in _all(_sub(usage, 10), 1):
        f = pw.decode(e)
        mode_id = _first(_sub(f, 1), 1, 2)
        modes.append({"id": mode_id.decode("ascii", "replace") if mode_id else None,
                      "m": _first(f, 2, 0, 0), "s": _first(f, 3, 0, 0)})
    hists = [e for n in range(9, 15) for e in _all(top, n)]
    return {"kind": "drive_unit", "period": _period(_sub(top, 1)),
            "power_on_s": _first(usage, 2, 0), "motor_s": _first(usage, 8, 0),
            "assist_m": _first(usage, 5, 0), "off_m": _first(usage, 6, 0),
            "modes": modes, "motor_power": _motor_power(hists)}


# ── battery ──────────────────────────────────────────────────────────────────

def battery(data: bytes) -> dict:
    block = _sub(pw.decode(data), 1)
    out = {"kind": "battery", "period": _period(_sub(block, 1))}
    temps = _sub(block, 10)
    lows, highs, others = [], [], []
    celsius = lambda mk: round((mk - MILLI_KELVIN_0C) / 1000, 1)
    for sensor in range(1, 16):
        f = _sub(temps, sensor)
        if not f:
            continue
        if sensor in CELL_SENSORS:
            lows.append(pw.zigzag(_first(f, 1, 0, 0)))
            highs.append(pw.zigzag(_first(f, 2, 0, 0)))
        else:
            others.append(celsius(pw.zigzag(_first(f, 2, 0, 0))))
    if lows:
        out["cell_temp_c"] = [celsius(min(lows)), celsius(max(highs))]
        out["other_sensor_max_c"] = others
    groups = [pw.decode(e) for e in _all(_sub(block, 14), 1)]
    if groups:
        tops = [_first(g, 2, 0, 0) for g in groups]
        bottoms = [_first(g, 1, 0, 0) for g in groups]
        out["cell_groups"] = len(groups)
        out["group_top_mv"] = [min(tops), max(tops)]
        out["group_bottom_mv"] = [min(bottoms), max(bottoms)]
    return out


# ── stored issues ────────────────────────────────────────────────────────────

def stored_issues(data: bytes) -> dict:
    """One snapshot record per stored issue; each issue sits in the component
    that raised it. Same code twice: the latest record wins."""
    found: dict[int, dict] = {}
    for record in _all(pw.decode(data), 1):
        snap = _sub(pw.decode(record), 1)
        for f in snap:
            if f.wire_type != 2 or f.number < 8:
                continue
            for e in _all(_sub(pw.decode(f.value), 8), 1):
                issue = pw.decode(e)
                code = _first(_sub(issue, 1), 1, 0)
                if code is None:
                    continue
                entry = {"code": code, "component": COMPONENTS.get(f.number, "Bike"),
                         "at": _timestamp(_first(issue, 2, 2)), "count": _first(issue, 3, 0, 0)}
                old = found.get(code)
                if old is None or (entry["at"] or 0) >= (old["at"] or 0):
                    found[code] = entry
    return {"kind": "issues", "issues": list(found.values())}


READERS = {DU_STATISTIC: drive_unit, BATTERY_STATISTIC: battery, SNAPSHOT: stored_issues}


def summarize(name: str, data: bytes) -> dict | None:
    """The page's values from one file, or None (unknown file, or not as expected)."""
    parsed = parse_name(name)
    reader = READERS.get(parsed[0]) if parsed else None
    if reader is None:
        return None
    try:
        out = reader(data)
    except (pw.DecodeError, ValueError, IndexError, TypeError, AttributeError, struct.error):
        return None
    out["file_t"] = parsed[1]
    return out


# ── for the page ─────────────────────────────────────────────────────────────

def mode_ids(active_modes) -> list[str]:
    """DriveUnit.activeAssistModes as decoded generically: each entry is the
    wrapper {1: "A100GAAAD0"} read as text ("\\n\\nA100GAAAD0"); keep the id."""
    out = []
    for item in active_modes if isinstance(active_modes, list) else []:
        m = re.search(r"[!-~]+$", item) if isinstance(item, str) else None
        if m:
            out.append(m.group(0))
    return out


def mode_names(active_modes, names) -> dict[str, str]:
    """Mode id -> the bike's own name. activeAssistModes and the name list
    (without OFF) come in the same order: ECO, TOUR+, eMTB, TURBO."""
    if not isinstance(names, list):
        return {}
    named = [n for n in names if isinstance(n, str) and n and n.upper() != "OFF"]
    ids = mode_ids(active_modes)
    return dict(zip(ids, named)) if len(ids) == len(named) else {}


def assist_split(modes: list, names: dict) -> list[dict]:
    """Share of the assisted distance per mode (modes never used left out)."""
    used = [m for m in modes or [] if (m.get("m") or 0) > 0]
    total = sum(m["m"] for m in used)
    if not total:
        return []
    out = [{"mode": names.get(m["id"], m["id"]), "km": round(m["m"] / 1000, 1),
            "pct": round(100 * m["m"] / total, 1)} for m in used]
    for entry, m in zip(out, used):
        if m.get("wh"):                       # read live: energy too
            entry["wh_per_km"] = round(m["wh"] / (m["m"] / 1000), 1)
    return out
