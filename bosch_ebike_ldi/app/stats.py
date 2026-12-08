"""
Charging and riding history for the page: how long charges take, what a ride
used, Wh per km, what a full battery is good for. Pure Python.

Fed with samples (time, charge %, charger connected, odometer km) from the
live data and full readings. A real bike streams live data for the whole
charge (10 % -> 100 % in 4 h 25 min, 19-20 Nov), so charges are seen
start to finish; rides are what happened between unplugging and the next
plug-in (odometer and charge difference).

The history dict is stored in the add-on's state file:
  last      latest known values {t, soc, charger, km}
  cur       charge in progress {start_t, start_soc, start_km, last_t, last_soc, last_km, full_t}
  anchor    battery state when last unplugged {t, soc, km}
  sessions  finished charges [{start_t, start_soc, end_t, end_soc, full}]   (newest last)
  rides     between charges [{from_t, to_t, km, used_pct}]                  (newest last)
"""
from __future__ import annotations

KEEP = 30                     # sessions / rides kept
MIN_SESSION_PCT = 5           # a charge must add at least this much to count
MIN_RIDE_KM = 1.0             # rides shorter than this don't count for Wh/km


FRESH_SEC = 180              # a value is "current" for this long
PENDING_SEC = 300            # values of a plug-in may arrive this long after it


TRIP_JITTER_KM = 0.02         # odometer change below this is not movement
TRIP_END_SEC = 600            # standing still this long (or plugging in) ends a ride
TRIP_SOC_WAIT_SEC = 300       # the charge at the end may arrive this long after


def update(h: dict, t: float, soc=None, charger=None, km=None) -> bool:
    """Feed one sample. Returns True when a charge or ride was opened/closed
    (worth saving right away)."""
    trips = _trips(h, t, soc, charger, km)
    return _charges(h, t, soc, charger, km) or trips


def _trips(h: dict, t: float, soc, charger, km) -> bool:
    """Rides as odometer gained between two sightings of the bike (live data
    or readings), whether or not it was charged in between. A ride starts at
    the last sighting before the odometer moved and ends when the bike stands
    still for TRIP_END_SEC or is plugged in. The time between sightings is
    time away, not riding time (that comes from the bike's activity)."""
    seen = h.setdefault("seen", {})          # last odometer sighting {t, km, soc}
    trip = h.get("trip")
    changed = False
    before = (seen.get("soc"), seen.get("soc_t", -1e18))   # the charge before this sample
    if soc is not None:
        seen["soc"], seen["soc_t"] = soc, t
        if trip and trip.get("end_soc") is None and trip.get("closed_t") \
                and t - trip["closed_t"] <= TRIP_SOC_WAIT_SEC:
            trip["end_soc"] = soc
    if km is not None:
        last_km = seen.get("km")
        if last_km is not None and km > last_km + TRIP_JITTER_KM:
            if trip is None or trip.get("closed_t"):
                if trip is not None:
                    _finish_trip(h)
                fresh = before[0] if before[1] >= seen.get("t", 0) - 120 else None
                h["trip"] = trip = {"from_t": seen.get("t", t), "from_km": last_km,
                                    "from_soc": fresh}
                changed = True
            trip["to_t"], trip["to_km"] = t, km
        elif trip and not trip.get("closed_t") and abs(km - (last_km or km)) <= TRIP_JITTER_KM \
                and (charger or t - trip.get("to_t", t) >= TRIP_END_SEC):
            trip["closed_t"] = t
            changed = True
        seen["km"], seen["t"] = km, t
    if trip and not trip.get("closed_t") and charger and trip.get("to_t"):
        trip["closed_t"] = t
        changed = True
    if trip and trip.get("closed_t"):
        if soc is not None and trip.get("end_soc") is None and t - trip["closed_t"] <= TRIP_SOC_WAIT_SEC:
            trip["end_soc"] = soc
        if trip.get("end_soc") is not None or t - trip["closed_t"] > TRIP_SOC_WAIT_SEC:
            _finish_trip(h)
            changed = True
    return changed


def _finish_trip(h: dict) -> None:
    trip = h.pop("trip", None)
    if not trip or trip.get("to_km") is None:
        return
    used = (trip["from_soc"] - trip["end_soc"]) \
        if trip.get("from_soc") is not None and trip.get("end_soc") is not None else None
    h.setdefault("trips", []).append({
        "from_t": trip["from_t"], "to_t": trip["to_t"],
        "from_km": trip["from_km"], "to_km": trip["to_km"],
        "km": round(trip["to_km"] - trip["from_km"], 2),
        "used_pct": round(used, 1) if used is not None else None})
    h["trips"] = h["trips"][-KEEP:]


def _charges(h: dict, t: float, soc=None, charger=None, km=None) -> bool:
    """Charges, and rides between unplugging and the next plug-in (for Wh/km).

    A full reading delivers charge, charger and odometer as separate values,
    "charger connected" sometimes first; so a plug-in takes the charge and
    odometer that arrive within PENDING_SEC, not the stale ones from before
    the ride.
    """
    last = h.setdefault("last", {})
    for key, value in (("soc", soc), ("charger", charger), ("km", km)):
        if value is not None:
            last[key], last[f"{key}_t"] = value, t
    last["t"] = t
    fresh = {k: last.get(k) if last.get(f"{k}_t", -1e18) >= t - FRESH_SEC else None
             for k in ("soc", "km")}
    soc_now, km_now, charger = last.get("soc"), last.get("km"), last.get("charger")
    cur = h.get("cur")
    changed = False

    if charger and cur is not None and soc is not None and cur.get("last_soc") is not None \
            and soc < cur["last_soc"] - 5:
        # Lower than when we last saw it on the charger: it was unplugged,
        # ridden and plugged in again while we weren't watching.
        h["anchor"] = {"t": cur["last_t"], "soc": cur.get("last_soc"), "km": cur.get("last_km")}
        _close(h, cur["last_t"], cur.get("last_km"), keep_anchor=True)
        cur, changed = None, True

    if charger:
        if cur is None:
            h["cur"] = cur = {"start_t": t, "start_soc": fresh["soc"], "start_km": fresh["km"],
                              "last_t": t, "last_soc": soc_now, "last_km": km_now,
                              "full_t": t if fresh["soc"] is not None and fresh["soc"] >= 100
                              else None, "ride_pending": h.get("anchor") is not None}
            changed = True
        else:
            cur["last_t"] = t
            if km is not None:
                cur["last_km"] = km
            if soc is not None:
                cur["last_soc"] = soc
                if soc >= 100 and not cur.get("full_t"):
                    cur["full_t"] = t
                    changed = True
        # Values of the plug-in itself, arriving a moment after it.
        if t - cur["start_t"] <= PENDING_SEC:
            if cur.get("start_soc") is None and soc is not None:
                cur["start_soc"] = soc
            if cur.get("start_km") is None and km is not None:
                cur["start_km"] = km
        if cur.get("ride_pending") and (
                (cur.get("start_km") is not None and cur.get("start_soc") is not None)
                or t - cur["start_t"] > PENDING_SEC):
            cur["ride_pending"] = False
            changed |= _add_ride(h, cur)
        return changed

    if charger is False:
        if cur is not None:
            _close(h, t, fresh["km"] if fresh["km"] is not None else cur.get("last_km"))
            return True
        anchor = h.get("anchor")
        if anchor is None:
            h["anchor"] = {"t": t, "soc": fresh["soc"], "km": fresh["km"]}
            return True
        if t - anchor["t"] <= PENDING_SEC:          # the unplug's own values, a moment later
            if anchor.get("km") is None and km is not None:
                anchor["km"] = km
            if anchor.get("soc") is None and soc is not None:
                anchor["soc"] = soc
    return changed


def _add_ride(h: dict, cur: dict) -> bool:
    anchor = h.get("anchor")
    if not anchor or anchor.get("km") is None or cur.get("start_km") is None:
        return False
    used = (anchor["soc"] - cur["start_soc"]) if anchor.get("soc") is not None \
        and cur.get("start_soc") is not None else None
    ride = {"from_t": anchor["t"], "to_t": cur["start_t"],
            "km": round(cur["start_km"] - anchor["km"], 2),
            "used_pct": round(used, 1) if used is not None else None}
    if ride["km"] > 0.05 or (used or 0) > 0:
        h.setdefault("rides", []).append(ride)
        h["rides"] = h["rides"][-KEEP:]
        return True
    return False


def _close(h: dict, t: float, km, keep_anchor: bool = False) -> None:
    cur = h.pop("cur")
    end_t = cur.get("full_t") or cur["last_t"]
    end_soc = 100 if cur.get("full_t") else cur.get("last_soc")
    if cur.get("start_soc") is not None and end_soc is not None \
            and end_soc - cur["start_soc"] >= MIN_SESSION_PCT:
        h.setdefault("sessions", []).append({
            "start_t": cur["start_t"], "start_soc": cur["start_soc"], "end_t": end_t,
            "end_soc": end_soc, "full": bool(cur.get("full_t"))})
        h["sessions"] = h["sessions"][-KEEP:]
    if not keep_anchor:
        h["anchor"] = {"t": t, "soc": cur.get("last_soc"),
                       "km": km if km is not None else cur.get("last_km")}


def summary(h: dict, usable_wh=None) -> dict:
    """What the page shows. Missing values are None (not enough history)."""
    sessions = [s for s in h.get("sessions", []) if s["end_t"] > s["start_t"]]
    cur = h.get("cur")
    if cur and cur.get("full_t") and cur.get("start_soc") is not None \
            and 100 - cur["start_soc"] >= MIN_SESSION_PCT and cur["full_t"] > cur["start_t"]:
        sessions = sessions + [{"start_t": cur["start_t"], "start_soc": cur["start_soc"],
                                "end_t": cur["full_t"], "end_soc": 100, "full": True}]
    rate = None                                   # % per hour, over real charges
    pct = sum(s["end_soc"] - s["start_soc"] for s in sessions)
    hours = sum((s["end_t"] - s["start_t"]) / 3600 for s in sessions)
    if hours >= 0.3 and pct > 0:
        rate = pct / hours
    last_charge = sessions[-1] if sessions else None
    charging = None
    if cur is not None:
        soc = cur.get("last_soc")
        charging = {"since_t": cur["start_t"], "start_soc": cur.get("start_soc"), "soc": soc,
                    "full": bool(cur.get("full_t")),
                    "minutes_to_full": round((100 - soc) / rate * 60)
                    if rate and soc is not None and soc < 100 else None}
    rides = h.get("rides", [])
    last_ride = dict(rides[-1]) if rides else None
    if last_ride and usable_wh and last_ride.get("used_pct") is not None:
        last_ride["wh"] = round(last_ride["used_pct"] / 100 * usable_wh)
        if last_ride["km"] >= MIN_RIDE_KM:
            last_ride["wh_per_km"] = round(last_ride["wh"] / last_ride["km"], 1)
    counted = [r for r in rides if r["km"] >= MIN_RIDE_KM and r.get("used_pct")]
    wh_per_km = None
    if usable_wh and counted:
        wh_per_km = sum(r["used_pct"] / 100 * usable_wh for r in counted) / sum(
            r["km"] for r in counted)
    recent = []
    open_trip = h.get("trip")
    if open_trip and open_trip.get("to_t"):          # just back, not settled yet
        seen = h.get("seen") or {}
        now_soc = open_trip.get("end_soc", seen.get("soc"))
        used = (open_trip["from_soc"] - now_soc) if open_trip.get("from_soc") is not None \
            and now_soc is not None else None
        r = {"from_t": open_trip["from_t"], "to_t": open_trip["to_t"],
             "from_km": open_trip["from_km"], "to_km": open_trip["to_km"],
             "km": round(open_trip["to_km"] - open_trip["from_km"], 2),
             "used_pct": round(used, 1) if used is not None else None, "open": True}
        if usable_wh and used is not None:
            r["wh"] = round(used / 100 * usable_wh)
        recent.append(r)
    for trip in reversed(h.get("trips", [])[-(3 - len(recent)):]):
        r = dict(trip)
        if usable_wh and r.get("used_pct") is not None:
            r["wh"] = round(r["used_pct"] / 100 * usable_wh)
        recent.append(r)
    return {
        "recent_rides": recent,
        "last_charge": last_charge and {**last_charge, "minutes": round(
            (last_charge["end_t"] - last_charge["start_t"]) / 60)},
        "full_charge_minutes": round(100 / rate * 60) if rate else None,
        "charging": charging,
        "last_ride": last_ride,
        "wh_per_km": round(wh_per_km, 1) if wh_per_km else None,
        "range_full_km": round(usable_wh / wh_per_km) if wh_per_km and usable_wh else None,
        "charges": len(sessions),
        "rides": len(rides),
        "km_recorded": round(sum(r["km"] for r in rides), 1),
    }


def samples_from_captures(paths, address: str) -> list:
    """(t, soc, charger, km) from debug capture files, oldest first: live-data
    events and the charge / charger / odometer datapoints of full readings."""
    import json
    from datetime import datetime

    out = []
    for path in paths:
        try:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    if address not in line or ('"ldi"' not in line and '"datapoint"' not in line):
                        continue
                    try:
                        e = json.loads(line)
                        t = datetime.fromisoformat(e["t"]).timestamp()
                    except (ValueError, KeyError):
                        continue
                    if e.get("bike") != address:
                        continue
                    if e.get("kind") == "ldi":
                        d = e.get("decoded") or {}
                        if any(d.get(k) is not None for k in
                               ("battery_soc", "charger_connected", "odometer_km")):
                            out.append((t, d.get("battery_soc"), d.get("charger_connected"),
                                        d.get("odometer_km")))
                    elif e.get("kind") == "datapoint" and e.get("status") == "SUCCESS" \
                            and e.get("value") is not None:
                        dp, v = e.get("id"), e.get("value")
                        if dp == "0x00BC":           # charge as the display shows it (= LDI)
                            out.append((t, v, None, None))
                        elif dp == "0x0089":
                            out.append((t, None, bool(v), None))
                        elif dp == "0x1818" and isinstance(v, (int, float)):
                            out.append((t, None, None, v / 1000))
        except OSError:
            continue
    return sorted(out, key=lambda x: x[0])


# ── Tricks over time ─────────────────────────────────────────────────────────
# The bike counts tricks per activity only (what starts a new activity isn't
# known yet: on a Kiox 400C some readings found one started seconds earlier,
# others kept the previous one; see the research notes) and has no lifetime
# trick totals. So the
# add-on keeps one small entry per activity it managed to read, keyed by the
# activity id, and adds them up. Units as the bike sends them (Bosch's schema,
# TrickStats): jump duration ms, jump distance 0.01 m, jump height mm (signed);
# wheelie/manual/stoppie distance 0.1 m and duration 0.1 s. An activity not
# read before the bike starts a new one is missed.

TRICK_FIELDS = {"jumps": 1, "wheelies": 2, "manuals": 3, "stoppies": 13,
                "air": 7, "jump_distance": 4, "jump_height": 10}
_SIGNED = {"jump_height"}           # sint32 on the wire (ZigZag)
TRICK_LOG_MAX = 3000                 # activities kept (about eight years of daily rides)


def trick_entry(tricks: dict, start_time=None) -> dict | None:
    """One activity's TrickStats ({"1": jumps, ...}) -> compact entry, or None
    when nothing happened."""
    if not isinstance(tricks, dict):
        return None
    entry = {}
    for name, number in TRICK_FIELDS.items():
        value = tricks.get(str(number), tricks.get(number))
        if isinstance(value, int) and value:
            entry[name] = (value >> 1) ^ -(value & 1) if name in _SIGNED else value
    if not entry:
        return None
    if isinstance(start_time, (int, float)):
        entry["t"] = int(start_time)
    return entry


def record_tricks(log: dict, activity_id: str, entry: dict) -> bool:
    """Keep the latest entry per activity (counts grow during the day)."""
    if not activity_id or not entry or log.get(activity_id) == entry:
        return False
    log[activity_id] = entry
    while len(log) > TRICK_LOG_MAX:
        oldest = min(log, key=lambda k: log[k].get("t", 0))
        del log[oldest]
    return True


def trick_summary(log: dict) -> dict | None:
    """Lifetime counts and records (with when) from the per-activity log."""
    if not log:
        return None
    out = {name: sum(e.get(name, 0) for e in log.values())
           for name in ("jumps", "wheelies", "manuals", "stoppies")}
    out["days"] = len(log)
    for name in ("air", "jump_height", "jump_distance"):
        best = max(log.values(), key=lambda e: e.get(name, 0))
        if best.get(name):
            out["best_" + name] = {"value": best[name], "t": best.get("t")}
    return out
