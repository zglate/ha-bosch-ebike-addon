# Design

How the add-on talks to the bike, and why. User-facing behaviour is in
[bosch_ebike_ldi/DOCS.md](bosch_ebike_ldi/DOCS.md); the history of each
decision is in [the changelog](bosch_ebike_ldi/CHANGELOG.md).

## 1. Two channels

| | Live data (LDI) | Full readings (MCSP) |
|---|---|---|
| What | Bosch's official feed: charge, odometer, speed, cadence, rider power, flags | The Flow app's channel: about 700 readable datapoints |
| Who connects | The bike, to the add-on (the add-on is a peripheral, like a Garmin) | The add-on, to the bike (central, like the phone) |
| Set up by | Adding the add-on as an accessory in the Flow app | Nothing extra (uses the bond from the accessory step) |
| When | Whenever the bike is on, and for the whole charge | Short checks when the bike advertises; full readings while charging, on request, or (option `read_when_seen`) whenever the bike wakes |

Observed on a real bike (Performance Line CX, firmware 21.x):

- The bike answers MCSP only on a connection the add-on opens. On the link
  the bike opens for live data, MCSP stays silent; the add-on remembers this
  per bike and doesn't ask again on that link.
- The bike takes one phone-style connection at a time; the phone wins.
- Plugged in while off, the bike wakes, advertises once, connects live data
  and streams it for the whole charge; on the charger it wakes again about
  every 2 hours. Dropping its link while it charges switched off makes it go
  back to sleep, so the add-on never forces that.

## 2. Checks and full readings

**Check** (on every advertisement of a known bike with no link, at most once
per 10 minutes per bike): connect as central, read "charger connected"
(`0x0089`; an empty value means false), decide within 30 s:

- charging: read the curated set (identity, battery, motor, range, ride
  computer, messages), about 12 s on the real bike, then disconnect;
- not charging: disconnect at once, so the Flow app gets the bike when the
  rider is about to ride; unless the odometer moved since the bike was last
  seen (back from a ride: read the ride computer first, a few seconds), or
  `read_when_seen` is on (riders without the Flow app: read everything).

With live data set up the bike connects by itself, so there's no advert to
check on. Back from a ride (or, with `read_when_seen`, once per wake-up) the
add-on starts a full reading from the live-data link instead. A live-data
link that comes back right after a reading isn't a wake-up.

**Full reading** ("Read full details", or "Read bike now" in HA): stop
advertising, drop the live-data link, connect as central, read, then restore.
At most 5 minutes. If the bike's own live-data link lands as the reading
starts (its connect was already under way), the reading drops it and
connects on the next advertisement, up to 3 times.

A session that gets no answers to 20 requests in a row goes silent: it stops
asking, cancels its timers and reports why.

## 3. Read-only

- The datapoint table marks what may be read: 694 readable datapoints; the
  185 calls (RPC) and 88 other datapoints are in it only as not readable, and
  nothing is ever requested from them, except the one call below.
- Every outgoing MCSP frame is checked before it is written
  (`mcsp.check_outgoing`): on the transport channel only the version,
  flow-control and segmentation commands; on the message bus only READ,
  SUBSCRIBE and UNSUBSCRIBE requests without a body, "unsupported"
  responses without a body, and four getter calls (RPC), each only with its
  exact argument: `bleCentralGetBatteryService` (`0x2220`) and the remote's
  standard and Bosch Device Information services (`0x221E`, `0x221F`), each
  with a remote id,
  and `DriveUnit.getAssistModeStatistics` (`0x108C`) with a mode id (a
  ConfigId of 1-10 capitals or digits, taken from `activeAssistModes`
  `0x184E`). Anything else raises instead of being sent.
- With `bike_files` on (the default), the two upload requests
  (`uploadResourceMetadata` `0x22C2` for any of the five resource types,
  `uploadResource` `0x22C3` only for statistic and collected data set, with
  a file name the bike listed) and, on the bulk-transfer
  channels 2-5, ACCEPT, our COMPLETED(count) and INTERRUPT with a failure
  code. No data is ever sent on those channels. See section 4.
- With the `sounds` option on (off by default), one more call:
  `RemoteControl.playSound` (`0x2289`) with exactly Bosch's POSITIVE pattern,
  or a CUSTOM tune of 1-32 notes (0-8000 Hz, each 1-2000, total 8000 in the
  bike's unit), in canonical encoding (`mcsp.is_safe_play_sound`). It's sent
  only from the page's Sound test, inside a reading the user starts. The
  display's buzzer is the target; the head-unit, drive-unit and raw buzzer
  calls stay refused.
- The remote-battery call is a getter: the System Controller is a Bluetooth central for
  wireless remotes (the Mini Remote, on a coin cell), and the Flow app asks it
  for each remote's battery level this way. The remotes come from
  `bleCentralDatabase` (`0x2210`); changes arrive on `0x2221`.
- So requests to the add-on from the bike get "unsupported".
- At most 4 requests in flight, 25 ms apart; back off on OVERLOADED; retry
  NOT_READY a few times; try the other source address if one stays silent.

## 4. Files from the bike (LBT)

The bike keeps statistic and collected-data-set files that the Flow app
forwards to Bosch unread. Asked with `0x22C2` (list, per resource type:
statistic 2, collected data set 0) and `0x22C3` (one file), the bike pushes
each over Large Binary Transport on MCSP channels 2-5: PUSH, our ACCEPT(0),
PAYLOAD..., then (as the decompiled Flow app does) our COMPLETED(count) and
the bike's COMPLETED.

Observed on the real bike:

- Listing changes nothing (the same files were listed again hours later).
- **A confirmed transfer deletes the file**: after the first fetch the
  statistic list was empty (NO_CONTENT) and the data-set log restarted with
  the fetch time in its name.
- Right after switching on, the bike answers both lists NOT_READY (the Flow
  app waits 30 s after connecting). The add-on asks again every 10 s, up to a
  minute.
- A transfer left unconfirmed keeps the bike's uploads busy: every later
  request answers NOT_READY (seen with 0.13.0, which also left the list
  unconfirmed).
- **A transfer ended with INTERRUPT(0) after all bytes keeps the file** and
  leaves the bike free (2026-12-05: both files listed again with the same
  size, no NOT_READY after, no new stored issue).
- Asking for a data-set file closes that log: the next list shows a new,
  empty file of the same type, named with the request time (Unix seconds).
  A size of 0 marks the log still being written.

So the automatic fetch (charging readings at most every 6 h, `read_when_seen`
readings, and Read full details) confirms lists (statistic, collected data
set, then developer log, user data and trusted data pack: those three listed
only, never fetched), takes each new or changed statistic or data-set
file in full and then ends its transfer with INTERRUPT(0) instead of our
COMPLETED, then lists again to check the bike kept it. Dated copies go to
`/share/bosch_ebike/bike_files/<bike>/` (newest 300); at start the page's
values are rebuilt from them, and older copies in debug-capture run folders
are moved there first (those folders get pruned).

The live per-mode getter `0x108C` returned exactly the files' per-mode
distances (1440, 14485, 62756, 73556 m on the real bike), plus energy.

Data-set type `14342` (`0x3806`, first seen 2026-12-05) is the drive
unit's tuning-detection record: one header per recording session (time,
firmware, maximum assistance speed; on 2026-12-05 one came about 2.5 minutes
after switch-on, with the bike standing still) and then, about every 2 s, the bus type
`SpeedPredicted` (the live datapoint `0x1892`): the model's predicted speed
(median and lower bound), motor torque (0.1 Nm, signed) and the measured
speed (0.01 km/h) with a validity flag. The measured speed over a 102-minute
ride adds up to 12.14 km against 12.10 km on the odometer. It has no
cadence, rider power, altitude or position. The add-on only saves these
files for now.

`bikefiles.py` decodes only fields that matched values the bike reports over
the message bus at the same time, or that several independent checks
support (the research field map is kept privately, because the sample files
carry serial numbers): drive-unit power-on time, motor time, distance with
assist and in OFF mode, distance per assist mode, the motor-power histogram;
battery cell-side temperature range and per-cell-group voltage peaks; stored
issues per component. Anything unexpected yields nothing rather than an
error. The page labels these "as of" the file's date: whether they count the
bike's life or a period isn't known yet. The assist-mode bars come from
`0x108C` (live, with energy) when the bike answers it.

## 5. State

Per bike, in `/data`: the last values, what each check found, the first
battery health (for the trend), and a charging and riding history
(`stats.py`): charges from start to full, and rides as the odometer and
charge difference between unplugging and the next plug-in. On first start
the history is rebuilt once from the debug captures already on disk. Also
the page's values from the files (`files_summary`), the file names and sizes
already fetched (`files_have`), the live per-mode counts (`assist_live`) and
the mode id → name map (`assist_mode_ids`, from `activeAssistModes` and the
bike's mode names, which come in the same order).

**Replace controller.** State is keyed by the bike's Bluetooth address, and
fitting a new display or controller (seen with a Kiox 400C) can move the
bike's Bluetooth to a new address. "Replace controller" pairs the new
address, moves the state over (dropping facts about the old link: accessory
set up, silent live-data link, central connect worked), records
`replaced: [{from, at}]`, and unpairs the old address. Home Assistant topics
and unique ids keep the bike's first address through `ha_id`
(`HaMqttPublisher.aliases`), so entities and their history carry on. An
address already added as a second bike is merged: its own entities are
removed, then the same move. Devices whose name says "remote" are never
paired (they pair with the bike's display or controller).

## 6. The page

`webui.py` serves one page through Home Assistant ingress (only the
Supervisor's proxy and localhost may connect). The page polls a JSON
snapshot every 2 s and posts a few actions (read, stop, add, start pairing,
remove, settings, replace, repair, test sound, get files). It is bike-first:
charge and status, then health, messages, the bike's ride computer,
charging and riding stats, and the details. Values from the bike's files sit
on the card they belong to (assist modes beside Range, motor power under
Motor, cell peaks and temperature range under Battery, stored codes folded
under messages) rather than on a card of their own.

## 7. Accessory identity

While advertising for live data, the add-on serves a Bluetooth Device
Information service. The Flow app shows Model Number (`2A24`) as *Part
number*, Serial Number (`2A25`) as *Serial number* and Software Revision
(`2A28`) as *Software version*; the name comes from the host adapter's
alias. Product code stays empty for accessories (System ID, IEEE and PnP ID
were tried).

## 8. Firmware

Each component reports its product name and versions. Bosch's public
software-update page lists `Name: version` lines; matching tries the exact
name, then `<name> smart system`, then for batteries `Batteries smart
system`. No match means "unknown", never a guess. Information only.

## 9. Verification

- Unit tests for every pure module.
- Integration tests: the real `bridge.py` against a fake BlueZ and a fake
  bike written independently of `mcsp.py`, on amd64 and arm64.
- Mutation checks on the safety rules, and an independent review before
  each release.
- Real-bike behaviour is checked by hand and recorded in the changelog.
