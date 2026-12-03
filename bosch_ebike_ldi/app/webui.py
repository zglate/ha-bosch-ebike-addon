"""
The add-on's own page in Home Assistant (ingress: "Open web UI", or the
sidebar): an overview of your bikes, each bike's details and actions, adding
a bike, and the debug captures at the bottom.

The server runs in a background thread. It only reads a plain snapshot the
bridge refreshes every 2 s on its main loop, and hands button presses back to
the main loop; it never touches Bluetooth itself. Only the Supervisor's
ingress proxy may connect (Home Assistant has already logged the user in).
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

PORT = int(os.environ.get("BOSCH_WEBUI_PORT", 8099))           # = ingress_port
# The Supervisor's ingress proxy; tests connect from localhost.
ALLOWED_CLIENTS = {"172.30.32.2", "127.0.0.1"}
RUN_NAME = re.compile(r"^run-\d{8}-\d{6}(-\d+)?$")
ACTIONS = {"read", "stop", "add", "start_pairing", "remove", "settings", "replace",
           "test_sound", "repair", "get_files"}
_ZIP_LOCK = threading.Lock()     # one zip at a time: a run can be large


def runs(base: Path | None) -> list[Path]:
    """Run folders, newest first."""
    if base is None or not base.is_dir():
        return []
    return sorted((p for p in base.iterdir() if p.is_dir() and RUN_NAME.match(p.name)),
                  key=lambda p: p.name, reverse=True)


def zip_run(run_dir: Path, out) -> None:
    """Write the run folder as a zip into the file object `out`."""
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(run_dir.iterdir()):
            if path.is_file():
                zf.write(path, f"{run_dir.name}/{path.name}")


def run_list(base: Path | None) -> list[dict]:
    out = []
    for run in runs(base)[:10]:
        size = sum(f.stat().st_size for f in run.iterdir() if f.is_file())
        out.append({"name": run.name, "mb": round(size / 1e6, 1)})
    return out


def make_handler(base: Path | None, state: Callable[[], dict],
                 action: Callable[[str, dict], None]):
    class Handler(BaseHTTPRequestHandler):
        timeout = 10                         # a stalled client can't hold a thread

        def _allowed(self) -> bool:
            if self.client_address[0] in ALLOWED_CLIENTS:
                return True
            self.send_error(403)
            return False

        def do_GET(self):
            if not self._allowed():
                return
            path = self.path.split("?", 1)[0].rstrip("/")
            name = path.rsplit("/", 1)[-1]
            if path in ("", "/") or path.endswith("/index.html"):
                self._send(200, "text/html; charset=utf-8", PAGE.encode())
            elif path == "/api/state":
                body = {**(state() or {}), "runs": run_list(base)}
                self._send(200, "application/json", json.dumps(body, default=str).encode())
            elif base is not None and path.startswith("/download/") and name.endswith(".zip") \
                    and RUN_NAME.match(name[:-4]) and (base / name[:-4]).is_dir():
                with _ZIP_LOCK, tempfile.TemporaryFile() as tmp:
                    zip_run(base / name[:-4], tmp)
                    size = tmp.tell()
                    tmp.seek(0)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(size))
                    self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                    self.end_headers()
                    shutil.copyfileobj(tmp, self.wfile, 1 << 16)
            else:
                self.send_error(404)

        def do_POST(self):
            if not self._allowed():
                return
            if self.path.split("?", 1)[0].rstrip("/") != "/api/action":
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 <= length <= 4096:
                    raise ValueError("length")
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("not an object")
                name = str(body.get("action", ""))
                if name not in ACTIONS:
                    raise ValueError(name)
            except (ValueError, TypeError, OSError):
                self._send(400, "application/json", b'{"ok": false}')
                return
            action(name, {k: v for k, v in body.items() if k != "action"})
            self._send(200, "application/json", b'{"ok": true}')

        def _send(self, code: int, content_type: str, body: bytes):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    return Handler


def start(base_dir: str | None, port: int = PORT, state: Callable[[], dict] = dict,
          action: Callable[[str, dict], None] = lambda a, p: None
          ) -> ThreadingHTTPServer | None:
    """Serve the page in a background thread; never fatal."""
    try:
        server = ThreadingHTTPServer(
            ("0.0.0.0", port),
            make_handler(Path(base_dir) if base_dir else None, state, action))
    except OSError as exc:
        log.warning("Web page not started: %s", exc)
        return None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log.info("Web page on port %d (the app's Open web UI button, or the sidebar)", port)
    return server


# ── The page ─────────────────────────────────────────────────────────────────
# One file, no build step, no external assets (ingress pages can't load them
# reliably). Plain DOM rendering from /api/state every 2 s. All text from the
# bike goes in through textContent, never as HTML.

PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bosch eBike</title>
<style>
:root{
  --bg:#f3f4f6;--card:#ffffff;--text:#111827;--muted:#6b7280;--faint:#9ca3af;--line:#e5e7eb;
  --soft:#f3f4f6;--accent:#2563eb;--accent-soft:#dbeafe;--good:#16a34a;--good-soft:#dcfce7;
  --warn:#b45309;--warn-soft:#fef3c7;--bad:#dc2626;--shadow:0 1px 2px rgba(17,24,39,.06),0 1px 1px rgba(17,24,39,.03)}
@media (prefers-color-scheme:dark){:root{
  --bg:#0f1115;--card:#181b21;--text:#f3f4f6;--muted:#9aa1ad;--faint:#6b7280;--line:#272b33;
  --soft:#20242c;--accent:#3b82f6;--accent-soft:#1e293b;--good:#4ade80;--good-soft:#14281c;
  --warn:#fbbf24;--warn-soft:#2b2310;--bad:#f87171;--shadow:none}}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--text)}
body{font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;
  -webkit-font-smoothing:antialiased}
main{max-width:1040px;margin:0 auto;padding:28px 20px 56px}
.top{display:flex;align-items:center;justify-content:space-between;margin-bottom:22px}
.top h1{font-size:20px;font-weight:650;margin:0;letter-spacing:-.01em}
.card{background:var(--card);border-radius:16px;box-shadow:var(--shadow);border:1px solid var(--line)}
@media (prefers-color-scheme:light){.card{border-color:transparent}}
.pad{padding:22px}
.muted{color:var(--muted)}.small{font-size:13px}
button,.btn{font:inherit;font-weight:550;font-size:14px;border-radius:10px;padding:9px 16px;cursor:pointer;
  border:1px solid var(--line);background:var(--card);color:var(--text);display:inline-flex;align-items:center;gap:8px}
button:hover{border-color:var(--faint)}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff}
@media (prefers-color-scheme:dark){button.ghost,.runs a{color:#93c5fd}}
button.primary:hover{filter:brightness(1.05)}
button.ghost{border-color:transparent;background:transparent;color:var(--accent);padding:6px 8px}
button.danger{color:var(--bad)}
button:disabled{opacity:.55;cursor:default;filter:none}
svg.i{width:18px;height:18px;stroke:currentColor;fill:none;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;flex:none}

/* bike hero */
.hero{display:grid;grid-template-columns:auto 1fr;gap:28px;align-items:center}
.ring{position:relative;width:132px;height:132px}
.ring svg{width:132px;height:132px;transform:rotate(-90deg)}
.ring .track{stroke:var(--soft)}.ring .fill{stroke:var(--good);transition:stroke-dashoffset .6s}
.ring .val{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center}
.ring .pct{font-size:32px;font-weight:650;letter-spacing:-.02em;font-variant-numeric:tabular-nums}
.ring .sub{font-size:12px;color:var(--muted);margin-top:-2px}
.name{font-size:24px;font-weight:650;margin:0;letter-spacing:-.015em}
.model{color:var(--muted);font-size:14px;margin-top:2px}
.pill{display:inline-flex;align-items:center;gap:7px;font-size:13px;font-weight:550;border-radius:999px;
  padding:4px 11px;background:var(--soft);color:var(--muted);margin-top:12px}
.pill .d{width:7px;height:7px;border-radius:50%;background:currentColor}
.pill.live{background:var(--good-soft);color:var(--good)}
.pill.busy{background:var(--accent-soft);color:var(--accent)}
.pill.busy .d{animation:pulse 1.2s infinite}
@keyframes pulse{50%{opacity:.25}}
.fresh{font-size:13px;color:var(--muted);margin-top:10px}
.cta{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-top:16px}
.explain{font-size:13px;color:var(--muted);margin:10px 0 0;max-width:620px}
.alert{font-size:13px;color:var(--warn);background:var(--warn-soft);border-radius:10px;padding:8px 12px;margin-top:12px;
  display:flex;gap:8px;align-items:flex-start}

/* stats */
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-top:16px}
.stat{padding:16px 18px}
.stat .k{font-size:13px;color:var(--muted);display:flex;align-items:center;gap:6px}
.stat .v{font-size:26px;font-weight:650;margin-top:6px;letter-spacing:-.01em;font-variant-numeric:tabular-nums}
.stat .v small{font-size:15px;font-weight:550;color:var(--muted);margin-left:2px}
.stat .h{font-size:12px;color:var(--faint);margin-top:2px}
.bar{height:6px;border-radius:3px;background:var(--soft);margin-top:10px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:3px;background:var(--good)}

/* details */
.cols{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin-top:16px}
.sec h3{display:flex;align-items:center;gap:8px;font-size:15px;font-weight:650;margin:0 0 12px}
.rows{display:grid;grid-template-columns:max-content 1fr;row-gap:10px;column-gap:24px}
.wide{grid-column:1/-1}
.wide .rows{grid-template-columns:max-content 1fr max-content 1fr}
@media (max-width:720px){.wide .rows{grid-template-columns:max-content 1fr}}
.rows .l{color:var(--muted)}.rows .r{text-align:right;font-variant-numeric:tabular-nums;font-weight:500}
.chip{font-size:12px;font-weight:600;border-radius:999px;padding:2px 9px;margin-left:8px;white-space:nowrap}
.chip.ok{background:var(--soft);color:var(--muted)}
.chip.new{background:var(--warn-soft);color:var(--warn)}
.empty{color:var(--muted);font-size:14px}
.msg{padding:12px 0;border-top:1px solid var(--line)}.msg:first-of-type{border-top:none;padding-top:2px}
/* from the bike's files: assist-mode shares, motor power bars, stored codes */
.modes{display:grid;grid-template-columns:max-content 1fr max-content;row-gap:10px;column-gap:14px;align-items:center}
.modes .l{color:var(--muted)}.modes .r{text-align:right;font-variant-numeric:tabular-nums;font-weight:500}
.share{display:flex;align-items:center;gap:8px}
.share .track{flex:1;height:6px;border-radius:3px;background:var(--soft);overflow:hidden}
.share .track i{display:block;height:100%;border-radius:3px;background:var(--accent)}
.share .pct{font-size:12px;color:var(--muted);min-width:32px;text-align:right;font-variant-numeric:tabular-nums}
.spark{display:inline-flex;align-items:flex-end;gap:4px;height:36px}
.spark i{width:12px;border-radius:2px 2px 0 0;background:var(--accent)}
.spark-ax{display:flex;justify-content:space-between;font-size:11px;color:var(--faint);font-weight:400}
details.stored>summary{cursor:pointer;font-size:13px;color:var(--muted)}
details.stored.warn>summary{color:var(--warn)}

/* overview */
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(300px,100%),1fr));gap:16px}
.bike{cursor:pointer;display:flex;gap:18px;align-items:center;transition:transform .12s}
.bike:hover{transform:translateY(-1px)}
.bike .ring,.bike .ring svg{width:84px;height:84px}
.bike .ring .pct{font-size:20px}
.mini{display:flex;gap:16px;margin-top:8px;font-size:13px;color:var(--muted)}
.mini b{color:var(--text);font-weight:600}

/* add */
.steps{list-style:none;padding:0;margin:14px 0 0;display:grid;gap:12px}
.steps li{display:flex;gap:12px;align-items:flex-start}
.steps .n{width:24px;height:24px;border-radius:50%;background:var(--accent-soft);color:var(--accent);
  font-size:13px;font-weight:650;display:flex;align-items:center;justify-content:center;flex:none}
.found{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:14px 0;border-top:1px solid var(--line)}
.found:first-of-type{border-top:none}
.sig{display:inline-flex;gap:2px;align-items:flex-end;height:14px;margin-right:8px;vertical-align:-1px}
.sig i{width:3px;border-radius:1px;background:var(--line)}.sig i.on{background:var(--good)}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:13px}

/* settings / debug */
details.more{margin-top:16px}
details.more>summary{list-style:none;cursor:pointer;padding:16px 22px;font-weight:600;display:flex;align-items:center;gap:8px}
details.more>summary::-webkit-details-marker{display:none}
details.more>summary .chev{margin-left:auto;transition:transform .15s;color:var(--faint)}
details.more[open]>summary .chev{transform:rotate(90deg)}
details.more .body{padding:0 22px 20px}
.form{display:grid;grid-template-columns:1fr 160px auto;gap:12px;align-items:end}
label{display:block;font-size:13px;color:var(--muted);margin-bottom:6px}
input{font:inherit;width:100%;padding:9px 12px;border-radius:10px;border:1px solid var(--line);background:var(--bg);color:var(--text)}
input:focus{outline:2px solid var(--accent-soft);border-color:var(--accent)}
.hint{font-size:12px;color:var(--faint);margin-top:6px}
.sep{height:1px;background:var(--line);margin:18px 0}
.runs a{color:var(--accent);text-decoration:none}
.run{display:flex;justify-content:space-between;padding:8px 0;font-size:13px;border-top:1px solid var(--line)}
.run:first-child{border-top:none}

@media (max-width:720px){
  .hero{grid-template-columns:1fr;justify-items:start;gap:18px}
  .stats{grid-template-columns:1fr 1fr}
  .cols{grid-template-columns:1fr}
  .form{grid-template-columns:1fr}
  main{padding:20px 14px 40px}
}
</style></head><body><main>
<div class="top"><h1>Bosch eBike</h1><div id="topact"></div></div>
<div id="app"><p class="muted">Loading…</p></div>
</main>
<script>
"use strict";
let S = null, view = location.hash.slice(1) || "", busy = false, editing = false;

const $ = (t, attrs, ...kids) => {
  const e = document.createElement(t);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === "class") e.className = v; else if (k.startsWith("on")) e[k] = v;
    else if (v === true) e.setAttribute(k, "");
    else if (v !== undefined && v !== null && v !== false) e.setAttribute(k, v);
  }
  for (const c of kids.flat(Infinity)) if (c !== null && c !== undefined && c !== false)
    e.append(c instanceof Node ? c : document.createTextNode(String(c)));
  return e;
};
const NS = "http://www.w3.org/2000/svg";
const ICONS = {   // simple 24px line icons
  battery: "M3 8h15a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V9a1 1 0 0 1 1-1zM22 11v2",
  heart: "M12 20s-7-4.4-7-10a4 4 0 0 1 7-2.6A4 4 0 0 1 19 10c0 5.6-7 10-7 10z",
  cycle: "M20 11a8 8 0 1 0-2.3 5.7M20 5v6h-6",
  road: "M6 21a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM18 7a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM6 17V11a4 4 0 0 1 4-4h6M18 7v6a4 4 0 0 1-4 4H8",
  clock: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 7v5l3 2",
  motor: "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z",
  plug: "M9 2v6M15 2v6M7 8h10v4a5 5 0 0 1-10 0V8zM12 17v5",
  chip: "M9 3v2M15 3v2M9 19v2M15 19v2M3 9h2M3 15h2M19 9h2M19 15h2M7 5h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V7a2 2 0 0 1 2-2z",
  refresh: "M21 12a9 9 0 1 1-2.6-6.4M21 4v5h-5",
  plus: "M12 5v14M5 12h14",
  back: "M15 18l-6-6 6-6",
  chev: "M9 18l6-6-6-6",
  gear: "M4 7h9M17 7h3M4 17h3M11 17h9M15 9a2 2 0 1 0 0-4 2 2 0 0 0 0 4zM9 19a2 2 0 1 0 0-4 2 2 0 0 0 0 4z",
  info: "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 11v5M12 8h.01",
  live: "M4 12h3l2-6 4 12 2-6h5",
};
function icon(name) {
  const s = document.createElementNS(NS, "svg");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("class", "i");
  const p = document.createElementNS(NS, "path"); p.setAttribute("d", ICONS[name]); s.append(p);
  return s;
}
function ring(pct, sub, size, tone) {
  const r = 44, c = 2 * Math.PI * r, v = pct == null ? 0 : Math.max(0, Math.min(100, pct));
  const s = document.createElementNS(NS, "svg"); s.setAttribute("viewBox", "0 0 100 100");
  for (const [cls, off] of [["track", 0], ["fill", c * (1 - v / 100)]]) {
    const ci = document.createElementNS(NS, "circle");
    ci.setAttribute("cx", 50); ci.setAttribute("cy", 50); ci.setAttribute("r", r);
    ci.setAttribute("fill", "none"); ci.setAttribute("stroke-width", 8); ci.setAttribute("class", cls);
    ci.setAttribute("stroke-linecap", "round");
    if (cls === "fill") { ci.setAttribute("stroke-dasharray", c); ci.setAttribute("stroke-dashoffset", off);
      if (tone) ci.setAttribute("style", "stroke:var(--" + tone + ")");
      if (pct == null) ci.setAttribute("stroke-opacity", 0); }
    s.append(ci);
  }
  return $("div", {class: "ring"}, s, $("div", {class: "val"},
    $("div", {class: "pct"}, pct == null ? "—" : Math.round(pct) + "%"),
    sub ? $("div", {class: "sub"}, sub) : null));
}

const fmt = (v, d = 0) => (v === null || v === undefined || v === "") ? null :
  Number(v).toLocaleString(undefined, {minimumFractionDigits: d, maximumFractionDigits: d});
function ago(iso) {
  if (!iso) return null;
  const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  if (s < 90) return "just now";
  if (s < 5400) return Math.round(s / 60) + " min ago";
  if (s < 129600) return Math.round(s / 3600) + " h ago";
  return Math.round(s / 86400) + " days ago";
}
// The % the bike's display shows (no reserve); the battery's own figure only
// if the bike hasn't sent that one yet.
// Live value, else the newest from live data or readings (charge_latest),
// else the last full reading.
const charge = b => b.ldi.battery_soc ?? (b.charge_latest || {}).pct ?? b.mcsp.charge_for_rider
  ?? b.mcsp.state_of_charge ?? null;
function dur(min) {
  if (min == null) return null;
  const h = Math.floor(min / 60), m = Math.round(min % 60);
  return h ? h + " h " + (m ? m + " min" : "") : m + " min";
}
function day(t) {
  return new Date(t * 1000).toLocaleDateString(undefined, {month: "short", day: "numeric"});
}
const km = b => b.ldi.odometer_km ?? (b.mcsp.odometer_m != null ? b.mcsp.odometer_m / 1000 : null);
const charging = b => b.ldi.charger_connected ?? (b.charge_latest || {}).charger
  ?? b.mcsp.charging_active ?? null;
// The charge ring shows what the bike says now, or a recent value with its
// age ("96% · 29 min ago"). Older than RECENT_SEC it is unknown: the last
// value could be days old.
const RECENT_SEC = 6 * 3600;
const current = b => b.live || b.reading;
// When the charge shown offline was read: the full reading's own time, not
// "last heard" (an advert says nothing about the charge).
const valueTime = b => (b.charge_latest || {}).at || b.mcsp.last_seen
  || (b.last_good && b.last_good.at) || null;
const recent = b => !current(b) && valueTime(b)
  && (Date.now() - Date.parse(valueTime(b))) / 1000 < RECENT_SEC;
// The ring always shows the last known charge: in colour (red / amber /
// green by level) while the bike is connected, grey with its age otherwise.
const ringPct = b => charge(b);
const ringSub = b => current(b) ? (charging(b) ? "charging" : null)
  : charge(b) != null && valueTime(b) ? ago(valueTime(b)) : "unknown";
const ringTone = b => {
  const p = charge(b);
  if (!current(b) || p == null) return "faint";
  return p <= 20 ? "bad" : p <= 50 ? "warn" : "good";
};
const hasDetails = b => b.mcsp.battery_health != null || b.mcsp.charge_cycles != null;

function status(b) {
  if (b.repairing) return ["busy", "Pairing again: waiting for the bike…"];
  if (b.reading) return ["busy", "Reading full details…"];
  if (b.live) return ["live", (b.live_now ? "Live data" : "Connected") +
    (charging(b) ? " · charging" : "")];
  const seen = ago(b.last_seen);
  return ["", seen ? "Not connected · last heard " + seen : "Not heard yet"];
}
const REASON = {peek: "when plugged in", charging: "while charging", button: "on request",
                explored: "on request", ride: "after a ride", "sound test": "on request",
                files: "on request", seen: "when the bike was seen"};
function freshness(b) {
  const why = b.last_good && REASON[b.last_good.reason];
  if (b.last_good) return "Full details from " + ago(b.last_good.at) + (why ? " (" + why + ")" : "");
  return "No full details yet";
}
// Outcomes worth telling the user about, in plain words. Routine ones stay quiet.
function problem(b) {
  const r = b.last_read; if (!r || b.reading) return null;
  if (b.last_good && Date.parse(b.last_good.at) >= Date.parse(r.at)) return null;
  const o = r.outcome || "";
  if (o.startsWith("not charging") || o.startsWith("no charger answer") || o.startsWith("stopped")
      || o === "replies" || o === "app stopped") return null;
  let why = "it didn't finish";
  if (o.startsWith("no advertisement")) why = "nothing heard from the bike. Switch it on near " +
    "Home Assistant and try again";
  else if (o.startsWith("connect failed")) why = "the bike turned the connection down. That " +
    "usually means the Flow app is connected to it: close the Flow app and try again";
  else if (o.includes("sent nothing")) why = "the bike didn't answer";
  else if (o.includes("reconnected for LDI")) why = "the bike reconnected for live data first; try again";
  return "Reading full details " + ago(r.at) + " didn't work: " + why + ".";
}

async function act(action, extra) {
  busy = true; render();
  try {
    await fetch("api/action", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(Object.assign({action}, extra || {}))});
  } finally { setTimeout(() => { busy = false; load(); }, 700); }
}
const go = v => { view = v; location.hash = v; editing = false; render(); window.scrollTo(0, 0); };

function stat(ic, label, value, unit, hint, barPct) {
  return $("div", {class: "card stat"},
    $("div", {class: "k"}, icon(ic), label),
    $("div", {class: "v"}, value ?? "—", value != null && unit ? $("small", {}, unit) : null),
    hint ? $("div", {class: "h"}, hint) : null,
    barPct != null ? $("div", {class: "bar"}, $("i", {style: "width:" + barPct + "%"})) : null);
}
function rows(list) {
  const items = list.filter(r => r && r[1] !== null && r[1] !== undefined);
  return $("div", {class: "rows"}, items.map(([l, r]) => [$("div", {class: "l"}, l), $("div", {class: "r"}, r)]));
}
function section(ic, title, content) {
  return $("div", {class: "card pad sec"}, $("h3", {}, icon(ic), title), content);
}

function healthHint(b) {
  const f = b.health_first, m = b.mcsp;
  if (!f || m.battery_health == null) return null;
  const when = new Date(f.at).toLocaleDateString(undefined, {month: "short", day: "numeric"});
  return f.value === m.battery_health ? "same as on " + when : "was " + f.value + "% on " + when;
}
function statsCard(b) {
  const s = b.stats || {};
  const lc = s.last_charge, ch = s.charging, lr = s.last_ride;
  const rows = [];
  if (ch && !ch.full && b.live) rows.push(["Charging now", (ch.soc != null ? Math.round(ch.soc) + "%" : "—") +
    (ch.minutes_to_full != null ? " · full in about " + dur(ch.minutes_to_full) : "")]);
  if (lc) rows.push(["Last charge", Math.round(lc.start_soc) + "% → " + Math.round(lc.end_soc) +
    "% in " + dur(lc.minutes) + " (" + day(lc.start_t) + ")"]);
  if (s.full_charge_minutes) rows.push(["A full charge takes about", dur(s.full_charge_minutes)]);
  if (s.wh_per_km) rows.push(["Energy per km", fmt(s.wh_per_km, 1) + " Wh/km"]);
  if (s.range_full_km) rows.push(["A full battery is good for", "about " + s.range_full_km +
    " km the way you ride"]);
  if (s.charges) rows.push(["Recorded", s.charges + (s.charges === 1 ? " charge" : " charges") +
    (s.km_recorded ? " · " + fmt(s.km_recorded, 1) + " km of riding" : "")]);
  return section("cycle", "Charging & riding", rows.length ? rowsEl(rows)
    : $("div", {class: "empty"}, "Builds up as you charge and ride."));
}
// Rides: one per stretch the odometer moved between sightings of the bike
// (charged in between or not), newest first. Riding time, speed and tricks
// come from the bike's own activity when it was read after the ride.
function rideCard(b) {
  const rides = b.rides || [];
  if (!rides.length && !b.tricks_all) return null;
  const items = rides.map(r => {
    const a = r.activity, t = (a && a.tricks) || {};
    const start = (a && a.start_t) || r.from_t;
    const when = new Date(start * 1000).toLocaleString(undefined,
      {weekday: "short", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit"});
    const tricks = trickText({1: t.jumps, 2: t.wheelies, 3: t.manuals, 13: t.stoppies});
    const facts = [
      fmt(r.km, 1) + " km",
      r.used_pct != null ? Math.round(r.used_pct) + "% battery" + (r.wh ? " (" + fmt(r.wh) + " Wh)" : "") : null,
      a && a.moving_s ? dur(a.moving_s / 60) + " riding" : null,
      a && a.max ? "top " + fmt(a.max, 1) + " km/h" : null,
      tricks ? (a.partial ? "at least " : "") + tricks : null,
      t.air ? "best air " + secs(t.air) : null,
    ].filter(Boolean).join(" · ");
    return $("div", {class: "ride"}, $("div", {style: "font-weight:600"}, when),
                                       $("div", {class: "small"}, facts));
  });
  const card = section("road", "Rides", [
    items.length ? $("div", {style: "display:grid;gap:10px"}, items)
      : $("div", {class: "empty"}, "Shows up after the next ride."),
    allTimeTricks(b)]);
  card.classList.add("wide");
  return card;
}
const secs = ms => fmt(ms / 1000, 1) + " s";           // the bike's durations: ms (to be confirmed)
function trickText(t) {
  const n = k => t[k] ?? t[String(k)] ?? 0;
  return [["jump", n(1)], ["wheelie", n(2)], ["manual", n(3)], ["stoppie", n(13)]]
    .filter(([, c]) => c).map(([w, c]) => c + " " + w + (c === 1 ? "" : "s")).join(" · ");
}
// All-time tricks: added up by this app, one entry per activity it read.
function allTimeTricks(b) {
  const a = b.tricks_all;
  if (!a) return null;
  const counts = trickText({1: a.jumps, 2: a.wheelies, 3: a.manuals, 13: a.stoppies});
  const best = a.best_air ? "biggest air " + secs(a.best_air.value) +
    (a.best_air.t ? " (" + day(a.best_air.t) + ")" : "") : null;
  return $("div", {class: "hint", style: "margin-top:12px"},
    $("b", {}, "All time: "), [counts, best].filter(Boolean).join(" · ") || "no tricks yet",
    " (counted over " + a.days + " ride" + (a.days === 1 ? "" : "s") + " with tricks)");
}
function rowsEl(list) {
  return $("div", {class: "rows"}, list.map(([l, r]) => [$("div", {class: "l"}, l), $("div", {class: "r"}, r)]));
}

// ── From the bike's own files (fetched while charging; bikefiles.py) ─────────
const files = b => b.from_files || {};
const span = s => { s = Math.round(s || 0); return s < 60 ? s + " s" : s < 3600 ? Math.round(s / 60) + " min"
  : fmt(s / 3600, 1) + " h"; };
// The files are snapshots: say when the bike wrote them (lifetime or per period
// isn't known yet, so no "since").
const asOf = t => t ? " (as of " + day(t) + ")" : "";

// Range per mode, with the share of your riding in each mode beside it.
function rangeCard(b) {
  const ranges = b.mcsp.range_by_mode || {}, split = files(b).assist || [];
  const share = Object.fromEntries(split.map(s => [s.mode, s]));
  const modes = [...Object.keys(ranges), ...split.map(s => s.mode).filter(n => !(n in ranges))];
  if (!modes.length) return section("road", "Range", $("div", {class: "empty"}, "Shown after a full reading."));
  const top = Math.max(...split.map(s => s.pct), 1);
  const hint = [Object.keys(ranges).length ? "Range: the bike's own estimate for the charge at the last full reading." : null,
    split.length ? "Bars: how much of your riding was in each mode" + (files(b).assist_t
      ? " (the bike's own count, read " + ago(new Date(files(b).assist_t * 1000).toISOString()) + ")."
      : ", from the bike's records" + asOf(files(b).drive_file_t) + ".") : null];
  return section("road", "Range", [
    $("div", {class: "modes"}, modes.map(mode => {
      const s = share[mode];
      return [$("div", {class: "l"}, mode),
        $("div", {class: "share", title: s ? fmt(s.km, 1) + " km in " + mode +
          (s.wh_per_km ? " · " + fmt(s.wh_per_km, 1) + " Wh/km" : "") : ""}, s ? [
          $("span", {class: "track"}, $("i", {style: "width:" + Math.max(2, 100 * s.pct / top) + "%"})),
          $("span", {class: "pct"}, (s.pct < 1 ? "<1" : Math.round(s.pct)) + "%")] : null),
        $("div", {class: "r"}, ranges[mode] != null ? fmt(ranges[mode]) + " km" : "—")];
    })),
    $("div", {class: "hint", style: "margin-top:12px"}, hint.filter(Boolean).join(" "))]);
}

// Time at each motor power band (100 W up), as small bars.
function powerBars(bands) {
  const max = Math.max(...bands.map(x => x.s), 1);
  return $("div", {style: "display:inline-block"},
    $("div", {class: "spark"}, bands.map(x => $("i", {style: "height:" + Math.max(3, 100 * x.s / max) + "%",
      title: x.from + "–" + x.to + " W: " + span(x.s)}))),
    $("div", {class: "spark-ax"}, $("span", {}, bands[0].from), $("span", {}, bands[bands.length - 1].to + " W")));
}

// The highest voltage each cell group has reached (not one simultaneous reading):
// shown as measured, without a verdict.
function balanceText(bat) {
  const t = bat && bat.group_top_mv;
  if (!t) return null;
  return fmt(t[0] / 1000, 3) + "–" + fmt(t[1] / 1000, 3) + " V (" + (t[1] - t[0]) + " mV apart)";
}

// Stored fault codes (history, not current messages), folded away.
function storedCodes(b) {
  const list = files(b).stored_issues || [];
  if (!list.length) return null;
  const ignorable = list.every(i => i.ignorable);
  const n = list.length + " older code" + (list.length > 1 ? "s" : "") + " stored";
  return $("details", {class: "stored" + (ignorable ? "" : " warn")},
    $("summary", {}, n + (ignorable ? (list.length > 1 ? ", Bosch says all can be ignored" : ", Bosch says it can be ignored") : "")),
    list.map(i => $("div", {class: "small", style: "margin-top:6px"},
      $("b", {style: "font-weight:550"}, i.title || "Unknown code"), " · " + (i.component || "") + " · code " + i.code +
      " · " + i.count + "× · last " + (i.at ? day(i.at) : "—") + (i.ignorable ? " · can be ignored" : ""))),
    $("div", {class: "hint"}, "From the bike's own records; the Flow app can't clear them."));
}

function bikePage(b) {
  const m = b.mcsp, [cls, text] = status(b), p = charge(b), ch = charging(b);
  const readAt = valueTime(b);
  const seenDay = readAt ? new Date(readAt).toLocaleDateString(undefined,
    {month: "short", day: "numeric"}) : null;
  const details = hasDetails(b);
  const fw = b.firmware || [];
  const updates = fw.filter(f => f.newer);
  const issue = problem(b);
  const REMOTE_LOW = 20;
  const remoteLow = m.remote_battery != null && m.remote_battery <= REMOTE_LOW;
  const remoteList = Object.values(m.remotes || {});
  const remoteText = !remoteList.length ? null : remoteList.map(r => r.level + "%").join(" · ") +
    (remoteList[0].at ? " (" + ago(remoteList[0].at) + ")" : "");

  const hero = $("div", {class: "card pad hero"},
    ring(ringPct(b), ringSub(b), null, ringTone(b)),
    $("div", {},
      $("h2", {class: "name"}, b.name),
      $("div", {class: "model"}, [b.model, b.battery].filter(Boolean).join(" · ") || "Bosch smart system"),
      $("div", {class: "pill " + cls}, $("span", {class: "d"}), text),
      $("div", {class: "fresh"}, freshness(b)),
      issue ? $("div", {class: "alert"}, icon("info"), issue) : null,
      b.repairing ? pairingModeHelp(b) : (b.trouble >= 3 ? $("div", {class: "alert"}, icon("info"),
        $("div", {}, "The bike has turned down " + b.trouble + " connections in a row. If the Flow " +
          "app is closed and it keeps happening, the bike may have lost its pairing with this app " +
          "(for example after removing and re-adding it in the Flow app). ",
          $("button", {style: "margin-top:8px", disabled: busy,
                       onclick: () => act("repair", {address: b.address})}, "Pair again"))) : null),
      remoteLow ? $("div", {class: "alert"}, icon("info"), "Remote battery low (" +
        m.remote_battery + "%): replace the remote's coin cell soon.") : null,
      $("div", {class: "cta"},
        b.reading
          ? $("button", {onclick: () => act("stop"), disabled: busy}, "Stop")
          : $("button", {class: "primary", onclick: () => act("read", {address: b.address}), disabled: busy},
              icon("refresh"), "Read full details")),
      $("p", {class: "explain"}, b.reading
        ? "This takes about a minute. The Flow app can't connect to the bike until it's done."
        : "Battery health, charge cycles, motor hours, temperatures and software versions come " +
          "straight from the bike. They're read automatically when you plug it in. To read them now, " +
          "keep the bike switched on and parked; the Flow app can't connect for about a minute.")));

  const stats = $("div", {class: "stats"},
    stat("heart", "Battery health", fmt(m.battery_health), "%", !details ? "after a full reading"
         : healthHint(b), m.battery_health ?? null),
    stat("cycle", "Charge cycles", fmt(m.charge_cycles, 1), null, details ? "full cycles so far" : "after a full reading"),
    stat("road", "Distance", fmt(km(b)), "km", "odometer"),
    stat("clock", "Motor hours", fmt(m.motor_support_hours), "h",
         m.power_on_hours != null ? fmt(m.power_on_hours) + " h switched on" : "after a full reading"));

  const swRows = fw.length ? $("div", {class: "rows"}, fw.map(f => [
      $("div", {class: "l"}, f.title),
      $("div", {class: "r"}, f.installed,
        f.newer ? $("span", {class: "chip new"}, f.latest + " available")
          : f.latest ? $("span", {class: "chip ok"}, "latest") : null)]))
    : $("div", {class: "empty"}, "Shown after a full reading.");
  const msgs = m.messages || [], stored = storedCodes(b);
  const bat = files(b).battery, power = files(b).motor_power;
  const messages = !msgs.length ? (stored ? $("div", {class: "card pad", style: "margin-top:16px;padding-top:14px;padding-bottom:14px"},
      $("div", {class: "small muted", style: "margin-bottom:2px"}, "No messages from the bike"), stored) : null)
    : $("div", {class: "card pad sec", style: "margin-top:16px"},
    $("h3", {}, icon("info"), "Messages from the bike"),
    msgs.map(f => $("div", {class: "msg"},
      $("div", {}, $("span", {class: "chip " + (f.severity === "Info" ? "ok" : "new"),
        style: "margin-left:0;margin-right:8px"}, f.severity || "Message"),
        $("span", {class: "muted small"}, f.component)),
      $("div", {style: "margin-top:6px;font-weight:550"}, f.title),
      f.description ? $("div", {class: "small muted", style: "margin-top:2px"}, f.description) : null,
      f.measures ? $("div", {class: "small", style: "margin-top:4px"}, f.measures) : null,
      $("div", {class: "hint"}, "Code " + f.code))),
    stored ? $("div", {style: "margin-top:10px"}, stored) : null);
  const cols = $("div", {class: "cols"},
    rideCard(b),
    statsCard(b),
    section("battery", "Battery", details || p != null || bat ? rows([
      ["Charge", p == null ? null : current(b) ? Math.round(p) + "%"
        : Math.round(p) + "%" + (readAt ? " · " + (recent(b) ? ago(readAt) : "on " + seenDay) : "")],
      ["Energy left", fmt(m.remaining_energy) && fmt(m.remaining_energy) + " Wh"],
      ["Usable energy when full", fmt(m.system_usable_energy) && fmt(m.system_usable_energy) + " Wh"],
      ["Capacity", fmt(m.battery_capacity, 1) && fmt(m.battery_capacity, 1) + " Ah"],
      ["Temperature", fmt(m.battery_temperature, 1) && fmt(m.battery_temperature, 1) + " °C"],
      ["Energy delivered so far", fmt(m.lifetime_delivered_wh) && fmt(m.lifetime_delivered_wh) + " Wh"],
      ["Remote battery", remoteText],
      [$("span", {title: "The highest voltage each of the " + ((bat && bat.cell_groups) || "") +
          " cell groups has reached, from the bike's records" + asOf(files(b).battery_file_t) +
          ". Groups drifting apart over time can be an early sign of a weak group."},
        "Cell group peaks"), balanceText(bat)],
      [$("span", {title: "Lowest and highest of the battery's cell-side sensors, from its records" +
          asOf(files(b).battery_file_t) + "." + ((bat && bat.other_sensor_max_c || []).length
          ? " Its other sensors (probably the electronics) reached " +
            bat.other_sensor_max_c.map(c => fmt(c) + " °C").join(" and ") + "." : "")},
        "Battery temperature range"),
       bat && bat.cell_temp_c ? fmt(bat.cell_temp_c[0]) + "–" + fmt(bat.cell_temp_c[1]) + " °C" : null],
    ]) : $("div", {class: "empty"}, "Shown after a full reading.")),
    section("plug", "Charging", rows([
      ["Charger", !current(b) ? (recent(b) && ch != null
          ? (ch ? "Plugged in" : "Not plugged in") + " · " + ago(readAt) : "Unknown")
        : ch == null ? "—" : !ch ? "Not plugged in"
        : (p != null && p >= 100) ? "Plugged in · full" : "Plugged in · charging"],
      ["Charging mode", m.charging_mode ?? "—"],
      ["Charge limit", m.charge_limit != null ? m.charge_limit + "%" : (m.charging_mode ? "None set" : "—")],
    ])),
    rangeCard(b),
    section("motor", "Motor", details || power ? [rows([
      ["Hours with motor help", fmt(m.motor_support_hours) && fmt(m.motor_support_hours) + " h"],
      ["Hours switched on", fmt(m.power_on_hours) && fmt(m.power_on_hours) + " h"],
      ["Temperature", fmt(m.drive_pcb_temperature, 1) && fmt(m.drive_pcb_temperature, 1) + " °C"],
      ["Time at each motor power", power ? powerBars(power) : null],
      [power ? "At full power (" + power[power.length - 1].from + "–" + power[power.length - 1].to + " W)" : "",
       power ? span(power[power.length - 1].s) : null],
    ]), power ? $("div", {class: "hint", style: "margin-top:12px"},
      "Motor power from the bike's own records" + asOf(files(b).drive_file_t) + "; hover a bar for its time.") : null]
      : $("div", {class: "empty"}, "Shown after a full reading.")),
    section("chip", "Software", [swRows,
      updates.length ? $("div", {class: "hint", style: "margin-top:12px"},
        "Install updates with the Bosch Flow app.") : null]));

  // Always offered: after a new display/controller, a Flow app reinstall or a
  // removed accessory, the app has to be added in the Flow app again.
  const live = $("details", {class: "card more"},
    $("summary", {}, icon("live"), "Live bike data", $("span", {class: "muted small", style: "font-weight:400"},
      b.live_setup ? "· set up · add again if it stopped working"
        : "· charge as it happens, and speed and power when riding"),
      $("span", {class: "chev"}, icon("chev"))),
    $("div", {class: "body"},
      $("p", {class: "small", style: "margin-top:0"},
        "Bosch's live feed. Without it, charge and health are read when the bike wakes (at plug-in, " +
        "then about every 2 hours on the charger). With it, the bike streams to Home Assistant " +
        "whenever it's on or charging: charge and charger in real time, so “full in about…”, the " +
        "fully-charged notice and the charging history are accurate; and while riding, speed, cadence " +
        "and your pedalling power."),
      b.live_now ? $("p", {class: "small"}, $("b", {}, "Working: the bike is sending live data now.")) : null,
      $("p", {class: "small"}, b.live_setup
        ? "If it stopped, for example after fitting a new display or controller, add this app in the " +
          "Flow app again. If it's still listed under Components but not working, remove that entry first:"
        : "To set it up, add this app as an accessory in the Flow app:"),
      $("ol", {class: "small", style: "margin:0 0 14px;padding-left:20px"},
        $("li", {}, "Press Start pairing below (it stays open for 5 minutes, and closes by itself " +
          "once live data arrives)."),
        $("li", {}, "In the Flow app: your bike → Settings → Components → Add new device."),
        $("li", {}, "Pick “" + (S.bridge_name || "Home Assistant Reader") + "”.")),
      $("button", {disabled: busy || S.pairing_open, onclick: () => act("start_pairing")},
        S.pairing_open ? "Pairing open · " + mmss(S.pairing_left) + " left" : "Start pairing"),
      S.pairing_open ? $("div", {class: "hint", style: "margin-top:8px"},
        "Now add “" + (S.bridge_name || "Home Assistant Reader") + "” in the Flow app.") : null));

  const settings = $("details", {class: "card more"},
    $("summary", {}, icon("gear"), "Bike settings", $("span", {class: "chev"}, icon("chev"))),
    $("div", {class: "body"},
      $("div", {class: "form"},
        $("div", {}, $("label", {for: "nm"}, "Name"),
          $("input", {id: "nm", value: b.name, maxlength: 40,
            onfocus: () => editing = true, onblur: () => editing = false})),
        $("div", {}, $("label", {for: "wh"}, "Battery size (Wh)"),
          $("input", {id: "wh", type: "number", min: 100, max: 5000, step: 1, value: b.battery_wh,
            onfocus: () => editing = true, onblur: () => editing = false})),
        $("button", {onclick: () => { editing = false; act("settings", {address: b.address,
          name: document.getElementById("nm").value, battery_wh: document.getElementById("wh").value}); }},
          "Save")),
      $("div", {class: "hint"}, "Battery size is only used to estimate the remaining energy."),
      $("div", {class: "sep"}),
      b.configured
        ? $("div", {class: "hint"}, "This bike is listed in the app's configuration; remove it there.")
        : $("button", {class: "danger", disabled: busy, onclick: () => {
            if (confirm("Remove " + b.name + "? You can add it again later.")) { act("remove", {address: b.address}); go(""); }
          }}, "Remove this bike"),
      $("div", {class: "hint", style: "margin-top:10px"}, "Bluetooth address " + b.address),
      $("div", {class: "sep"}),
      $("div", {style: "font-weight:600;margin-bottom:4px"}, "Pair again"),
      $("div", {class: "hint", style: "margin-bottom:6px"},
        "If the bike keeps turning this app down with the Flow app closed, for example after you " +
        "removed and re-added the bike in the Flow app. Keeps the name, history and Home Assistant " +
        "entities. Afterwards add this app in the Flow app again for live data."),
      b.repairing ? $("div", {class: "pill busy"}, $("span", {class: "d"}), "Waiting for the bike…")
        : $("button", {disabled: busy, onclick: () => act("repair", {address: b.address})}, "Pair again"),
      $("div", {class: "sep"}),
      replaceBox(b)));

  return [S.bikes.length > 1 ? $("button", {class: "ghost", style: "margin:-6px 0 10px -8px",
      onclick: () => go("")}, icon("back"), "All bikes") : null,
    hero, stats, messages, cols, live, soundBox(b), settings, debugBox()];
}

const mmss = s => Math.floor((s || 0) / 60) + ":" + String((s || 0) % 60).padStart(2, "0");

// While pairing again: how to put this bike in pairing mode.
function pairingModeHelp(b) {
  const display = /kiox|purion|intuvia|nyon/i.test(((b.firmware || []).find(f =>
    f.title === "Controller") || {}).product || "");
  return $("div", {class: "alert"}, icon("info"), $("div", {},
    $("b", {}, "Put the bike in pairing mode now. "),
    display ? "Switch it on and open the display's Bluetooth / pairing screen (hold the on/off " +
      "button for more than 3 seconds)."
      : "Switch it on, hold the System Controller's on/off button for more than 3 seconds until " +
        "the top bar flashes blue.",
    " This app pairs as soon as it hears the bike (up to 3 minutes), then opens pairing for the " +
    "Flow app step under Live bike data."));
}

// Sound test (option `sounds`): Bosch's own sound, one test tone (its length
// by ear tells the bike's time unit), then the tune from the options.
function soundBox(b) {
  if (!S.sounds) return null;
  const tune = S.tune || {};
  const step = (key, label, hint, disabled) => $("div", {class: "found"},
    $("div", {}, $("div", {style: "font-weight:600"}, label), $("div", {class: "small muted"}, hint)),
    b.sound_pending === key ? $("span", {class: "pill busy", style: "margin:0"}, $("span", {class: "d"}), "Playing…")
      : $("button", {disabled: busy || disabled || b.sound_pending,
                     onclick: () => act("test_sound", {address: b.address, step: key})}, "Play"));
  const results = (b.sound_tests || []).map(r => $("div", {class: "small"},
    ago(r.at) + ": " + (r.sound || "?") + " → " +
    (r.status === "SUCCESS" ? "the bike accepted it" : r.status) + (r.reply ? " (reply " + r.reply + ")" : "")));
  return $("details", {class: "card more", open: true},
    $("summary", {}, icon("live"), "Sound test", $("span", {class: "muted small", style: "font-weight:400"},
      "· experimental"), $("span", {class: "chev"}, icon("chev"))),
    $("div", {class: "body"},
      $("p", {class: "small", style: "margin-top:0"},
        "Plays on the display's buzzer. Keep the bike switched on and standing still near Home " +
        "Assistant, with the Flow app closed; each Play connects like Read full details. " +
        "The buzzer is loud: keep your head back."),
      step("positive", "1. Bosch's own sound", "Shows whether the bike plays sounds for this app at all."),
      step("tone", "2. One test tone", "1000 Hz with length 1000: about 1 second means milliseconds."),
      step("tune", "3. Your tune", tune.error ? "The tune option has a problem: " + tune.error
        : tune.notes ? tune.notes + " notes" : "Set a tune in the app's options first.",
        !tune.notes),
      results.length ? $("div", {style: "margin-top:10px"}, results) : null));
}

// Replace controller: a new display or controller (e.g. Kiox 400C) can give
// the bike a new Bluetooth address. Pick it here; the bike keeps its name,
// history and Home Assistant entities. Remotes are never offered.
function replaceBox(b) {
  const title = $("div", {style: "font-weight:600;margin-bottom:4px"}, "Replace controller");
  if (b.configured) return $("div", {}, title, $("div", {class: "hint"},
    "This bike is listed in the app's configuration; change its address there."));
  const pending = (S.replacing || {})[b.address];
  if (pending) return $("div", {}, title, $("div", {class: "pill busy", style: "margin:4px 0"},
    $("span", {class: "d"}), S.waiting_for === pending ? "Waiting for " + pending + "…"
      : "Pairing " + pending + "…"));
  // New devices heard nearby, plus another bike already added by mistake
  // (e.g. the new display paired through Start pairing): that one merges.
  const options = (S.nearby || []).filter(n => !/remote/i.test(n.name || ""))
    .concat(S.bikes.filter(o => o.address !== b.address).map(o => ({address: o.address,
      rssi: null, other: o.name,
      name: "Already added as “" + o.name + "”. Only if that is this same bike's new display or controller"})));
  const list = options.length ? options.map(n => $("div", {class: "found"},
    $("div", {}, $("div", {}, bars(n.rssi), $("span", {class: "mono"}, n.address)),
      $("div", {class: "small muted", style: "margin-top:2px"}, n.name || "Bosch eBike")),
    $("button", {disabled: busy, onclick: () => {
      if (confirm("Only continue if you fitted a new display or controller to " + b.name +
                  " and " + n.address + " is that same bike.\n\nTo add a different eBike, cancel and " +
                  "use Add another bike instead.\n\n" + b.name + " will move to " + n.address +
                  (n.other ? " (merging “" + n.other + "” into it)" : "") + ", keeping its history " +
                  "and Home Assistant entities, and " + b.address + " is unpaired."))
        act("replace", {address: b.address, new_address: n.address});
    }}, "Use this one")))
    : [$("div", {class: "empty", style: "padding:6px 0"},
        "No new Bosch device heard. Switch the bike on next to Home Assistant.")];
  return $("div", {}, title,
    $("div", {class: "hint", style: "margin-bottom:6px"},
      $("b", {}, "Only for this same bike after fitting a new display or controller"),
      " (e.g. a Kiox 400C), when the bike starts showing up as a new device. ",
      $("b", {}, "Adding a second eBike? Don't use this"), ": use Add another bike instead. " +
      "Replacing keeps this bike's name, history and Home Assistant entities and unpairs " +
      b.address + ". If live data stops afterwards, add this " +
      "app in the Flow app again (Live bike data, above)."),
    list);
}

function overview() {
  return [$("div", {class: "grid"}, S.bikes.map(b => {
    const [cls, text] = status(b), m = b.mcsp;
    return $("div", {class: "card pad bike", onclick: () => go(b.address)},
      ring(ringPct(b), ringSub(b), null, ringTone(b)),
      $("div", {},
        $("div", {style: "font-weight:650;font-size:17px"}, b.name),
        $("div", {class: "pill " + cls, style: "margin-top:6px"}, $("span", {class: "d"}), text),
        $("div", {class: "mini"},
          $("span", {}, "Health ", $("b", {}, m.battery_health != null ? m.battery_health + "%" : "—")),
          $("span", {}, $("b", {}, km(b) != null ? fmt(km(b)) + " km" : "—")))));
  })), debugBox()];
}

function bars(rssi) {
  const n = rssi == null ? 0 : rssi > -65 ? 4 : rssi > -75 ? 3 : rssi > -85 ? 2 : 1;
  return $("span", {class: "sig", title: rssi == null ? "" : rssi + " dBm"},
    [4, 7, 10, 13].map((h, i) => $("i", {class: i < n ? "on" : "", style: "height:" + h + "px"})));
}
function addPage() {
  const has = S.bikes.length > 0;
  const bikesNearby = S.nearby.filter(n => !/remote/i.test(n.name || ""));   // remotes pair with the bike
  const list = bikesNearby.length ? bikesNearby.map(n => {
    const state = S.waiting_for === n.address ? "Waiting for the bike…" :
      S.adding.includes(n.address) ? "Adding…" : null;
    return $("div", {class: "found"},
      $("div", {}, $("div", {}, bars(n.rssi), $("span", {class: "mono"}, n.address)),
        $("div", {class: "small muted", style: "margin-top:2px"},
          n.pairing === "ready to pair" ? "Ready to pair" : "Bosch eBike")),
      state ? $("span", {class: "pill busy", style: "margin:0"}, $("span", {class: "d"}), state)
        : $("button", {class: "primary", disabled: busy, onclick: () => act("add", {address: n.address})},
            "This is my bike"));
  }) : [$("div", {class: "empty", style: "padding:6px 0"}, "Listening… your bike appears here within a minute.")];
  return [
    has ? $("button", {class: "ghost", style: "margin:-6px 0 10px -8px", onclick: () => go("")},
      icon("back"), "Back") : null,
    $("div", {class: "card pad"},
      $("h2", {class: "name"}, has ? "Add another bike" : "Add your bike"),
      $("ol", {class: "steps"},
        $("li", {}, $("span", {class: "n"}, "1"), $("div", {}, "Plug the bike into its charger next to Home Assistant, or switch it on.")),
        $("li", {}, $("span", {class: "n"}, "2"), $("div", {}, "When it appears below, press ", $("b", {}, "This is my bike"),
          ". The one with the strongest signal is usually yours.")),
        $("li", {}, $("span", {class: "n"}, "3"), $("div", {}, "If that doesn't work, put the bike in pairing mode and try again: " +
          "with a display (Kiox, Purion), open its Bluetooth / pairing screen; with the System Controller " +
          "only, hold its on/off button for 3 seconds until the top bar flashes blue.")))),
    $("div", {class: "card pad", style: "margin-top:16px"},
      $("h3", {style: "font-size:15px;margin:0 0 6px"}, "Bosch bikes nearby"), list),
    debugBox()];
}

function debugBox() {
  return $("details", {class: "card more", id: "dbg"},
    $("summary", {}, $("span", {class: "muted", style: "font-weight:500"}, "Debug captures"),
      $("span", {class: "chev"}, icon("chev"))),
    $("div", {class: "body runs"},
      $("p", {class: "hint", style: "margin-top:0"},
        "If something doesn't work, download the newest capture and send it with the app's log."),
      S.runs && S.runs.length ? S.runs.map((r, i) => $("div", {class: "run"},
        $("span", {class: "mono"}, r.name, i === 0 ? $("span", {class: "muted"}, "  (current)") : null),
        $("a", {href: "download/" + r.name + ".zip"}, r.mb + " MB · download")))
        : $("div", {class: "hint"}, "No captures (debug capture is off).")));
}

function render() {
  if (!S || editing) return;
  const openDbg = document.getElementById("dbg")?.open;
  const openMore = [...document.querySelectorAll("details.more")].map(d => d.open);
  const one = S.bikes.length === 1 && view !== "add";
  const bike = S.bikes.find(b => b.address === view) || (one ? S.bikes[0] : null);
  const content = (view === "add" || !S.bikes.length) ? addPage() : bike ? bikePage(bike) : overview();
  document.getElementById("app").replaceChildren(...[content].flat().filter(Boolean));
  [...document.querySelectorAll("details.more")].forEach((d, i) => { if (openMore[i]) d.open = true; });
  if (openDbg && document.getElementById("dbg")) document.getElementById("dbg").open = true;
  document.getElementById("topact").replaceChildren(S.bikes.length && view !== "add"
    ? $("button", {onclick: () => go("add")}, icon("plus"), "Add bike") : "");
}
async function load() {
  try { S = await (await fetch("api/state", {cache: "no-store"})).json(); render(); }
  catch (e) { document.getElementById("app").replaceChildren(
    $("div", {class: "card pad muted"}, "The app isn't answering. Is it running?")); }
}
window.onhashchange = () => { view = location.hash.slice(1); editing = false; render(); };
load(); setInterval(() => { if (!busy) load(); }, 2000);
</script></body></html>
"""
