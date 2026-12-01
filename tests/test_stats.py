"""Tests for the charging and riding history (stats.py)."""
import stats

H = 3600


def test_a_charge_and_the_ride_before_it():
    h = {}
    stats.update(h, 0, soc=100, charger=False, km=64.4)             # unplugged, full
    stats.update(h, 10 * H, soc=60, charger=False, km=80.0)         # riding
    assert stats.update(h, 20 * H, soc=10, charger=True, km=92.4)   # plugged in: ride closed
    stats.update(h, 22 * H, soc=55)
    stats.update(h, 24.42 * H, soc=100)                              # full after 4 h 25 min
    stats.update(h, 30 * H, charger=False)                           # unplugged
    s = stats.summary(h, usable_wh=769.4)
    assert s["last_charge"]["start_soc"] == 10 and s["last_charge"]["end_soc"] == 100
    assert s["last_charge"]["minutes"] == 265                        # 4 h 25 min
    assert s["full_charge_minutes"] == round(100 / (90 / 4.42) * 60)
    ride = s["last_ride"]
    assert ride["km"] == 28.0 and ride["used_pct"] == 90
    assert ride["wh"] == 692 and ride["wh_per_km"] == 24.7
    assert s["wh_per_km"] == 24.7 and s["range_full_km"] == 31
    assert s["charging"] is None and s["charges"] == 1


def test_time_to_full_while_charging():
    h = {}
    stats.update(h, 0, soc=10, charger=True, km=1)
    stats.update(h, 4.5 * H, soc=100)
    stats.update(h, 5 * H, charger=False)
    stats.update(h, 10 * H, soc=40, charger=True)
    stats.update(h, 11 * H, soc=60)
    s = stats.summary(h)
    assert s["charging"]["soc"] == 60 and s["charging"]["minutes_to_full"] == 120  # 20 %/h


def test_a_missed_unplug_is_noticed_by_the_lower_charge():
    h = {}
    stats.update(h, 0, soc=30, charger=True, km=10)
    stats.update(h, 3 * H, soc=100, km=10)
    stats.update(h, 30 * H, soc=40, charger=True, km=35)  # rode 25 km, never saw unplugging
    s = stats.summary(h, usable_wh=800)
    assert s["charges"] == 1 and s["last_ride"]["km"] == 25 and s["last_ride"]["used_pct"] == 60
    assert s["charging"]["start_soc"] == 40


def test_top_ups_and_no_history_stay_quiet():
    h = {}
    assert stats.summary(h)["last_charge"] is None
    stats.update(h, 0, soc=98, charger=True, km=5)
    stats.update(h, H, soc=100)
    stats.update(h, 2 * H, charger=False)
    s = stats.summary(h)
    assert s["charges"] == 0 and s["full_charge_minutes"] is None   # 2 % isn't a charge


def test_a_plug_in_uses_the_odometer_that_arrives_a_moment_after_it():
    """A full reading: 'charger connected' first, then charge and odometer."""
    h = {}
    stats.update(h, 0, soc=100, charger=False, km=64.36)          # unplugged, full
    stats.update(h, 30 * H, charger=True)                          # plugged in (alone)
    stats.update(h, 30 * H + 1, soc=10)
    stats.update(h, 30 * H + 2, km=92.42)
    s = stats.summary(h, usable_wh=769.4)
    assert s["last_ride"]["km"] == 28.06 and s["last_ride"]["used_pct"] == 90


def test_a_finished_charge_counts_while_still_plugged_in():
    h = {}
    stats.update(h, 0, soc=10, charger=True, km=92)
    stats.update(h, 4.42 * H, soc=100)
    s = stats.summary(h)
    assert s["last_charge"]["minutes"] == 265 and s["charges"] == 1
    assert s["charging"]["full"] is True


# ── Tricks over time ─────────────────────────────────────────────────────────

def test_trick_entries_add_up_to_lifetime_totals_and_records():
    log = {}
    # Day 1: 7 jumps, 1 wheelie, best air 800 ms, height 45 (sint32 ZigZag: 90).
    assert stats.record_tricks(log, "a1", stats.trick_entry(
        {"1": 7, "2": 1, "7": 800, "10": 90}, 1795000000))
    # Day 2: 3 jumps, 2 manuals, bigger air.
    assert stats.record_tricks(log, "a2", stats.trick_entry(
        {"1": 3, "3": 2, "7": 1200}, 1795090000))
    s = stats.trick_summary(log)
    assert (s["jumps"], s["wheelies"], s["manuals"], s["days"]) == (10, 1, 2, 2)
    assert s["best_air"] == {"value": 1200, "t": 1795090000}
    assert s["best_jump_height"] == {"value": 45, "t": 1795000000}


def test_the_same_activity_is_updated_not_counted_twice():
    log = {}
    stats.record_tricks(log, "a1", stats.trick_entry({"1": 2}, 1795000000))
    stats.record_tricks(log, "a1", stats.trick_entry({"1": 5}, 1795000000))   # later that day
    assert stats.trick_summary(log)["jumps"] == 5
    assert not stats.record_tricks(log, "a1", stats.trick_entry({"1": 5}, 1795000000))


def test_a_day_without_tricks_isnt_logged():
    assert stats.trick_entry({}) is None and stats.trick_entry({"1": 0}) is None
    assert stats.trick_summary({}) is None


# ── Rides split by odometer between sightings ──────────────────────────────

def feed(h, samples):
    for t, soc, charger, km in samples:
        stats.update(h, t, soc, charger, km)


def test_charger_wakes_are_not_rides():
    h = {}
    feed(h, [(t, 60 + t // 3600, True, 152.615) for t in range(0, 8 * 3600, 7200)])
    assert h.get("trips", []) == []


def test_leaving_and_coming_back_on_live_data_is_one_ride():
    h = {}
    feed(h, [(0, 90, False, 100.0), (1, 90, False, 100.0)])          # live, at home
    feed(h, [(3600, 75, False, 112.4)] + [(3600 + s, 75, False, 112.4) for s in range(1, 700, 60)])
    (ride,) = h["trips"]
    assert (ride["km"], ride["used_pct"], ride["from_t"], ride["to_t"]) == (12.4, 15, 1, 3600)


def test_a_return_seen_only_at_plug_in_still_counts():
    h = {}
    feed(h, [(0, 80, False, 100.0)])
    # The plug-in reading: charger first, then odometer, then the charge.
    feed(h, [(5000, None, True, None), (5001, None, True, 110.0), (5002, 55, True, None)])
    (ride,) = h["trips"]
    assert (ride["km"], ride["used_pct"]) == (10.0, 25)


def test_two_rides_with_a_stop_at_home_are_two_rides():
    h = {}
    feed(h, [(0, 90, False, 100.0)])
    feed(h, [(t, 85, False, 100.0 + t / 1000) for t in range(60, 1260, 60)])      # riding nearby
    feed(h, [(1200 + s, 85, False, 101.2) for s in range(60, 900, 60)])          # stop 14 min
    feed(h, [(2200, 80, False, 103.0)] + [(2200 + s, 80, False, 103.0) for s in range(60, 720, 60)])
    assert [r["km"] for r in h["trips"]] == [1.2, 1.8]


def test_odometer_jitter_between_sources_is_no_ride():
    h = {}
    feed(h, [(t, 70, False, 152.615 if t % 120 else 152.62) for t in range(0, 3600, 60)])
    assert h.get("trips", []) == []
