"""
End-to-end tests of the explorer: the real bridge against the fake BlueZ's
fake Bosch bike speaking MCSP, plus a real MQTT broker.

Runs in the test container (scripts/test.sh); skipped elsewhere.
"""
import json
import time

import pytest

from protobuf_helpers import field
from test_bridge_integration import (BIKE, SNAPSHOT, Harness, dbus,  # noqa: F401
                                     wait_for)

import datapoints  # noqa: E402  (app module, on sys.path via conftest)

TABLE = datapoints.load_table()

SLUG = "a4_0d_bc_01_23_45"
MCSP_TOPIC = f"bosch_ebike/{SLUG}/mcsp"
STATUS_TOPIC = f"bosch_ebike/{SLUG}/mcsp_status"
SECOND_BIKE = "D0:00:00:00:00:02"

# Bodies the fake bike answers with (protobuf, field 1).
VALUES = {
    "0x1806": "0a07" + b"21.12.0".hex(),          # drive unit software
    "0x185d": "08fa01",                           # motor power 250 W
    "0x0096": "08d209",                           # cycles raw 1234 -> 123.4
    "0x00e2": "08ac11",                           # capacity raw 2220 -> 22.2 Ah
    "0x0088": "0857",                             # SoC 87 %
    "0x180d": "0a034f4646" + "0a0345434f" + "0a05544f55522b",   # OFF, ECO, TOUR+
    "0x1809": "0802",                             # assist mode index 2
    "0x1819": "082a",                             # 42 power-on hours
    "0x182e": "0a13" + b"Performance Line CX".hex(),     # drive unit product name
    "0x1801": "0a06" + b"SN1234".hex(),           # drive unit serial number
}


@pytest.fixture
def harness(tmp_path):
    h = Harness(tmp_path)
    yield h
    h.close()


def enable_mcsp(harness, address=BIKE, **config):
    harness.control.EnableMcsp(address, json.dumps({"values": VALUES, **config}))


def status(harness):
    return harness.mqtt.json(STATUS_TOPIC) or {}


def wait_sweep_done(harness):
    return wait_for(lambda: "sweep complete" in status(harness).get("state", ""),
                    "read sweep to finish", timeout=90)


def connect_mcsp_bike(harness, **config):
    harness.start_bridge()
    enable_mcsp(harness, **config)
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))


def test_mcsp_values_reach_home_assistant(harness):
    connect_mcsp_bike(harness)
    expected = ("drive_unit_software", "motor_power", "charge_cycles", "battery_capacity",
                "power_on_hours")
    # Wait for every value checked below (they arrive one by one; slow under
    # ARM emulation).
    state = wait_for(lambda: (s := harness.mqtt.json(MCSP_TOPIC))
                     and all(k in s for k in expected) and s.get("assist_mode") == "TOUR+"
                     and s, "curated MCSP values", timeout=30)
    assert state["drive_unit_software"] == "21.12.0"
    assert state["motor_power"] == 250
    assert state["charge_cycles"] == 123.4
    assert state["battery_capacity"] == 22.2
    assert state["power_on_hours"] == 42

    # Every decoded datapoint also gets its own (hidden) diagnostic entity.
    assert harness.mqtt.get(f"bosch_ebike/{SLUG}/dp/1806") == "21.12.0"
    config = json.loads(harness.mqtt.get(
        f"homeassistant/sensor/bosch_ebike_{SLUG}_dp_1806/config"))
    assert config["enabled_by_default"] is False
    assert config["entity_category"] == "diagnostic"


def test_only_read_only_requests_ever_reach_the_bike(harness):
    connect_mcsp_bike(harness)
    wait_sweep_done(harness)
    log = harness.mcsp_log()

    # Transport: only VERSION (1), DISABLE_FLOW_CONTROL (3), MAX_SEGMENTATION (4).
    assert {bytes.fromhex(c)[0] for c in log["commands"]} <= {1, 3, 4}
    requests = [m for m in log["messages"] if m["op"] % 2 == 0]
    replies = [m for m in log["messages"] if m["op"] % 2 == 1]
    assert {m["op"] for m in requests} <= {0, 6, 8}          # READ, SUBSCRIBE, UNSUB
    assert all(m["body"] == "" for m in requests)
    assert all(m["body"] == "04" for m in replies)            # only UNSUPPORTED replies
    # Addresses as the Flow app uses them.
    assert {m["src"] for m in requests if m["op"] == 0} == {0x4080}
    assert {m["src"] for m in requests if m["op"] == 6} == {0x4180}
    # Never a request to a command (RPC) or otherwise unreadable datapoint.
    requested = {m["dst"] & 0x7FFF for m in requests}
    unreadable = {i for i, dp in TABLE.items() if not dp.readable}
    assert requested & unreadable == set()
    # The sweep covered the whole readable table.
    readable = {i for i, dp in TABLE.items() if dp.readable}
    assert {m["dst"] & 0x7FFF for m in requests if m["op"] == 0} == readable


def test_the_bikes_questions_are_declined_and_logged(harness):
    connect_mcsp_bike(harness)
    wait_for(lambda: any(m["op"] == 1 and m["src"] == 0x41AA
                         for m in harness.mcsp_log()["messages"]), "unsupported reply")
    reply = next(m for m in harness.mcsp_log()["messages"] if m["src"] == 0x41AA)
    assert (reply["dst"], reply["seq"], reply["body"]) == (0x2100, 3, "04")
    s = wait_for(lambda: (s := status(harness)).get("bike_requests", 0) >= 3 and s,
                 "all bike requests counted")
    # The startup-stage write is decoded into a timeline.
    assert [x["stage"] for x in s["startup_stages"]] == [5]
    # Requests to addresses that aren't the phone's (0x4180) get no reply.
    assert not any(m["op"] % 2 == 1 and m["src"] == 0x4180
                   for m in harness.mcsp_log()["messages"])


def test_handshake_answers_the_bike_and_adopts_its_packet_limit(harness):
    connect_mcsp_bike(harness, starts_handshake=True)
    s = wait_for(lambda: (s := status(harness)).get("peer_max_packet") and s, "handshake")
    assert s["handshake"] == "answered the bike's"
    assert (s["mtu"], s["peer_version"], s["peer_max_packet"]) == (247, 3, 180)
    assert s["packet_size"] == 180


def test_handshake_is_sent_proactively_when_the_bike_is_silent(harness):
    connect_mcsp_bike(harness, starts_handshake=False)
    wait_for(lambda: "0103" in harness.mcsp_log()["commands"], "our VERSION command")
    assert status(harness)["handshake"] == "proactive (bike sent none)"


def test_overloaded_bike_gets_a_retry_after_backing_off(harness):
    connect_mcsp_bike(harness, overload_once=["0x1819"])
    wait_for(lambda: (harness.mqtt.json(MCSP_TOPIC) or {}).get("power_on_hours") == 42,
             "value after the retry", timeout=20)
    wait_for(lambda: status(harness).get("overloaded", 0) >= 1, "overload counted")


def test_reads_fall_back_to_the_other_source_address(harness):
    connect_mcsp_bike(harness, only_src="0x4180")
    wait_for(lambda: (harness.mqtt.json(MCSP_TOPIC) or {}).get("drive_unit_software")
             == "21.12.0", "value read from 0x4180", timeout=30)
    wait_for(lambda: any(k.startswith("READ from 0x4180")
                         for k in status(harness).get("ok_by_source", {})),
             "fallback recorded in status")


def test_with_automatic_reads_off_it_never_connects_by_itself(harness):
    """mcsp_connect off: no peeks. Even a listed, bonded, advertising bike is
    left alone (only the Read now button would connect)."""
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": SECOND_BIKE}],
                         mcsp_connect=False)
    enable_mcsp(harness, address=SECOND_BIKE)
    harness.control.Advertise(SECOND_BIKE, dbus.ByteArray(bytes([0, 0, 2, 0x21, 1, 1])), True)
    harness.control.Advertise(SECOND_BIKE, dbus.ByteArray(bytes([0, 0, 2, 0x21, 1, 1])), True)
    wait_for(lambda: any(e["kind"] == "advert" for e in harness.capture_events()), "heard")
    time.sleep(2)
    assert harness.state()["connect_calls"] == []

def test_other_notifying_characteristics_are_recorded(harness):
    harness.start_bridge()
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))
    wait_for(lambda: any(p.endswith("char0032") for p in harness.state()["notify_started"]),
             "listening on the extra characteristic")
    harness.control.ExtraNotify(BIKE, dbus.ByteArray(b"\x01\x02"))
    wait_for(lambda: any(e["kind"] == "gatt_notify" and e["value"] == "0102"
                         for e in harness.capture_events()), "gatt_notify captured")
    wait_for(lambda: status(harness).get("state") == "MCSP not exposed on this connection",
             "MCSP status published")


def test_report_and_capture_contain_everything(harness):
    harness.start_bridge()
    harness.control.Advertise(BIKE, dbus.ByteArray(bytes([0, 0, 2, 0x21, 1, 0])), True)
    enable_mcsp(harness)
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))
    wait_sweep_done(harness)
    harness.control.Disconnect(BIKE)                 # writes the report
    report = wait_for(lambda: (r := harness.report()).get("bikes", {}).get(BIKE)
                      and r["bikes"][BIKE].get("datapoints") and r, "report")

    bike = report["bikes"][BIKE]
    assert bike["device"]["Address"] == BIKE
    assert bike["gatt_values"]["00002a26-0000-1000-8000-00805f9b34fb"]["text"] == "21.12.0"
    assert bike["datapoints"]["0x1806"]["value"] == "21.12.0"
    statuses = {d["status"] for d in bike["datapoints"].values()}
    assert {"SUCCESS", "NO_ROUTE_FOUND"} <= statuses
    assert bike["bike_requests"] == {"0x40AA READ": 1, "0x40A9 WRITE": 1,
                                     "0x4180 READ": 1}
    assert bike["summary"]["by_status"]["SUCCESS"] >= 5
    assert report["run"]["readable_datapoints"] == len(
        [dp for dp in TABLE.values() if dp.readable])
    assert "password" not in json.dumps(report["run"]["options"])
    assert bike["ldi"]["battery_soc"] == 87
    assert report["adverts"][BIKE]["pairable"] is False
    assert report["adapter"]["Address"] == "00:11:22:33:44:55"

    kinds = {e["kind"] for e in harness.capture_events()}
    assert {"run_start", "adapter", "advert", "device", "device_changed", "bike_connected",
            "gatt_inventory", "gatt_read", "tx", "rx", "rx_command", "datapoint",
            "bike_request", "ldi", "milestone", "bike_offline"} <= kinds
    milestones = bike["sessions"][-1]["milestones"]
    assert {"notify_on", "first_rx", "peer_handshake", "handshake_sent", "first_success",
            "sweep_started", "sweep_done", "disconnected"} <= set(milestones)


def test_not_ready_bike_gets_the_start_up_set_again(harness):
    # The first ~400 requests (more than the whole start-up set) say NOT_READY.
    connect_mcsp_bike(harness, not_ready_requests=400)
    wait_for(lambda: "bike not ready" in status(harness).get("state", ""), "retry scheduled")
    wait_for(lambda: (harness.mqtt.json(MCSP_TOPIC) or {}).get("drive_unit_software")
             == "21.12.0", "values after the bike became ready", timeout=60)
    assert "first_not_ready" in status(harness)["milestones"]


def test_someone_elses_bike_is_never_touched_outside_the_pairing_window(harness):
    harness.start_bridge(open_pairing_on_start=False)
    stranger = "E0:00:00:00:00:09"
    # Even a bike that says "ready to pair" is left alone unless the user
    # opened the pairing window.
    harness.control.Advertise(stranger, dbus.ByteArray(bytes([0, 0, 2, 0x21, 1, 1])), False)
    wait_for(lambda: any(e["kind"] == "advert" and e["address"] == stranger
                         for e in harness.capture_events()), "advert recorded")
    time.sleep(1)
    assert harness.state()["connect_calls"] == [] and harness.state()["pair_calls"] == []


def test_sweep_runs_once_per_firmware(harness):
    connect_mcsp_bike(harness)
    wait_sweep_done(harness)
    harness.control.Disconnect(BIKE)
    wait_for(lambda: harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "offline",
             "offline")
    reads_before = sum(m["op"] == 0 for m in harness.mcsp_log()["messages"])
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))
    wait_for(lambda: "already done for this firmware" in status(harness).get("state", ""),
             "second session skips the sweep")
    reads_after = sum(m["op"] == 0 for m in harness.mcsp_log()["messages"])
    assert reads_after - reads_before < 200          # start-up set only, no sweep


def test_sweep_runs_again_when_the_controller_changes(harness):
    """Same drive-unit firmware, but a Kiox 400C replaced the System
    Controller: it answers other datapoints, so sweep once more."""
    controller = {"0x206f": "0a11" + b"System Controller".hex(),
                  "0x206b": "0a07" + b"21.11.0".hex()}
    connect_mcsp_bike(harness, values={**VALUES, **controller})
    wait_sweep_done(harness)
    harness.control.Disconnect(BIKE)
    wait_for(lambda: harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "offline",
             "offline")
    enable_mcsp(harness, values={**VALUES, "0x206f": "0a09" + b"Kiox 400C".hex(),
                                 "0x206b": "0a07" + b"15.12.3".hex()})
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))
    wait_for(lambda: status(harness).get("state", "").startswith("sweeping"),
             "second sweep for the new controller", timeout=60)


def test_sweep_pauses_while_the_bike_is_moving(harness):
    harness.start_bridge()
    enable_mcsp(harness)
    moving = SNAPSHOT + field(1, 1500)                # 15 km/h
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(moving))
    wait_for(lambda: status(harness).get("state") == "sweep paused (bike moving)",
             "sweep paused", timeout=30)
    harness.control.Notify(BIKE, dbus.ByteArray(field(1, 0)))     # stopped
    wait_sweep_done(harness)


def test_mcsp_can_be_switched_off(harness):
    harness.start_bridge(mcsp=False)
    enable_mcsp(harness)
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))
    wait_for(lambda: status(harness).get("state") == "MCSP disabled in options",
             "disabled status")
    assert harness.mcsp_log()["messages"] == []


# ── Home Assistant finds the bike by itself ──────────────────────────────────

from test_supervisor import FakeSupervisor  # noqa: E402

NEW_BIKE = "D0:00:00:00:00:07"
NEW_SLUG = "d0_00_00_00_00_07"
READY = dbus.ByteArray(bytes([0, 0, 2, 0x21, 1, 1]))       # advert: pairable
NOT_READY = dbus.ByteArray(bytes([0, 0, 2, 0x21, 1, 0]))


def test_scans_by_itself_while_no_bike_is_connected(harness):
    harness.start_bridge(open_pairing_on_start=False)
    log = wait_for(lambda: (d := harness.state()["discovery"]) and ["stop"] in d and d,
                   "a short scan", timeout=10)
    # The RSSI filter makes BlueZ report every advert (not only 8 dBm changes).
    assert ["filter", {"Transport": "le", "RSSI": "-127"}] in log and ["start"] in log
    # The result is visible in the add-on log, not only in the capture.
    wait_for(lambda: "Scan done: no Bosch eBike heard" in harness.bridge_log.read_text(),
             "scan summary in the log")


def test_scan_summary_names_the_bike_it_heard(harness):
    harness.start_bridge(open_pairing_on_start=False,
                         env={"BOSCH_SCAN_FOR_SEC": "3"})
    wait_for(lambda: "Scanning for Bosch eBikes" in harness.bridge_log.read_text(), "scan")
    harness.control.Advertise(NEW_BIKE, NOT_READY, False)
    wait_for(lambda: f"heard {NEW_BIKE}" in harness.bridge_log.read_text()
             and "not in pairing mode" in harness.bridge_log.read_text(),
             "bike named in the scan summary", timeout=10)


def test_start_pairing_pairs_a_bike_that_is_ready_and_explores_it(harness):
    harness.start_bridge()                       # pairing window open
    enable_mcsp(harness, address=NEW_BIKE)
    harness.control.Advertise(NEW_BIKE, READY, False)
    wait_for(lambda: harness.state()["pair_calls"], "Pair() call")
    wait_for(lambda: (harness.mqtt.json(f"bosch_ebike/{NEW_SLUG}/mcsp") or {})
             .get("motor_power") == 250, "MCSP values from the newly paired bike")
    # Remembered for next time.
    state = json.loads((harness.tmp / "state" / "explorer_state.json").read_text())
    assert state[NEW_BIKE]["adopted"]


def test_a_bike_not_in_pairing_mode_is_only_announced(harness):
    sup = FakeSupervisor()
    try:
        harness.start_bridge(env={"SUPERVISOR_URL": sup.url, "SUPERVISOR_TOKEN": "tok"})
        harness.control.Advertise(NEW_BIKE, NOT_READY, False)
        # It shows up in the (single, evolving) setup notification.
        note = wait_for(lambda: [b for m, p, _, b in sup.requests
                                 if m == "POST" and b.get("notification_id") == "bosch_ebike_setup"
                                 and NEW_BIKE in b.get("message", "")], "setup notice")[-1]
        assert "not in pairing mode" in note["message"]
        time.sleep(1)
        assert harness.state()["pair_calls"] == [] and harness.state()["connect_calls"] == []
    finally:
        sup.server.shutdown()


# ── The whole journey: no bike → nearby → pick → paired → status → firmware ──

import threading  # noqa: E402
from http.server import BaseHTTPRequestHandler, HTTPServer  # noqa: E402

FIRMWARE_PAGE = """<html><body><h2>Current software versions</h2>
<p>Performance Line CX smart system: 21.12.0<br>Batteries smart system: 21.12.0</p>
<p>System Controller: 21.11.0<br>Kiox 400C: 21.11.0</p></body></html>"""


class PageServer:
    """Serves a firmware version page like Bosch's (synthetic content)."""

    def __init__(self, body):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *args):
                pass
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/ca/service/software-update"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def notes(sup, notification_id):
    """Notifications shown (created) with this ID; dismissals don't count."""
    return [b for m, p, _, b in sup.requests
            if m == "POST" and p.endswith("/create")
            and b.get("notification_id") == notification_id]


def test_the_whole_journey_from_no_bike_to_firmware(harness):
    sup, page = FakeSupervisor(), PageServer(FIRMWARE_PAGE)
    try:
        harness.start_bridge(
            open_pairing_on_start=False, firmware_page=page.url,
            env={"SUPERVISOR_URL": sup.url, "SUPERVISOR_TOKEN": "tok",
                 "BOSCH_FIRMWARE_FIRST_SEC": "1"})
        # 1. No bike yet: Setup Status and the setup notification say what to do.
        setup = wait_for(lambda: harness.mqtt.json("bosch_ebike/bridge/setup"), "setup status")
        assert setup["state"].startswith("No bike added yet")
        message = wait_for(lambda: notes(sup, "bosch_ebike_setup"), "setup notice")[-1]["message"]
        assert "This is my bike" in message
        assert "(/config/devices/device/dev123)" in message      # straight to the bridge

        # 2. The bike is switched on: it appears in the Nearby dropdown.
        harness.control.EnableMcsp(NEW_BIKE, json.dumps({"values": {
            **VALUES, "0x1806": "0a07" + b"21.11.0".hex(),
            # A controller Bosch's list doesn't name: must not look "up to date".
            "0x206f": "0a0b" + b"Mini Remote".hex(), "0x206b": "0a06" + b"1.3.24".hex()}}))
        harness.control.Advertise(NEW_BIKE, NOT_READY, False)
        config = wait_for(lambda: (c := harness.mqtt.json(
            "homeassistant/select/bosch_ebike_bridge_nearby/config"))
            and len(c["options"]) > 1 and c, "bike in the dropdown")
        option = next(o for o in config["options"] if o.startswith(NEW_BIKE))

        # 3. Pick it and press Pair selected bike (the pick is the consent).
        harness.mqtt.client.publish("bosch_ebike/bridge/nearby/set", option)
        wait_for(lambda: harness.mqtt.get("bosch_ebike/bridge/nearby/state") == option,
                 "selection reflected")
        harness.mqtt.client.publish("bosch_ebike/bridge/pair_selected/set", "PRESS")
        wait_for(lambda: harness.state()["pair_bondable"], "Pair() finished")
        # Outside the window the adapter is made bondable just for this Pair()
        # (else the kernel stores no bond), then put back.
        assert harness.state()["pair_bondable"] == [True]
        wait_for(lambda: [p for p in harness.state()["property_sets"]
                          if p[0] == "Pairable"][-1] == ["Pairable", False], "Pairable restored")

        # 4. Paired: setup notification dismissed, bike Status and device info.
        wait_for(lambda: [b for m, p, _, b in sup.requests if p.endswith("/dismiss")
                          and b["notification_id"] == "bosch_ebike_setup"], "setup dismissed")
        status_topic = f"bosch_ebike/{NEW_SLUG}/status"
        wait_for(lambda: (harness.mqtt.json(status_topic) or {}).get("state", "")
                 .startswith(("Exploring", "Connected")), "bike status")
        device = wait_for(lambda: (c := harness.mqtt.json(
            f"homeassistant/sensor/bosch_ebike_{NEW_SLUG}_status/config"))
            and {"model", "serial_number", "sw_version"} <= c["device"].keys()
            and c["device"], "device info")
        assert (device["model"], device["serial_number"], device["sw_version"]) == (
            "Performance Line CX", "SN1234", "21.11.0")

        # 5. Firmware: update entity shows installed vs published, one notification.
        fw = wait_for(lambda: (p := harness.mqtt.json(
            f"bosch_ebike/{NEW_SLUG}/firmware/drive_unit")) and p.get("latest_version") and p,
            "firmware update entity", timeout=20)
        assert (fw["installed_version"], fw["latest_version"]) == ("21.11.0", "21.12.0")
        config = harness.mqtt.json(
            f"homeassistant/update/bosch_ebike_{NEW_SLUG}_firmware_drive_unit/config")
        assert "command_topic" not in config                  # never installs
        assert harness.mqtt.get(f"bosch_ebike/{NEW_SLUG}/firmware/drive_unit/available") \
            == "online"
        # Unmatched component: no latest_version (HA rejects null) and unavailable.
        ctl = wait_for(lambda: harness.mqtt.json(f"bosch_ebike/{NEW_SLUG}/firmware/controller"),
                       "controller entity")
        assert ctl["installed_version"] == "1.3.24" and "latest_version" not in ctl
        assert harness.mqtt.get(f"bosch_ebike/{NEW_SLUG}/firmware/controller/available") \
            == "offline"
        fw_note = f"bosch_ebike_firmware_{NEW_SLUG.replace('_', '')}_drive_unit"
        wait_for(lambda: notes(sup, fw_note), "firmware notification")
        time.sleep(0.5)
        assert len(notes(sup, fw_note)) == 1

        # 6. After a restart the same release is evaluated again but not re-announced.
        fw_topic = f"bosch_ebike/{NEW_SLUG}/firmware/drive_unit"
        published = harness.mqtt.count(fw_topic)
        harness.stop_bridge()
        harness.start_bridge(open_pairing_on_start=False, firmware_page=page.url,
                             env={"SUPERVISOR_URL": sup.url, "SUPERVISOR_TOKEN": "tok",
                                  "BOSCH_FIRMWARE_FIRST_SEC": "1"})
        # The add-on let go of the bike on the way out; the bike comes back.
        assert any(p.endswith(NEW_SLUG.upper()) for p in harness.state()["disconnect_calls"])
        harness.control.Connect(NEW_BIKE, True, True, dbus.ByteArray(SNAPSHOT))
        wait_for(lambda: sum(e["kind"] == "firmware_versions"
                             for e in harness.capture_events()) >= 2, "second check", timeout=20)
        wait_for(lambda: harness.mqtt.count(fw_topic) > published + 1, "re-evaluated", timeout=30)
        time.sleep(1)
        assert len(notes(sup, fw_note)) == 1
    finally:
        sup.server.shutdown()
        page.server.shutdown()


def test_pair_selected_without_a_selection_does_nothing(harness):
    harness.start_bridge(open_pairing_on_start=False)
    harness.mqtt.client.publish("bosch_ebike/bridge/pair_selected/set", "PRESS")
    wait_for(lambda: any(e["kind"] == "pair_selected_none" for e in harness.capture_events()),
             "ignored")
    assert harness.state()["pair_calls"] == []


def test_a_leftover_setup_notice_is_cleared_once_a_bike_is_known(harness):
    sup = FakeSupervisor()
    try:
        harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}],
                             env={"SUPERVISOR_URL": sup.url, "SUPERVISOR_TOKEN": "tok"})
        wait_for(lambda: [b for m, p, _, b in sup.requests if p.endswith("/dismiss")
                          and b["notification_id"] == "bosch_ebike_setup"], "setup dismissed")
        assert notes(sup, "bosch_ebike_setup") == []
    finally:
        sup.server.shutdown()


def test_firmware_check_off_removes_update_entities(harness):
    harness.start_bridge(open_pairing_on_start=False, firmware_check=False)
    harness.control.EnableMcsp(NEW_BIKE, json.dumps(
        {"values": {**VALUES, "0x1806": "0a07" + b"21.11.0".hex()}}))
    harness.control.Advertise(NEW_BIKE, NOT_READY, False)
    option = wait_for(lambda: next((o for o in (harness.mqtt.json(
        "homeassistant/select/bosch_ebike_bridge_nearby/config") or {}).get("options", [])
        if o.startswith(NEW_BIKE)), None), "bike in the dropdown")
    harness.mqtt.client.publish("bosch_ebike/bridge/nearby/set", option)
    wait_for(lambda: harness.mqtt.get("bosch_ebike/bridge/nearby/state") == option, "picked")
    harness.mqtt.client.publish("bosch_ebike/bridge/pair_selected/set", "PRESS")
    topic = f"homeassistant/update/bosch_ebike_{NEW_SLUG}_firmware_drive_unit/config"
    wait_for(lambda: harness.mqtt.count(topic) >= 1, "update entity removed")
    assert harness.mqtt.get(topic) == ""
    assert harness.mqtt.get(f"bosch_ebike/{NEW_SLUG}/firmware/drive_unit") is None


def test_a_failed_pairing_never_makes_the_bike_ours(harness):
    sup = FakeSupervisor()
    try:
        harness.start_bridge(open_pairing_on_start=False,
                             env={"SUPERVISOR_URL": sup.url, "SUPERVISOR_TOKEN": "tok"})
        harness.control.EnableMcsp(NEW_BIKE, json.dumps({"values": VALUES}))
        harness.control.FailPairing(NEW_BIKE)
        harness.control.Advertise(NEW_BIKE, NOT_READY, False)
        option = wait_for(lambda: next((o for o in (harness.mqtt.json(
            "homeassistant/select/bosch_ebike_bridge_nearby/config") or {}).get("options", [])
            if o.startswith(NEW_BIKE)), None), "bike in the dropdown")
        harness.mqtt.client.publish("bosch_ebike/bridge/nearby/set", option)
        wait_for(lambda: harness.mqtt.get("bosch_ebike/bridge/nearby/state") == option, "picked")
        harness.mqtt.client.publish("bosch_ebike/bridge/pair_selected/set", "PRESS")
        wait_for(lambda: notes(sup, f"bosch_ebike_pair_{NEW_SLUG.replace('_', '')}"),
                 "pairing failed notice")
        time.sleep(1)
        events = harness.capture_events()
        assert not [e for e in events if e["kind"] == "bike_connected"]
        assert not [e for e in events if e["kind"] == "paired"]
        assert NEW_BIKE not in harness.mqtt.json("bosch_ebike/bridge/setup")["attributes"]["bikes"]
        assert harness.mqtt.get(f"bosch_ebike/{NEW_SLUG}/status") is None
        # The link Pair() opened is closed again.
        assert any(p.endswith("dev_D0_00_00_00_00_07") for p in harness.state()["disconnect_calls"])
    finally:
        sup.server.shutdown()


def test_a_bike_repeating_the_same_advert_is_heard(harness):
    """Real BlueZ: the advert data arrives once (or from its cache at start);
    after that the same advert only changes RSSI. The bike must still be heard,
    and the scan summary must list every device heard."""
    harness.control.Advertise(NEW_BIKE, NOT_READY, False)      # cached before start
    harness.start_bridge(open_pairing_on_start=False, env={"BOSCH_SCAN_FOR_SEC": "3"})
    wait_for(lambda: harness.state()["discovery"], "scan started")
    harness.control.Advertise(NEW_BIKE, NOT_READY, False)      # RSSI-only update
    wait_for(lambda: any(o.startswith(NEW_BIKE) for o in (harness.mqtt.json(
        "homeassistant/select/bosch_ebike_bridge_nearby/config") or {}).get("options", [])),
        "bike in the dropdown")
    summary = wait_for(lambda: [e for e in harness.capture_events()
                                if e["kind"] == "scan_devices" and e["devices"]],
                       "scan summary", timeout=15)[0]
    assert summary["devices"][0]["address"] == NEW_BIKE
    assert summary["devices"][0]["manufacturer_ids"] == ["0x02A6"]


def test_a_bike_advertising_only_its_discovery_service_can_be_picked_and_paired(harness):
    """What the real Range VLT CX sends: name, flags and service 0xFE02, no
    manufacturer data. It must appear (pairing mode unknown) and pair when picked."""
    harness.start_bridge(open_pairing_on_start=False, env={"BOSCH_SCAN_FOR_SEC": "3"})
    harness.control.EnableMcsp(NEW_BIKE, json.dumps({"values": VALUES}))
    harness.control.AdvertiseDiscoveryOnly(NEW_BIKE)
    option = wait_for(lambda: next((o for o in (harness.mqtt.json(
        "homeassistant/select/bosch_ebike_bridge_nearby/config") or {}).get("options", [])
        if o.startswith(NEW_BIKE)), None), "bike in the dropdown")
    assert "pairing mode unknown" in option
    assert harness.state()["pair_calls"] == []           # never without consent
    harness.mqtt.client.publish("bosch_ebike/bridge/nearby/set", option)
    wait_for(lambda: harness.mqtt.get("bosch_ebike/bridge/nearby/state") == option, "picked")
    harness.mqtt.client.publish("bosch_ebike/bridge/pair_selected/set", "PRESS")
    wait_for(lambda: harness.state()["pair_bondable"] == [True], "paired")
    wait_for(lambda: (harness.mqtt.json(f"bosch_ebike/{NEW_SLUG}/status") or {})
             .get("state", "").startswith(("Exploring", "Connected")), "bike status")


def test_a_discovery_only_bike_is_not_auto_paired_in_the_window(harness):
    harness.start_bridge(pairing_window=60, env={"BOSCH_SCAN_FOR_SEC": "3"})
    harness.control.AdvertiseDiscoveryOnly(NEW_BIKE)
    harness.control.AdvertiseDiscoveryOnly(NEW_BIKE)
    wait_for(lambda: any(e["kind"] == "advert" for e in harness.capture_events()), "heard")
    time.sleep(1)
    assert harness.state()["pair_calls"] == []           # pairing mode unknown: wait for a pick


def _pick(harness, address):
    option = wait_for(lambda: next((o for o in (harness.mqtt.json(
        "homeassistant/select/bosch_ebike_bridge_nearby/config") or {}).get("options", [])
        if o.startswith(address)), None), "bike in the dropdown")
    harness.mqtt.client.publish("bosch_ebike/bridge/nearby/set", option)
    wait_for(lambda: harness.mqtt.get("bosch_ebike/bridge/nearby/state") == option, "picked")
    harness.mqtt.client.publish("bosch_ebike/bridge/pair_selected/set", "PRESS")


def test_a_quiet_bike_is_paired_on_its_next_advert(harness):
    """The real bike advertised once, then went quiet. Pair selected bike waits
    for its next advertisement instead of pairing with a bike not listening."""
    harness.start_bridge(open_pairing_on_start=False,
                         env={"BOSCH_PAIR_RECENT_SEC": "0", "BOSCH_SCAN_FOR_SEC": "3"})
    harness.control.EnableMcsp(NEW_BIKE, json.dumps({"values": VALUES}))
    harness.control.AdvertiseDiscoveryOnly(NEW_BIKE)
    _pick(harness, NEW_BIKE)
    wait_for(lambda: any(e["kind"] == "pair_armed" for e in harness.capture_events()), "waiting")
    assert harness.mqtt.json("bosch_ebike/bridge/setup")["state"].startswith("Waiting for")
    time.sleep(1)
    assert harness.state()["pair_calls"] == []           # not while it's quiet
    harness.control.AdvertiseDiscoveryOnly(NEW_BIKE)     # it speaks again
    wait_for(lambda: harness.state()["pair_bondable"] == [True], "paired on the advert")


def test_waiting_for_a_quiet_bike_gives_up_and_says_so(harness):
    sup = FakeSupervisor()
    try:
        harness.start_bridge(open_pairing_on_start=False, env={
            "BOSCH_PAIR_RECENT_SEC": "0", "BOSCH_PAIR_WAIT_SEC": "2",
            "SUPERVISOR_URL": sup.url, "SUPERVISOR_TOKEN": "tok"})
        harness.control.AdvertiseDiscoveryOnly(NEW_BIKE)
        _pick(harness, NEW_BIKE)
        wait_for(lambda: any(e["kind"] == "pair_wait_expired"
                             for e in harness.capture_events()), "gave up", timeout=10)
        note = wait_for(lambda: notes(sup, f"bosch_ebike_pair_{NEW_SLUG.replace('_', '')}"),
                        "notification")[-1]
        assert "wasn't heard" in note["message"]
        assert harness.state()["pair_calls"] == []
    finally:
        sup.server.shutdown()


# ── "Connect like the Flow app" ─────────────────────────────────────────────

from datetime import datetime  # noqa: E402

ADVERT = dbus.ByteArray(bytes([0, 0, 2, 0x21, 1, 0]))
FAST = {"BOSCH_MCSP_TIMEOUT_MS": "200", "BOSCH_WINDOW_SEC": "40",
        "BOSCH_MCSP_REFRESH_MS": "1000"}       # the 10-min refresh, due quickly


def events(harness, kind):
    return [e for e in harness.capture_events() if e["kind"] == kind]


def test_mcsp_silent_on_the_ldi_link_stops_after_twenty_unanswered_requests(harness):
    """The first real bike: on the link it opened for LDI, MCSP sent nothing."""
    harness.control.EnableMcsp(BIKE, json.dumps({"values": VALUES,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, env=FAST)
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))
    wait_for(lambda: status(harness).get("state")
             == "bike not answering MCSP on this connection", "gave up", timeout=20)
    assert events(harness, "bike_connected")[0]["opened_by"] == "bike"
    sent = status(harness)["requests_sent"]
    assert sent <= 24                                   # 20 + at most 4 in flight
    time.sleep(3)                                       # past the (1 s) refresh timer
    assert status(harness)["requests_sent"] == sent     # and nothing more
    assert len(events(harness, "milestone")) == len(
        [e for e in events(harness, "milestone")])      # (capture readable)
    assert sum(e["name"] == "silent" for e in events(harness, "milestone")) == 1
    assert "sweep_done" not in status(harness)["milestones"]
    bike_status = wait_for(lambda: (harness.mqtt.json(f"bosch_ebike/{SLUG}/status") or {})
                           .get("state", "").endswith("MCSP not answering on this link"),
                           "status says so")
    assert bike_status


def test_connect_like_the_flow_app_pauses_ldi_and_reaches_mcsp(harness):
    harness.control.EnableMcsp(BIKE, json.dumps({"values": VALUES,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, env=FAST)
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))   # the bike: LDI
    wait_for(lambda: status(harness).get("state")
             == "bike not answering MCSP on this connection", "silent on LDI", timeout=20)
    adverts = len(harness.state()["advertisements"])

    harness.mqtt.client.publish("bosch_ebike/bridge/mcsp_window/set", "PRESS")
    wait_for(lambda: events(harness, "mcsp_window_start"), "window started")
    wait_for(lambda: harness.state()["disconnect_calls"], "LDI link dropped")
    harness.control.Advertise(BIKE, ADVERT, True)                         # bike advertises
    wait_for(lambda: harness.state()["connect_calls"], "connects as central")
    wait_for(lambda: events(harness, "window_replies"), "the bike answers", timeout=20)
    end = wait_for(lambda: events(harness, "mcsp_window_end"), "window done", timeout=40)[0]
    assert end["outcome"] == "replies"
    # Not advertising during the window (else the bike could reconnect for LDI).
    start_t = datetime.fromisoformat(events(harness, "mcsp_window_start")[0]["t"]).timestamp()
    end_t = datetime.fromisoformat(end["t"]).timestamp()
    assert not [t for t in harness.state()["advert_times"] if start_t < t < end_t]
    assert [link["by_us"] for link in harness.state()["links"]] == [False, True]
    assert events(harness, "bike_connected")[-1]["opened_by"] == "add-on"
    wait_for(lambda: len(harness.state()["advertisements"]) > adverts, "advertising again")
    assert status(harness)["values"] > 0
    # Afterwards the bike reconnects for LDI: that link is the bike's, not ours.
    wait_for(lambda: not harness.state()["links"] or True, "")
    harness.control.Disconnect(BIKE)
    time.sleep(0.5)
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))
    wait_for(lambda: len(events(harness, "bike_connected")) >= 3, "LDI back")
    assert events(harness, "bike_connected")[-1]["opened_by"] == "bike"


def test_connect_like_the_flow_app_gives_up_and_restores_advertising(harness):
    harness.control.EnableMcsp(BIKE, json.dumps({"values": VALUES,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, mcsp_connect=False,
                         env={**FAST, "BOSCH_WINDOW_SEC": "3"})
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))
    wait_for(lambda: events(harness, "bike_connected"), "LDI link")
    adverts = len(harness.state()["advertisements"])
    harness.mqtt.client.publish("bosch_ebike/bridge/mcsp_window/set", "PRESS")
    end = wait_for(lambda: events(harness, "mcsp_window_end"), "window ends", timeout=15)[0]
    assert end["outcome"] == "no advertisement heard from the bike"
    wait_for(lambda: len(harness.state()["advertisements"]) > adverts, "advertising again")
    # With automatic reads off, the bike is never connected to by itself.
    harness.control.Advertise(BIKE, ADVERT, True)
    harness.control.Advertise(BIKE, ADVERT, True)
    time.sleep(2)
    assert harness.state()["connect_calls"] == []


# ── 0.7: peek on the bike's advertisement; the add-on's page ────────────────

import urllib.request  # noqa: E402

PEEK = {"BOSCH_MCSP_TIMEOUT_MS": "200", "BOSCH_PEEK_DECIDE_SEC": "8"}


def bike_values(charging):
    return json.dumps({"values": {**VALUES, "0x0089": "0801" if charging else "0800"},
                       "answers_only_app_links": True})


def window_end(harness, timeout=30):
    return wait_for(lambda: [e for e in harness.capture_events()
                             if e["kind"] == "mcsp_window_end"], "read ended", timeout=timeout)[0]


def test_a_peek_at_a_bike_that_is_not_charging_lets_go_at_once(harness):
    """About to ride: connect, see 'no charger', leave the bike to the Flow app."""
    harness.control.EnableMcsp(BIKE, bike_values(charging=False))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    wait_for(lambda: harness.state()["connect_calls"], "peek connects")
    end = window_end(harness)
    assert end["outcome"].startswith("not charging") and end["seconds"] < 10
    assert "sweep_started" not in status(harness).get("milestones", {})
    wait_for(lambda: harness.state()["disconnect_calls"], "let go")
    harness.control.Advertise(BIKE, ADVERT, True)          # again, right away
    time.sleep(2)
    assert len(harness.state()["connect_calls"]) == 1       # one peek per gap


def test_a_peek_at_a_charging_bike_reads_everything(harness):
    harness.control.EnableMcsp(BIKE, bike_values(charging=True))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    end = window_end(harness, timeout=60)
    assert end["outcome"] == "replies" and end["reason"] == "charging"
    assert (harness.mqtt.json(MCSP_TOPIC) or {}).get("battery_health") is not None or \
        status(harness)["values"] > 5


def test_the_page_shows_the_bike_and_its_buttons_work(harness):
    harness.control.EnableMcsp(BIKE, bike_values(charging=False))
    harness.start_bridge(open_pairing_on_start=False, env=PEEK)
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))   # LDI link

    def page_state():
        try:
            return json.loads(urllib.request.urlopen("http://127.0.0.1:8099/api/state",
                                                     timeout=2).read())
        except OSError:
            return {}
    bike = wait_for(lambda: next(iter(page_state().get("bikes", [])), None), "bike on the page")
    assert bike["address"] == BIKE and bike["live"] and bike["ldi"]["battery_soc"] == 87
    req = urllib.request.Request("http://127.0.0.1:8099/api/action", method="POST",
                                 data=json.dumps({"action": "settings", "address": BIKE,
                                                  "name": "Range VLT", "battery_wh": 625}).encode())
    urllib.request.urlopen(req, timeout=2)
    renamed = wait_for(lambda: next((b for b in page_state().get("bikes", [])
                                     if b["name"] == "Range VLT"), None), "renamed")
    assert renamed["battery_wh"] == 625
    req = urllib.request.Request("http://127.0.0.1:8099/api/action", method="POST",
                                 data=json.dumps({"action": "read", "address": BIKE}).encode())
    urllib.request.urlopen(req, timeout=2)
    wait_for(lambda: [e for e in harness.capture_events() if e["kind"] == "mcsp_window_start"
                      and e["reason"] == "button"], "Read now started a read")


def test_a_live_data_link_landing_as_a_read_starts_is_dropped_and_the_read_goes_on(harness):
    """Seen on the real bike: its live-data connect was under way when the read
    stopped advertising. The read used to sit out its 300 s; now it drops that
    link and connects on the next advertisement."""
    harness.control.EnableMcsp(BIKE, bike_values(charging=True))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}],
                         env={**PEEK, "BOSCH_WINDOW_SEC": "60"})
    wait_for(lambda: page_state_now().get("bikes"), "page")
    page_action({"action": "read", "address": BIKE})
    wait_for(lambda: events(harness, "mcsp_window_start"), "read started")
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))  # the bike's LDI link
    wait_for(lambda: events(harness, "window_ldi_dropped"), "LDI link dropped")
    wait_for(lambda: harness.state()["disconnect_calls"], "disconnected")
    wait_for(lambda: harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "offline", "gone")
    assert not events(harness, "mcsp_window_end")              # still waiting, not failed
    harness.control.Advertise(BIKE, ADVERT, True)
    end = window_end(harness, timeout=60)
    assert end["outcome"] == "replies" and end["reason"] == "button"


def test_a_bike_that_keeps_reconnecting_ends_the_read_quickly(harness):
    harness.control.EnableMcsp(BIKE, bike_values(charging=True))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}],
                         env={**PEEK, "BOSCH_WINDOW_SEC": "120"})
    wait_for(lambda: page_state_now().get("bikes"), "page")
    page_action({"action": "read", "address": BIKE})
    wait_for(lambda: events(harness, "mcsp_window_start"), "read started")
    for n in range(1, 4):
        harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))
        wait_for(lambda: len(harness.state()["disconnect_calls"]) >= n, f"drop {n}")
        wait_for(lambda: harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "offline",
                 f"gone {n}")
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))  # a fourth time
    end = window_end(harness, timeout=20)
    assert end["outcome"].startswith("the bike kept reconnecting") and end["seconds"] < 60
    assert len(events(harness, "window_ldi_dropped")) == 3
    time.sleep(1)
    assert harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "online"   # LDI kept


def test_a_peek_understands_not_charging_sent_as_an_empty_value(harness):
    """Protobuf sends false as nothing: an empty successful answer is 'no charger'."""
    harness.control.EnableMcsp(BIKE, json.dumps({"values": {**VALUES, "0x0089": ""},
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    end = window_end(harness)
    assert end["outcome"].startswith("not charging") and end["seconds"] < 10


def test_the_page_keeps_the_last_full_reading_after_a_restart(harness):
    harness.control.EnableMcsp(BIKE, bike_values(charging=True))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    assert window_end(harness, timeout=60)["outcome"] == "replies"
    harness.stop_bridge()
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK,
                         wait=False)

    def bike():
        try:
            state = json.loads(urllib.request.urlopen("http://127.0.0.1:8099/api/state",
                                                      timeout=2).read())
            return next(iter(state.get("bikes", [])), None)
        except OSError:
            return None
    after = wait_for(lambda: (b := bike()) and b.get("last_good") and b, "page after restart")
    assert after["mcsp"].get("charge_cycles") is not None and after["model"]


def test_last_seen_survives_a_restart_without_a_full_reading(harness):
    """Seen only by a short check (not charging): after a restart the page
    must still say when, not "not seen yet"."""
    harness.control.EnableMcsp(BIKE, bike_values(charging=False))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    assert window_end(harness)["outcome"].startswith("not charging")
    harness.stop_bridge()
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK,
                         wait=False)

    def bike():
        try:
            state = json.loads(urllib.request.urlopen("http://127.0.0.1:8099/api/state",
                                                      timeout=2).read())
            return next(iter(state.get("bikes", [])), None)
        except OSError:
            return None
    after = wait_for(lambda: (b := bike()) and b, "page after restart")
    assert after["last_seen"] and after["last_good"] is None
    assert after["status"] != "Not seen yet"


def test_the_live_data_link_is_not_asked_again_once_it_stayed_silent(harness):
    harness.control.EnableMcsp(BIKE, json.dumps({"values": VALUES,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, mcsp_connect=False,
                         env={"BOSCH_MCSP_TIMEOUT_MS": "200"})
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))      # LDI link
    wait_for(lambda: status(harness).get("state")
             == "bike not answering MCSP on this connection", "silent once", timeout=20)
    harness.control.Disconnect(BIKE)
    time.sleep(1)
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))      # again
    wait_for(lambda: status(harness).get("state", "").startswith(
        "MCSP disabled on the bike's live-data link"), "not asked again")
    assert status(harness).get("requests_sent") in (None, 0)


def test_range_per_mode_reaches_the_page_and_home_assistant(harness):
    values = {**VALUES, "0x0089": "0801", "0x1857": "0a04" + bytes([80, 46, 31, 23]).hex()}
    harness.control.EnableMcsp(BIKE, json.dumps({"values": values,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    wait_for(lambda: (harness.mqtt.json(MCSP_TOPIC) or {}).get("range_by_mode")
             == {"ECO": 80, "TOUR+": 46}, "range per mode", timeout=60)
    config = harness.mqtt.json(f"homeassistant/sensor/bosch_ebike_{SLUG}_range_tour/config")
    assert config["name"] == "Range TOUR+" and config["unit_of_measurement"] == "km"


def test_messages_from_the_bike_are_decoded(harness):
    """The real bike's issue list: {1: 5660676} = Bosch code 566004."""
    values = {**VALUES, "0x0089": "0801", "0x109a": "0a050884c0d902"}
    harness.control.EnableMcsp(BIKE, json.dumps({"values": values,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    state = wait_for(lambda: (s := harness.mqtt.json(MCSP_TOPIC) or {}).get("messages") and s,
                     "messages", timeout=60)
    assert state["messages"][0]["code"] == "566004"
    assert "distracted" in state["bike_messages"]


def test_one_fully_charged_notification_per_charge(harness):
    sup = FakeSupervisor()
    try:
        harness.start_bridge(open_pairing_on_start=False,
                             env={"SUPERVISOR_URL": sup.url, "SUPERVISOR_TOKEN": "tok"})
        charging = field(1, 0) + field(2, 0) + field(10, 97) + field(12, 1234567) + field(22, 1)
        harness.control.Connect(BIKE, True, True, dbus.ByteArray(charging))
        wait_for(lambda: harness.mqtt.json(f"bosch_ebike/{SLUG}/state"), "LDI state")
        assert notes(sup, f"bosch_ebike_full_{SLUG.replace('_', '')}") == []
        harness.control.Notify(BIKE, dbus.ByteArray(field(10, 100)))       # full
        wait_for(lambda: notes(sup, f"bosch_ebike_full_{SLUG.replace('_', '')}"), "notified")
        harness.control.Notify(BIKE, dbus.ByteArray(field(10, 99)))
        harness.control.Notify(BIKE, dbus.ByteArray(field(10, 100)))       # still the same charge
        time.sleep(1)
        assert len(notes(sup, f"bosch_ebike_full_{SLUG.replace('_', '')}")) == 1
    finally:
        sup.server.shutdown()


def test_the_bike_can_read_what_this_accessory_is(harness):
    harness.start_bridge(open_pairing_on_start=False, accessory_model="BHA9000",
                         accessory_serial="")
    info = wait_for(lambda: harness.state()["gatt_app"], "device information served")
    assert info["2a29"] == "Home Assistant"            # manufacturer (default)
    assert info["2a24"] == "BHA9000"                   # model, from the option
    assert info["2a27"] == "HA-4200-PI"                # hardware (default)
    assert info["2a25"] == "HA-334455"                 # serial: end of the adapter address
    assert info["2a28"] == info["2a26"]                # software (shown) = firmware = version
    assert "2a50" not in info and "2a23" not in info   # experiment over: not served


def test_the_bikes_ride_computer_reaches_the_page_and_home_assistant(harness):
    values = {**VALUES, "0x0089": "0801",
              "0x2243": "08902b",          # moving time 5520 s
              "0x2245": "08eaf603",        # start odometer 64362 m
              "0x2256": "08071001"}        # tricks: 7 jumps, 1 wheelie
    harness.control.EnableMcsp(BIKE, json.dumps({"values": values,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    state = wait_for(lambda: (s := harness.mqtt.json(MCSP_TOPIC) or {}).get("ride_jumps") is not None
                     and s, "ride computer", timeout=60)
    assert state["ride_jumps"] == 7 and state["ride_moving_time"] == 5520
    assert state["ride"]["start_odometer_m"] == 64362 and state["ride"]["tricks"]["2"] == 1


def test_the_wireless_remotes_battery_is_read_like_the_flow_app_does(harness):
    """The System Controller lists its wireless remotes (0x2210: ids 0 and 1 on
    the real bike); the battery of each comes from the one call we allow,
    bleCentralGetBatteryService with the remote's id. Low: alert once."""
    values = {**VALUES, "0x0089": "0801", "0x2210": "0a000a020801"}
    calls = {"0x2220": {"": "0a020855",          # remote 0: 85 %
                        "0801": "0a02080f"},     # remote 1: 15 %
             "0x221e": {"0801": "0a050a03" + b"BSH".hex()}}   # remote 1's device information
    harness.control.EnableMcsp(BIKE, json.dumps({"values": values, "calls": calls,
                                                 "answers_only_app_links": True}))
    sup = FakeSupervisor()
    try:
        harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}],
                             env={**PEEK, "SUPERVISOR_URL": sup.url, "SUPERVISOR_TOKEN": "tok"})
        harness.control.Advertise(BIKE, ADVERT, True)
        state = wait_for(lambda: len((s := harness.mqtt.json(MCSP_TOPIC) or {}).get(
            "remotes") or {}) == 2 and s, "both remotes", timeout=60)
        assert state["remotes"]["0"]["level"] == 85 and state["remotes"]["1"]["level"] == 15
        assert state["remote_battery"] == 15
        key = f"bosch_ebike_remote_low_{SLUG.replace('_', '')}"
        wait_for(lambda: notes(sup, key), "low-battery notification")
        # Only the remote getters (battery, device information), only with a
        # remote id as their argument; the device information is recorded.
        calls_sent = [m for m in harness.mcsp_log()["messages"] if m["op"] == 4]
        assert {m["dst"] & 0x7FFF for m in calls_sent} == {0x2220, 0x221E, 0x221F}
        assert {m["body"] for m in calls_sent} == {"", "0801"}
        dis = wait_for(lambda: [e for e in events(harness, "datapoint")
                                if e.get("id") == "0x221E" and e.get("status") == "SUCCESS"],
                       "device information recorded")
        assert dis[0]["remote"] == 1 and dis[0]["raw"] == "0a050a03" + b"BSH".hex()
    finally:
        sup.server.shutdown()


def page_bike():
    try:
        state = json.loads(urllib.request.urlopen("http://127.0.0.1:8099/api/state",
                                                  timeout=2).read())
        return next(iter(state.get("bikes", [])), None)
    except OSError:
        return None


def test_an_empty_activity_from_a_wake_on_the_charger_isnt_shown_as_the_last_ride(harness):
    """A fresh activity (the real bike starts one at each power-on, also the
    wake at plug-in): start odometer = current odometer, no moving time. The
    page's 'Last ride, from the bike' must not show that."""
    values = {**VALUES, "0x0089": "0801", "0x1818": "08b1e407",       # odometer 127537 m
              "0x2242": "08a0b6d1e106", "0x2245": "08b1e407"}        # activity starts here
    harness.control.EnableMcsp(BIKE, json.dumps({"values": values,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    wait_for(lambda: (harness.mqtt.json(MCSP_TOPIC) or {}).get("ride", {}).get(
        "start_odometer_m") == 127537, "activity read", timeout=60)
    bike = wait_for(page_bike, "page")
    assert bike["ride"] is None


def test_a_real_ride_on_the_ride_computer_is_kept_for_the_page(harness):
    values = {**VALUES, "0x0089": "0801", "0x2243": "08902b",        # moving 5520 s
              "0x2245": "08eaf603"}                                  # start odo 64362 m
    harness.control.EnableMcsp(BIKE, json.dumps({"values": values,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    bike = wait_for(lambda: (b := page_bike()) and b.get("ride") and b, "ride kept", timeout=60)
    assert bike["ride"]["moving_seconds"] == 5520 and bike["ride"]["start_odometer_m"] == 64362


def page_action(body):
    req = urllib.request.Request("http://127.0.0.1:8099/api/action", method="POST",
                                 data=json.dumps(body).encode())
    urllib.request.urlopen(req, timeout=2)


def page_state_now():
    try:
        return json.loads(urllib.request.urlopen("http://127.0.0.1:8099/api/state",
                                                 timeout=2).read())
    except OSError:
        return {}


def test_replace_controller_moves_the_bike_to_its_new_address(harness):
    """A new display (Kiox 400C) made the bike advertise from a new address.
    'Replace controller' pairs it and the bike keeps its name, its history and
    its Home Assistant ids; the old address is unpaired."""
    harness.control.AddBondedBike(BIKE)
    harness.control.EnableMcsp(NEW_BIKE, json.dumps({"values": VALUES}))
    harness.start_bridge(open_pairing_on_start=False, env={"BOSCH_SCAN_FOR_SEC": "3"})
    wait_for(lambda: any(b["address"] == BIKE for b in page_state_now().get("bikes", [])),
             "old bike on the page")
    page_action({"action": "settings", "address": BIKE, "name": "Range CX", "battery_wh": 800})
    wait_for(lambda: any(b["name"] == "Range CX" for b in page_state_now()["bikes"]), "named")
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))      # old link live
    wait_for(lambda: harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "online",
             "old bike online")
    harness.control.Advertise(NEW_BIKE, NOT_READY, False)
    wait_for(lambda: any(n["address"] == NEW_BIKE for n in page_state_now().get("nearby", [])),
             "new controller heard")

    page_action({"action": "replace", "address": BIKE, "new_address": NEW_BIKE})
    bikes = wait_for(lambda: (b := page_state_now().get("bikes", []))
                     and [x["address"] for x in b] == [NEW_BIKE] and b, "moved", timeout=30)
    assert bikes[0]["name"] == "Range CX" and bikes[0]["battery_wh"] == 800
    assert any(p.endswith(BIKE.replace(":", "_")) for p in harness.state()["removed_devices"])
    # Home Assistant: the new address publishes under the bike's original ids.
    wait_for(lambda: (harness.mqtt.json(f"bosch_ebike/{SLUG}/status") or {})
             .get("state", "").startswith(("Exploring", "Connected")), "status under old id")
    assert harness.mqtt.get(f"bosch_ebike/{NEW_SLUG}/status") is None
    # ... and still after a restart.
    harness.stop_bridge()
    harness.start_bridge(open_pairing_on_start=False, wait=False)
    after = wait_for(lambda: (b := page_state_now().get("bikes")) and b, "page after restart")
    assert [(b["address"], b["name"]) for b in after] == [(NEW_BIKE, "Range CX")]


def test_replace_controller_refuses_a_remote(harness):
    harness.control.AddBondedBike(BIKE)
    harness.start_bridge(open_pairing_on_start=False, env={"BOSCH_SCAN_FOR_SEC": "3"})
    wait_for(lambda: page_state_now().get("bikes"), "page")
    harness.control.AdvertiseNamed(NEW_BIKE, NOT_READY, "Mini Remote")
    wait_for(lambda: any(n["address"] == NEW_BIKE and n["name"] == "Mini Remote"
                         for n in page_state_now().get("nearby", [])), "remote heard")
    page_action({"action": "replace", "address": BIKE, "new_address": NEW_BIKE})
    time.sleep(2)
    assert harness.state()["pair_calls"] == []
    assert [b["address"] for b in page_state_now()["bikes"]] == [BIKE]


def test_a_remote_is_never_paired_even_in_the_pairing_window(harness):
    """The Mini Remote advertises 'ready to pair' while it pairs with a new
    display. With the window open the add-on must still leave it alone."""
    harness.start_bridge(pairing_window=60, env={"BOSCH_SCAN_FOR_SEC": "3"})
    harness.control.AdvertiseNamed(NEW_BIKE, READY, "Mini Remote")
    harness.control.Advertise(NEW_BIKE, READY, False)            # and again (RSSI only)
    wait_for(lambda: any(e["kind"] == "advert" for e in harness.capture_events()), "heard")
    time.sleep(2)
    assert harness.state()["pair_calls"] == []


def test_replace_merges_a_controller_already_added_as_a_second_bike(harness):
    harness.control.AddBondedBike(BIKE)
    harness.control.AddBondedBike(NEW_BIKE)
    harness.start_bridge(open_pairing_on_start=False, env={"BOSCH_SCAN_FOR_SEC": "3"})
    wait_for(lambda: len(page_state_now().get("bikes", [])) == 2, "two bikes")
    page_action({"action": "settings", "address": BIKE, "name": "Range CX", "battery_wh": 800})
    wait_for(lambda: any(b["name"] == "Range CX" for b in page_state_now()["bikes"]), "named")
    page_action({"action": "replace", "address": BIKE, "new_address": NEW_BIKE})
    bikes = wait_for(lambda: (b := page_state_now().get("bikes", []))
                     and [x["address"] for x in b] == [NEW_BIKE] and b, "merged")
    assert bikes[0]["name"] == "Range CX"
    assert harness.state()["pair_calls"] == []                   # already paired


SOUND_CALLS = {"0x2289": {"0806": "0801"}}          # POSITIVE -> success


def test_sound_test_does_nothing_while_sounds_are_off(harness):
    harness.control.EnableMcsp(BIKE, json.dumps({"values": {**VALUES, "0x0089": "0801"},
                                                 "calls": SOUND_CALLS,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}])
    wait_for(lambda: page_state_now().get("bikes"), "page")
    assert page_state_now()["sounds"] is False
    page_action({"action": "test_sound", "address": BIKE, "step": "positive"})
    time.sleep(2)
    assert not [e for e in harness.capture_events() if e["kind"] == "mcsp_window_start"]
    assert not [m for m in harness.mcsp_log()["messages"] if m["op"] == 4]


def test_sound_test_plays_bosch_sound_during_its_own_reading(harness):
    harness.control.EnableMcsp(BIKE, json.dumps({"values": {**VALUES, "0x0089": "0801"},
                                                 "calls": SOUND_CALLS,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}],
                         sounds=True, env=PEEK)
    wait_for(lambda: page_state_now().get("sounds"), "sounds on")
    page_action({"action": "test_sound", "address": BIKE, "step": "positive"})
    harness.control.Advertise(BIKE, ADVERT, True)
    bike = wait_for(lambda: (b := next(iter(page_state_now().get("bikes", [])), None))
                    and b.get("sound_tests") and b, "sound result", timeout=60)
    assert bike["sound_tests"][0]["status"] == "SUCCESS"
    assert bike["sound_tests"][0]["sound"] == "Bosch positive"
    calls = [m for m in harness.mcsp_log()["messages"] if m["op"] == 4]
    assert [(m["dst"] & 0x7FFF, m["body"]) for m in calls] == [(0x2289, "0806")]


def test_a_link_left_up_by_a_previous_run_is_released_after_reading(harness):
    """The add-on restarted while its own link to the bike was up. The new run
    didn't open it, but the bike answers full readings on it, which it only
    does on links the phone side opened: let go, or the Flow app can't connect."""
    enable_mcsp(harness)                          # answers on any link (like ours)
    harness.start_bridge(open_pairing_on_start=False, release_ms=300)
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))
    wait_for(lambda: any(p.endswith(BIKE.replace(":", "_"))
                         for p in harness.state()["disconnect_calls"]),
             "released", timeout=120)


def test_a_silent_live_data_link_is_kept(harness):
    """The bike's own live-data link (no full readings on it) stays up."""
    enable_mcsp(harness, answers_only_app_links=True)
    harness.start_bridge(open_pairing_on_start=False, release_ms=300,
                         env={"BOSCH_MCSP_TIMEOUT_MS": "200"})
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))
    wait_for(lambda: "not answering" in status(harness).get("state", ""), "silent", timeout=60)
    time.sleep(2)
    assert not harness.state()["disconnect_calls"]


# ── Pairing made smooth: refused connections, Pair again, the window ────────

def test_refused_connections_show_on_the_page_but_remove_nothing(harness):
    harness.control.AddBondedBike(BIKE)
    harness.start_bridge(open_pairing_on_start=False)
    for _ in range(3):  # connects that drop before services resolve
        harness.control.Connect(BIKE, True, False, dbus.ByteArray(b""))
        harness.control.Disconnect(BIKE)
    bike = wait_for(lambda: (b := next(iter(page_state_now().get("bikes", [])), None))
                    and b.get("trouble", 0) >= 3 and b, "trouble on the page")
    assert bike["repairing"] is False
    assert harness.state()["removed_devices"] == []


def test_pair_again_keeps_the_bike_and_pairs_only_that_address(harness):
    harness.control.AddBondedBike(BIKE)
    harness.control.EnableMcsp(BIKE, json.dumps({"values": VALUES}))
    harness.start_bridge(open_pairing_on_start=False, env={"BOSCH_SCAN_FOR_SEC": "3"})
    wait_for(lambda: page_state_now().get("bikes"), "page")
    page_action({"action": "settings", "address": BIKE, "name": "Range CX", "battery_wh": 800})
    wait_for(lambda: page_state_now()["bikes"][0]["name"] == "Range CX", "named")

    page_action({"action": "repair", "address": BIKE})
    wait_for(lambda: page_state_now()["bikes"][0]["repairing"], "waiting for the bike")
    assert any(p.endswith(BIKE.replace(":", "_")) for p in harness.state()["removed_devices"])
    harness.control.Advertise(NEW_BIKE, READY, False)          # someone else's bike nearby
    harness.control.Advertise(BIKE, READY, False)              # ours, in pairing mode
    state = wait_for(lambda: (s := page_state_now()) and s.get("pairing_open") and s,
                     "paired again, pairing open for the Flow app", timeout=30)
    assert [(b["address"], b["name"]) for b in state["bikes"]] == [(BIKE, "Range CX")]
    assert state["bikes"][0]["repairing"] is False
    assert not any(c.endswith(NEW_BIKE.replace(":", "_")) for c in harness.state()["pair_calls"])


def test_the_pairing_window_closes_when_live_data_arrives(harness):
    harness.control.AddBondedBike(BIKE)
    harness.start_bridge(open_pairing_on_start=False)
    page_action({"action": "start_pairing"})
    wait_for(lambda: page_state_now().get("pairing_open"), "window open")
    assert page_state_now()["pairing_left"] > 30          # the harness window is 60 s
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))   # the bike's LDI link
    wait_for(lambda: not page_state_now().get("pairing_open"), "window closed", timeout=10)
    bike = page_state_now()["bikes"][0]
    assert bike["live_now"] and bike["live_setup"]


def test_an_add_on_reading_doesnt_count_as_live_data_set_up(harness):
    harness.control.EnableMcsp(BIKE, bike_values(charging=True))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    assert window_end(harness, timeout=60)["outcome"] == "replies"
    assert page_state_now()["bikes"][0]["live_setup"] is False


def test_tricks_are_added_up_per_activity_for_all_time_totals(harness):
    values = {**VALUES, "0x0089": "0801",
              "0x2241": "0a06" + b"day001".hex(),        # activity id
              "0x2243": "08902b",                        # moving 5520 s
              "0x2245": "08eaf603",                      # start odometer
              "0x2256": "0807100138a006"}                # 7 jumps, 1 wheelie, best air 800
    harness.control.EnableMcsp(BIKE, json.dumps({"values": values,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    bike = wait_for(lambda: (b := page_state_now().get("bikes", [{}])[0]) and b.get("tricks_all")
                    and b, "all-time tricks", timeout=60)
    assert bike["tricks_all"]["jumps"] == 7 and bike["tricks_all"]["days"] == 1
    assert bike["tricks_all"]["best_air"]["value"] == 800


# ── Rides you can tell apart, and the newest charge ────────────────────────

HOME = (field(1, 0) + field(2, 0) + field(5, 0) + field(10, 87) + field(12, 1234567)
        + field(22, 0))                                   # live data at home, not charging


def test_the_live_charge_is_kept_after_the_link_drops(harness):
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}])
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(SNAPSHOT))      # 87 %, live
    wait_for(lambda: harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "online", "live")
    wait_for(lambda: (page_state_now().get("bikes", [{}])[0].get("charge_latest") or {})
             .get("pct") == 87, "live charge on the page")
    harness.control.Disconnect(BIKE)
    wait_for(lambda: harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "offline", "gone")
    time.sleep(2.5)                                       # the page snapshot refreshes every 2 s
    bike = page_state_now()["bikes"][0]
    assert not bike["live"] and bike["charge_latest"]["pct"] == 87


def test_back_from_a_ride_the_check_reads_the_ride_before_letting_go(harness):
    values = {**VALUES, "0x0089": "0800",                   # not charging
              "0x1818": "08c0d74b",                         # odometer 1240.000 km (+5.4)
              "0x00bc": "0846",                             # 70 %
              "0x2241": "0a06" + b"ride01".hex(), "0x2242": "088092b3d806",
              "0x2245": "08a8ad4b",                         # activity started at 1234.6 km
              "0x2243": "08880e",                           # 30 min riding
              "0x2256": "0805"}                             # 5 jumps
    harness.control.EnableMcsp(BIKE, json.dumps({"values": values,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(HOME))          # seen at home
    wait_for(lambda: harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "online", "live")
    harness.control.Disconnect(BIKE)                                         # rides off
    wait_for(lambda: harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "offline", "gone")
    harness.control.Advertise(BIKE, ADVERT, True)                            # back, still on
    end = window_end(harness, timeout=60)
    assert end["outcome"] == "replies" and end["reason"] == "ride"
    ride = wait_for(lambda: (b := page_state_now().get("bikes", [{}])[0]) and b.get("rides")
                    and b["rides"][0], "the ride on the page")
    assert abs(ride["km"] - 5.43) < 0.01 and ride["used_pct"] == 17
    assert ride["activity"]["tricks"]["jumps"] == 5 and ride["activity"]["moving_s"] == 1800
    assert ride["activity"]["partial"] is False


def test_leaving_for_a_ride_the_check_still_lets_go_at_once(harness):
    values = {**VALUES, "0x0089": "0800", "0x1818": "0887ad4b"}     # same odometer as home
    harness.control.EnableMcsp(BIKE, json.dumps({"values": values,
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(HOME))
    wait_for(lambda: harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "online", "live")
    harness.control.Disconnect(BIKE)
    wait_for(lambda: harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "offline", "gone")
    harness.control.Advertise(BIKE, ADVERT, True)
    end = window_end(harness)
    assert end["outcome"].startswith("not charging") and end["seconds"] < 10


# ── Files from the bike over LBT (option bike_files) ───────────────────────

FILE_DATA = "0a0408011002" + "ab" * 2500                 # 2.5 kB, arrives in 3 chunks


def test_files_are_not_asked_for_while_the_option_is_off(harness):
    harness.control.EnableMcsp(BIKE, json.dumps({"values": {**VALUES, "0x0089": "0801"},
                                                 "files": {"2": {"stat_01": FILE_DATA}},
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}])
    wait_for(lambda: page_state_now().get("bikes"), "page")
    page_action({"action": "get_files", "address": BIKE})
    time.sleep(2)
    assert not [e for e in harness.capture_events() if e["kind"] == "mcsp_window_start"]
    assert harness.mcsp_log()["lbt"] == []


def test_files_are_listed_fetched_and_saved(harness):
    harness.control.EnableMcsp(BIKE, json.dumps({"values": {**VALUES, "0x0089": "0801"},
                                                 "files": {"2": {"stat_01": FILE_DATA},
                                                           "0": {},
                                                           "3": {"user_01": FILE_DATA}},
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}],
                         bike_files=True, env=PEEK)
    wait_for(lambda: page_state_now().get("files_option"), "option on")
    page_action({"action": "get_files", "address": BIKE, "mode": "fetch"})
    harness.control.Advertise(BIKE, ADVERT, True)
    got = wait_for(lambda: next((f for f in (page_state_now().get("bikes", [{}])[0]
                                              .get("bike_files") or [])
                                 if f["kind"] == "file"), None), "file saved", timeout=60)
    assert got["name"] == "stat_01" and got["size"] == len(bytes.fromhex(FILE_DATA))
    saved = harness.tmp / "capture"
    files = list(saved.glob("bike_files/*/*__statistic__stat_01"))
    assert files and files[0].read_bytes() == bytes.fromhex(FILE_DATA)
    # Back on the transfer channels: only ACCEPT and our COMPLETED(count), as the
    # Flow app does; no data. Only the two upload calls on the message bus.
    sent = [e["from_app"] for e in harness.mcsp_log()["lbt"] if "from_app" in e]
    size = len(bytes.fromhex(FILE_DATA))
    assert set(sent) <= {"0200000000", "04" + size.to_bytes(4, "big").hex()} | {
        "04" + n.to_bytes(4, "big").hex() for n in range(0, 200)}          # list sizes
    assert "04" + size.to_bytes(4, "big").hex() in sent
    calls = {m["dst"] & 0x7FFF for m in harness.mcsp_log()["messages"] if m["op"] == 4}
    assert calls == {0x22C2, 0x22C3}
    wait_for(lambda: not page_state_now()["bikes"][0]["files_busy"], "job finished", timeout=90)
    # Every type listed: statistic and data set first, then dev log, user data
    # and trusted data pack; a user-data file is listed but never fetched.
    import mcsp
    lists = [m["body"] for m in harness.mcsp_log()["messages"]
             if m["op"] == 4 and m["dst"] & 0x7FFF == 0x22C2]
    assert lists[:5] == [mcsp.metadata_body(t).hex() for t in (2, 0, 1, 3, 4)]
    fetches = [m["body"] for m in harness.mcsp_log()["messages"]
               if m["op"] == 4 and m["dst"] & 0x7FFF == 0x22C3]
    assert fetches == [mcsp.resource_body(2, "stat_01").hex()]
    user = [f for f in page_state_now()["bikes"][0]["bike_files"]
            if f["kind"] == "list" and f.get("type") == 3]
    assert user and user[0]["files"] == [{"name": "user_01", "size": len(bytes.fromhex(FILE_DATA))}]


def bike_with_files():
    from test_bikefiles import battery_file, du_file, snapshot_file
    names = ["OFF", "ECO", "TOUR+", "eMTB", "TURBO"]
    ids = ["A100GAAAD0", "A100GAAAF0", "A100GAAAE0", "A100GAAAA0"]
    values = {**VALUES, "0x0089": "0801",                                  # charging
              "0x180d": "".join("0a%02x%s" % (len(n), n.encode().hex()) for n in names),
              "0x184e": "".join("0a0c0a0a" + i.encode().hex() for i in ids)}
    files = {"2": {"12289_1796074281.bin": du_file().hex(),
                   "1_1796074284.bin": battery_file().hex()},
             "0": {"14338_1796067728.bin": snapshot_file().hex(), "14342_1796074225.bin": ""}}
    return json.dumps({"values": values, "files": files, "answers_only_app_links": True})


def assert_kept_not_confirmed(harness):
    """Every file transfer ended with INTERRUPT, never our COMPLETED for its size;
    the lists (metadata) were confirmed as before."""
    log = harness.mcsp_log()["lbt"]
    files = [e for e in log if "push" in e and e["push"] != "metadata"]
    sent = [e["from_app"] for e in log if "from_app" in e]
    assert files and sent.count("0500") == len(files)
    from test_bikefiles import battery_file, du_file, snapshot_file
    for data in (du_file(), battery_file(), snapshot_file()):
        assert "04" + len(data).to_bytes(4, "big").hex() not in sent


def files_on_page():
    f = (page_state_now().get("bikes", [{}])[0]).get("from_files") or {}
    ok = f.get("stored_issues") and f.get("battery") and (f.get("assist") or [{}])[0].get("mode") == "ECO"
    return f if ok else None


def test_a_charging_reading_fetches_the_files_and_the_page_shows_them(harness):
    harness.control.EnableMcsp(BIKE, bike_with_files())
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}],
                         bike_files=True, env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    f = wait_for(files_on_page, "values from the files on the page", timeout=90)
    assert [(s["mode"], round(s["pct"])) for s in f["assist"]] == [
        ("ECO", 1), ("TOUR+", 10), ("eMTB", 41), ("TURBO", 48)]
    assert len(f["motor_power"]) == 8 and f["motor_power"][-1] == {"from": 700, "to": 750, "s": 48}
    assert f["battery"]["group_top_mv"] == [4209, 4217] and f["battery"]["cell_temp_c"] == [7.4, 42.9]
    assert {(i["code"], i["ignorable"]) for i in f["stored_issues"]} == {
        ("540002", True), ("112001", True)}
    end = window_end(harness, timeout=90)
    assert end["outcome"] == "replies" and end["reason"] == "charging"
    saved = sorted(p.name.split("__", 1)[1] for p in
                   (harness.tmp / "capture" / "bike_files" / BIKE.replace(":", "")).iterdir())
    assert saved == ["collected_data_set__14338_1796067728.bin",       # the empty file isn't asked for
                     "statistic__12289_1796074281.bin", "statistic__1_1796074284.bin"]
    # Files interrupted instead of confirmed (lists confirmed), then listed again: still there.
    assert_kept_not_confirmed(harness)
    lists = [f for f in page_state_now()["bikes"][0]["bike_files"]
             if f["kind"] == "list" and f.get("type") == 2]
    assert len(lists) == 2 and lists[0]["files"] == lists[1]["files"]


def test_the_next_charging_reading_fetches_only_changed_files(harness):
    harness.control.EnableMcsp(BIKE, bike_with_files())
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], bike_files=True,
                         env={**PEEK, "BOSCH_PEEK_GAP_SEC": "0", "BOSCH_FILES_GAP_SEC": "0"})
    harness.control.Advertise(BIKE, ADVERT, True)
    window_end(harness, timeout=90)
    fetched = lambda: [m for m in harness.mcsp_log()["messages"]
                       if m["op"] == 4 and m["dst"] & 0x7FFF == 0x22C3]
    assert len(fetched()) == 3

    def second_reading():               # a real bike keeps advertising; the fake once per call
        harness.control.Advertise(BIKE, ADVERT, True)
        time.sleep(0.5)
        return len(events(harness, "mcsp_window_end")) >= 2
    wait_for(second_reading, "second reading", timeout=150)
    assert len(fetched()) == 3                                     # nothing new to fetch
    lists = [m for m in harness.mcsp_log()["messages"] if m["op"] == 4 and m["dst"] & 0x7FFF == 0x22C2]
    assert len(lists) >= 4                                         # but it did look


def test_with_read_when_seen_a_bike_that_isnt_charging_is_read_in_full(harness):
    values = json.loads(bike_with_files())
    values["values"]["0x0089"] = "0800"                                   # not charging
    harness.control.EnableMcsp(BIKE, json.dumps(values))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}],
                         bike_files=True, read_when_seen=True, env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    end = window_end(harness, timeout=90)
    assert end["outcome"] == "replies" and end["reason"] == "seen"
    assert wait_for(files_on_page, "values from the files on the page")


def test_with_read_when_seen_a_bike_on_live_data_is_read_once_per_wake(harness):
    """Live data set up: the bike connects by itself, so there's no check when
    it advertises. read_when_seen reads once per wake-up, not again when live
    data comes back after that reading."""
    config = json.loads(bike_with_files())
    config["values"]["0x0089"] = "0800"
    harness.control.EnableMcsp(BIKE, json.dumps(config))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}],
                         bike_files=True, read_when_seen=True, env=PEEK)
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(HOME))       # the bike's LDI link
    wait_for(lambda: [e for e in events(harness, "mcsp_window_start") if e["reason"] == "seen"],
             "a reading when seen on live data", timeout=30)
    wait_for(lambda: harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "offline",
             "live data paused")
    harness.control.Advertise(BIKE, ADVERT, True)
    end = window_end(harness, timeout=90)
    assert end["outcome"] == "replies" and end["reason"] == "seen"
    assert wait_for(files_on_page, "values from the files on the page")
    harness.control.Connect(BIKE, True, True, dbus.ByteArray(HOME))       # live data back
    wait_for(lambda: harness.mqtt.get(f"bosch_ebike/{SLUG}/availability") == "online", "back")
    time.sleep(5)
    assert len(events(harness, "mcsp_window_start")) == 1


def test_assist_modes_are_read_live_with_energy(harness):
    import mcsp
    config = json.loads(bike_with_files())
    per_mode = {"A100GAAAD0": (1500, 30), "A100GAAAF0": (14500, 200),
                "A100GAAAE0": (62800, 1100), "A100GAAAA0": (73600, 1500)}
    reply = lambda m, wh: (lambda inner: b"\x0a" + bytes([len(inner)]) + inner)(
        field(1, m) + field(2, wh))
    config["calls"] = {"0x108c": {mcsp.mode_id_body(i).hex(): reply(*v).hex()
                                  for i, v in per_mode.items()}}
    config["files"] = {}                                        # nothing from the files
    harness.control.EnableMcsp(BIKE, json.dumps(config))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    f = wait_for(lambda: (lambda f: f if len(f.get("assist") or []) == 4
                          and f["assist"][0]["mode"] == "ECO" else None)(
        page_state_now().get("bikes", [{}])[0].get("from_files") or {}), "live assist modes",
        timeout=60)
    assert [(s["mode"], round(s["pct"])) for s in f["assist"]] == [
        ("ECO", 1), ("TOUR+", 10), ("eMTB", 41), ("TURBO", 48)]
    assert f["assist"][3]["wh_per_km"] == 20.4 and f["assist_t"] > 0
    calls = [m for m in harness.mcsp_log()["messages"] if m["op"] == 4 and m["dst"] & 0x7FFF == 0x108C]
    assert len(calls) == 4


def test_files_can_be_taken_without_the_bike_deleting_them(harness):
    config = json.loads(bike_with_files())
    config["values"]["0x0089"] = "0800"                          # not charging: no auto fetch
    harness.control.EnableMcsp(BIKE, json.dumps(config))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}],
                         bike_files=True, env=PEEK)
    wait_for(lambda: page_state_now().get("bikes"), "page")
    page_action({"action": "get_files", "address": BIKE, "mode": "keep"})
    harness.control.Advertise(BIKE, ADVERT, True)
    wait_for(files_on_page, "values from the files on the page", timeout=90)
    window_end(harness, timeout=90)
    assert_kept_not_confirmed(harness)
    page_action({"action": "get_files", "address": BIKE, "mode": "list"})

    def listed_again():
        harness.control.Advertise(BIKE, ADVERT, True)
        time.sleep(0.5)
        lists = [f for f in page_state_now()["bikes"][0].get("bike_files") or []
                 if f["kind"] == "list" and f.get("type") == 2]
        return len(lists) >= 2 and lists[0]
    latest = wait_for(listed_again, "a second list", timeout=120)
    assert [x["name"] for x in latest["files"]] == ["12289_1796074281.bin", "1_1796074284.bin"]


def test_saved_copies_fill_the_page_and_old_run_copies_are_kept(harness):
    """The bike deletes a file once fetched, so saved copies may be all there
    is: copies from before 0.11 sit in a run folder of the debug capture."""
    from test_bikefiles import du_file
    old = harness.tmp / "capture" / "run-20261202-145131" / "bike_files"
    old.mkdir(parents=True)
    (old / "statistic__12289_1796074281.bin").write_bytes(du_file())
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}])
    f = wait_for(lambda: (page_state_now().get("bikes", [{}])[0].get("from_files") or {})
                 .get("motor_power"), "values from the saved copy")
    assert f[-1]["s"] == 48
    kept = harness.tmp / "capture" / "bike_files" / BIKE.replace(":", "") / \
        "20261202-145131__statistic__12289_1796074281.bin"
    assert kept.read_bytes() == du_file()


def test_a_bike_not_ready_to_send_files_is_asked_again(harness):
    """Seen on the real bike right after switching on: NOT_READY to both lists."""
    config = json.loads(bike_with_files())
    config["upload_not_ready"] = 2
    harness.control.EnableMcsp(BIKE, json.dumps(config))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], bike_files=True,
                         env={**PEEK, "BOSCH_FILE_RETRY_SEC": "1"})
    harness.control.Advertise(BIKE, ADVERT, True)
    assert wait_for(files_on_page, "values from the files on the page", timeout=90)
    assert window_end(harness, timeout=60)["outcome"] == "replies"
    lists = [m for m in harness.mcsp_log()["messages"] if m["op"] == 4 and m["dst"] & 0x7FFF == 0x22C2]
    assert len(lists) == 9                    # 2 refused, all 5 types, the 2 again (kept?)


def test_files_are_left_alone_when_switched_off(harness):
    harness.control.EnableMcsp(BIKE, bike_with_files())
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}], env=PEEK)
    harness.control.Advertise(BIKE, ADVERT, True)
    assert window_end(harness, timeout=90)["outcome"] == "replies"
    assert not [m for m in harness.mcsp_log()["messages"]
                if m["op"] == 4 and m["dst"] & 0x7FFF in (0x22C2, 0x22C3)]
    assert not (page_state_now()["bikes"][0].get("from_files") or {})


def test_listing_fetches_no_file(harness):
    harness.control.EnableMcsp(BIKE, json.dumps({"values": {**VALUES, "0x0089": "0801"},
                                                 "files": {"2": {"stat_01": FILE_DATA}, "0": {}},
                                                 "answers_only_app_links": True}))
    harness.start_bridge(open_pairing_on_start=False, bikes=[{"address": BIKE}],
                         bike_files=True, env=PEEK)
    wait_for(lambda: page_state_now().get("files_option"), "option on")
    page_action({"action": "get_files", "address": BIKE, "mode": "list"})
    harness.control.Advertise(BIKE, ADVERT, True)
    listed = wait_for(lambda: next((f for f in (page_state_now().get("bikes", [{}])[0]
                                                 .get("bike_files") or [])
                                    if f["kind"] == "list" and f["files"]), None), "list", timeout=60)
    assert listed["files"] == [{"name": "stat_01", "size": len(bytes.fromhex(FILE_DATA))}]
    wait_for(lambda: not page_state_now()["bikes"][0]["files_busy"], "job finished", timeout=90)
    assert [e["push"] for e in harness.mcsp_log()["lbt"] if "push" in e] == ["metadata"] * 5
    assert {m["dst"] & 0x7FFF for m in harness.mcsp_log()["messages"] if m["op"] == 4} == {0x22C2}
