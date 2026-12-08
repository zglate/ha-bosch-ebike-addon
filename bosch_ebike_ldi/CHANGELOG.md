# Changelog

## 0.13.2 – list every file type; the Mini Remote's device information

- Files: after the statistic and data-set lists, the bike is also asked for
  its lists of developer logs, user data and trusted data packs (the drive
  unit reports user-data storage). Names and sizes only: those files are
  never fetched (the guard refuses it).
- Readings also read the display's "ready to upload" flag (`0x22C1`), the
  one the Flow app checks before asking for files.
- Each wireless remote is also asked for its device information (maker,
  model, serial, firmware): two getters next to the battery one, same
  argument (the remote's id). Recorded in the capture only for now.

## Earlier notes (released with 0.13.2)

- Confirmed on the real bike (2026-12-05): ending a file's transfer with the
  interrupt keeps the file (both were listed again with the same size) and
  the bike answered the next requests normally (no "not ready"). No new
  stored issue appeared.
- Seen at the same time: asking for a data-set file makes the bike close that
  log and start a new, empty one. A 54 KB data-set file of a type not seen
  before is the drive unit's tuning-detection record: every 2 s or so, the
  measured speed, the speed its model predicts, and motor torque. Its speed
  adds up to the odometer distance. It's saved but not shown yet.

## 0.13.1 – end a kept file's transfer with an interrupt

- Seen on the real bike with 0.13.0: a transfer left unconfirmed keeps the
  bike's uploads busy (every later request: "not ready"), and the list
  itself is a transfer too. Now lists are confirmed as before (that never
  deleted anything), and a file is taken in full and its transfer then
  ended with INTERRUPT ("unknown"), the protocol's way to say a transfer
  didn't complete, so the bike should keep the file and be free for the
  next one. Still to be confirmed on the real bike.
- Confirmed on the real bike: the live assist-mode counts match the files'
  per-mode distances to the metre, with energy per mode.

## 0.13.0 – assist modes read live; files taken without deleting them

- **Range:** the assist-mode bars now come from the drive unit's own count
  per mode (its getter for distance and energy per mode, given only the
  mode's id; added to the allowlist), read at every full reading instead of
  from the files. Always current, and hover a bar for Wh/km in that mode.
- Files are now taken without confirming the transfer: a confirmed transfer
  makes the bike delete the file. Right after, the app lists the files again
  to check the bike kept them (the debug capture shows both lists). Not yet
  verified on a real bike.

## 0.12.3 – the saved copies are the only copies

- Seen on the real bike: once a file has been fetched, the bike deletes it
  and starts new ones. The app's copies are therefore the only ones. At
  start, the page's values are now filled from the copies already saved, and
  copies from before 0.11 (in the debug capture's run folders, which get
  pruned) are copied into `/share/bosch_ebike/bike_files/<bike>/`.
- A reading when the bike is seen no longer sends a "full reading finished"
  notification.
- Docs: the "may count a fetched file as delivered" caveat is now stated as
  what happens.

## 0.12.2 – read when seen also works with live data set up

- With live data set up, the bike connects to the app by itself, so there was
  no check when it woke up. With **read_when_seen** on, the app now reads
  once per wake-up on live data too: live data pauses for the reading, as it
  does after a ride. Live data coming back after that reading doesn't count
  as a new wake-up.

## 0.12.1 – ask again when the bike isn't ready to send its files

- Right after it's switched on, the bike answers the file lists with "not
  ready" (the Flow app waits 30 s after connecting). The app now asks again
  every 10 s, for up to a minute. Seen on the real bike.
- A check the bike didn't answer no longer starts the 6-hour wait.

## 0.12.0 – read whenever the bike is seen (option)

- New option **read_when_seen** (off by default). Normally, when the bike
  wakes and isn't charging, the app lets go at once so the Flow app gets the
  bike. If you don't use the Flow app, switch it on: the app then reads
  everything, and checks the bike's files, whenever it sees the bike, at most
  every 10 minutes.

## 0.11.1 – the files' values say what they are, no more

- Values from the bike's files are labelled with the date the bike wrote the
  record ("as of Nov 30") instead of "since": whether they count the bike's
  whole life or a period isn't known yet.
- Battery: **Cell group peaks** shows the measured voltages (e.g. 4.209–4.217
  V, 8 mV apart) without a good/uneven verdict; **Battery temperature range**
  names the hotter sensors in its tooltip instead of leaving them out.
- The 6-hour gap between automatic file checks now counts from a finished
  check, so a reading that fails doesn't delay the next one.

## 0.11.0 – the bike's own records, on the cards where they belong

- The bike's statistic files are now fetched by themselves: during a
  charging reading (at most every 6 hours) and on **Read full details**. Only
  new or changed files are transferred; dated copies are kept in
  `/share/bosch_ebike/bike_files/<bike>/`. Option **bike_files** is now on by
  default (switch it off to stop); the List / Fetch buttons are gone.
- Decoded from real files, against values the bike reports elsewhere, and
  shown on the existing cards:
  - **Range:** how much of your riding was in each assist mode, as a bar
    beside each mode's range.
  - **Motor:** time at each motor power from 100 to 750 W (small bars) and
    time at full power.
  - **Battery:** the cell groups' peak voltages and the battery's
    temperature range.
  - **Messages:** older fault codes the bike has stored, folded away under
    one line, with Bosch's note when a code can be ignored.
- Fixed: "Full details from … ()" with empty brackets after a files reading.

## 0.10.3 – a reading no longer stalls when the bike reconnects first

- If the bike's own live-data connection lands just as a full reading (Read
  full details, Files on the bike, a charge check) starts, the reading drops
  that connection and connects on the bike's next advertisement, as the
  Flow app does. Before, it waited out the full 5 minutes and failed ("the
  bike connected first"). Seen on the real bike when a reading started a few
  seconds after a charge check ended. After three such reconnects in one
  reading it stops and says so, and live data stays connected.

## 0.10.2 – transfers finish the way the Flow app finishes them

- Checked against a decompile of the Flow app's transfer code: once all
  announced bytes have arrived, the app sends its own COMPLETED (bytes
  received), then waits for the bike's COMPLETED and compares. The add-on now
  does the same; before, it only waited for the bike's, which would likely
  have stalled every transfer until it timed out. The guard allows that
  COMPLETED on the transfer channels (still no data is ever sent to the bike).

## 0.10.1 – list the bike's files before fetching any

- **Files on the bike** now has two steps: **List files** asks only for the
  lists (names and sizes; no file is transferred), and **Fetch all listed**
  is a separate press with a confirmation.

## 0.10.0 – files from the bike (experimental, off by default)

- New option **bike_files** (off by default). With it on, a **Files on the
  bike** card fetches the bike's statistic and collected-data-set files, the
  ones the Flow app uploads to Bosch, using Bosch's bulk transfer (LBT): it
  asks for each type's list, then each file; the bike pushes them on MCSP
  channels 2-5 and the add-on accepts and saves them raw under
  `bike_files/` in the run's debug capture. Contents unknown so far; this is
  for examining them.
- The frame guard allows, only with the option: the two upload requests
  (statistic or data-set type, plain file names) and, on the transfer
  channels, ACCEPT at offset 0 and INTERRUPT. Pull requests from the bike
  (firmware, configuration) are refused. Larger transfer messages are
  reassembled (up to 4 MB).
- The bike may treat a fetched file as delivered, so Bosch might not get it.

## 0.9.9 – the charge ring always shows the charge

- The ring shows the last known charge instead of "—  unknown": **grey**
  with its age ("100 % · 18 h ago") while the bike isn't connected, and in
  colour by level while it's live (red up to 20 %, amber up to 50 %, green
  above). The Battery card shows the same value with its age or date.

## 0.9.8 – rides you can tell apart, and the charge that's actually current

- **Rides:** each stretch the odometer moved between two sightings of the
  bike is its own ride, charged in between or not: when, distance and
  battery used, plus riding time, top speed, tricks and best air when the
  bike's ride computer was read after it. The last three replace "Last ride,
  from the bike" and the "Ridden between charges" row. A ride is attached to
  the bike's activity only when that activity started inside it; one that
  started later (bike switched off and on mid-ride) is marked "at least".
- **Back from a ride, the add-on reads the ride first.** The bike keeps its
  ride computer only until it's switched off (a new activity starts at every
  power-on), and readings at plug-in were always too late. Now the check
  that runs when the bike is heard reads the ride (about 10 s) when the
  odometer moved, and with live data set up the same short reading happens
  once when the bike comes home and stands still. Leaving for a ride still
  lets go at once. Checks never start the bike-wide datapoint rescan.
- **The charge shown is the newest one**, from live data or readings. It said
  "64 % · 3 h ago" while live data had shown the bike charging to 100 %,
  because live values were dropped when the link ended. The status line says
  "last heard" (any sign of the bike), the charge says when it was measured.
- Fixed: on first start, the one-time history rebuild could throw away live
  data that arrived meanwhile.

## 0.9.7 – all-time tricks, a leaner ride card

- **All-time tricks:** the bike only counts tricks per activity and keeps no
  totals, so the add-on now records each activity's trick stats it reads (by
  the bike's activity id) and adds them up: lifetime jumps, wheelies, manuals
  and stoppies, plus your biggest air with its date. Shown in one line under
  the last ride. An activity only counts if the bike is read before it powers
  on again (see the correction below). Units as the bike
  sends them: air time is shown assuming milliseconds (to be confirmed on a
  real ride).
- **Leaner "Last ride, from the bike":** started, distance and moving time,
  average and top speed, energy, tricks and best air. Power, cadence, heart
  rate, calories, assist-mode split, brake events and the Strava note are no
  longer shown (still in the debug capture).

- On the bike's activities: an earlier note here said the bike resets its
  activity at midnight (its automatic-reset setting reads "midnight"). The
  captures say otherwise: a new activity (new id) starts at each power-on,
  including charger wakes, as 0.9.1 described; it persisted only while the
  bike stayed on. Docs and comments corrected.
- Checked against Home Assistant 2026.12's reduced app capabilities: the
  full test suite passes with NET_RAW, MKNOD, AUDIT_WRITE and SETFCAP dropped
  (the add-on uses BlueZ over D-Bus only; no ingress headers, no multicast, no
  build.yaml).

## 0.9.6 – pairing without the detours

- **A refused connection is explained on the page:** the bike takes one
  phone-style connection at a time, so it usually means the Flow app (or a
  firmware update in it) is holding the bike: close the Flow app and retry.
  "Possible stale bond" is gone from the log.
- **Pair again**, on the bike's page and in Bike settings: drops just this
  bike's pairing with the Pi and pairs it again, keeping its name, history and
  Home Assistant entities. Only that bike is paired, not another one in
  pairing mode nearby. The page says how to put the bike in pairing mode
  (display: Bluetooth screen; System Controller: blue flash). Once paired,
  pairing opens for the Flow app step. Offered automatically after three
  refused connections in a row. No more trips to the Bosch eBike Bridge
  device.
- **The pairing window counts down and closes itself** as soon as the bike's
  live data arrives, instead of staying open for the full 5 minutes.
- **"Live bike data · set up" now means it really is**: only the bike's own
  live-data link counts, not the add-on's readings. The status line says
  "Live data" while it's streaming.
- A harmless "RegisterAdvertisement: AlreadyExists" is no longer logged as an
  error.

## 0.9.5 – never hold the bike after a restart

- **Fixed: the add-on could hold the bike indefinitely** ("Connected ·
  charging" for a long time, and the Flow app couldn't connect). If the
  add-on restarted while its own link to the bike was up, the new run didn't
  recognise the link as its own and never let go. Now a link the bike answers
  full readings on is released after reading (the bike only answers those on
  links the phone side opened), and the add-on drops its own links when it
  stops.

## 0.9.4 – sound test (experimental, off by default)

- New options **sounds** (off by default) and **tune**. With it on, a **Sound
  test** card on the bike's page plays, during a reading you start at the
  bike: Bosch's own positive sound, one test tone (to learn the bike's time
  unit by ear), and your tune from the options (NOTE:LENGTH, e.g.
  "C6:200 E6:200 G6:400"). The bike's answer is shown on the card.
- This is the only command the add-on can send, and only with the option on:
  the frame guard allows exactly RemoteControl.playSound with Bosch's
  positive pattern or a tune of up to 32 notes within fixed bounds. Every
  other call (buzzer, head-unit or drive-unit sounds, settings) stays refused.

## 0.9.3 – the charge the display shows; pairing help for bikes with a display

- **The full datapoint sweep runs again when the controller changes** (e.g.
  a Kiox 400C replacing the System Controller), not only for new drive-unit
  firmware: a display answers datapoints the System Controller didn't. Bikes
  swept by an earlier version sweep once more after this update.

- **Charge now matches the bike's display.** The bike reports two figures:
  its battery's own state of charge and the charge for the rider (without the
  battery's reserve), which is what the display and live data show, a few %
  lower (38 % vs 34 % on a real bike). The page, the charge history and the
  fully-charged notification now use the display's figure; Home Assistant
  gets a **Battery Charge** sensor with it, and the old one is renamed
  **Battery Charge (cells)**.
- **Replace controller says plainly that it's only for the same bike** after
  a new display or controller, and that a second eBike is added with Add
  another bike; the confirmation repeats it.
- The live-data card is now **Live bike data** and says what it adds when
  you're not riding: charge and charger in real time while charging, so
  "full in about", the fully-charged notice and the charging history are
  accurate.

- Pairing-mode instructions (page, "pairing failed" notification, docs) now
  cover bikes with a display (Kiox, Purion: open its Bluetooth / pairing
  screen), not only the System Controller's blue flash. The notification also
  points to **Use this one** when the failed pairing was a Replace controller.
- Checked on a real bike: Replace controller moved a Performance Line CX from
  its System Controller to a newly fitted Kiox 400C; same drive-unit serial,
  name, history and Home Assistant entities kept, full readings work through
  the 400C.

## 0.9.2 – replace controller

- **Replace controller** (Bike settings): when a new display or controller
  (e.g. Kiox 400C) moves the bike's Bluetooth to a new address, pick the new
  address and the bike keeps its name, battery size, history, last values and
  Home Assistant entities (they keep the ids of the bike's first address).
  The old address is unpaired. If the new address was already added as a
  second bike, it is merged instead.
- **Remotes are never paired.** A Mini Remote advertises "ready to pair"
  while it pairs with a new display; with the pairing window open, 0.9.1 and
  earlier would have tried to pair it. Every pairing path now refuses a
  device whose name says it's a remote, and the page doesn't offer it.
- **Live riding data** stays on the page after setup, so the app can be added
  in the Flow app again when live data stops.
- Nearby devices show their advertised name on the page.

## 0.9.1 – no empty "last ride"

- **"Last ride, from the bike" no longer shows an empty activity.** The bike
  keeps only its current activity and opens a new one whenever it wakes, also
  every ~2 hours on the charger, so readings on the charger saw 0 km. The
  card now shows the last activity that actually moved, and stays hidden
  until a reading catches one.
- "Charging & riding" calls its row **Ridden between charges** (odometer and
  charge between unplugging and the next plug-in), so the two aren't
  confused.

## 0.9.0 – remote battery

- **Remote battery:** the wireless remote's coin cell (Mini Remote), read at
  every full reading the way the Flow app does it. On the page (Battery card),
  as a **Remote Battery** sensor, and an alert on the page plus one Home
  Assistant notification when it is 20 % or lower (cleared once a new cell
  reads higher).
- The read-only guard now allows exactly one call: the System Controller's
  battery getter for a wireless remote (`0x2220`), with nothing but the
  remote's number as its argument. Every other call stays refused; tests
  cover play-sound, buzzer, remote connect/disconnect/clear and button
  simulation. An empty or out-of-range reply counts as "no value", never as a
  low battery.
- The charge shown while the bike isn't connected is aged by when it was
  read, not by when the bike was last heard (an advert says nothing about the
  charge).

## 0.8.3 – recent values stay visible

- After a reading the charge stays on the page with its age
  ("96 % · 29 min ago", and the charger state likewise); only values older
  than 6 hours show as unknown. 0.8.2 hid even a value read minutes ago.

## 0.8.2 – the page doesn't pass off old values as current

- While the bike isn't connected, its charge is **unknown**: the ring shows
  "—", the Battery card says "Unknown · was 100 % on Nov 20", the charger is
  "Unknown", and "Charging now" only shows while connected. The status says
  "Not connected · seen …" rather than guessing that the bike is asleep.
- A reading that heard nothing from the bike says so, instead of "the bike
  was asleep".

## 0.8.1 – remembers when it last saw the bike

- **"Not seen yet" after a restart is fixed.** When the bike was last heard
  is now kept in `/data`, and filled in from the last reading and the
  charging history, so the page says "seen 2 days ago" instead.
- **Much smaller debug captures.** The background listen every minute no
  longer writes every nearby Bluetooth device to the capture (about 10 MB a
  day); it is captured when a Bosch bike is heard, and once an hour.
- **Quieter log.** The minute-by-minute "Scanning" and five-minute
  "Advertising" lines are only logged when something changes (`debug` shows
  them all).
- Documentation brought up to date: the page, checks and full readings, the
  option descriptions, the store description, README and DESIGN (which still
  described 0.4).
- Removed two pieces of dead code.

## 0.8.0 – charging & riding

- **Charging & riding** on the page:
  - **during a charge:** charging now, with "full in about …";
  - **past charges:** the last charge (from–to % and how long it took), how long a full charge takes on average, and how many charges and km have been recorded;
  - **past rides:** the last ride between charges (km, % of the battery, Wh), your energy per km, and what a full battery is good for the way you ride.

  Built from the live data (the bike streams it for the whole charge) and the full readings. On first start the history is rebuilt from the debug captures already on the Pi.
- Battery health shows whether it changed since the first reading
  ("same as on Nov 16").
- **Last ride, from the bike**: the bike's own ride computer, also for rides
  without the phone:
  - start time, distance and moving time (what Strava's manual entry needs);
  - average and top speed, your power, cadence and heart rate;
  - energy and calories;
  - distance per assist mode;
  - jumps, wheelies, manuals and stoppies, and brake events (ABS too).

  Read at every full reading. Sensors in Home Assistant: moving time, average speed, energy, calories and jumps of the last ride.

## 0.7.7

- Product-code experiment done: the Flow app shows the accessory's model as
  **Part number**, its serial as **Serial number** and its software revision
  as **Software version**; no standard field fills **Product code** (System
  ID, IEEE data and PnP ID were tried). The markers are gone; software and
  firmware are the add-on version again.

## 0.7.6 – find the Flow app's "Product code"

- The Flow app showed: model -> Part number, serial -> Serial number,
  version -> Software version; "Product code" stayed empty. This version also
  serves the other standard fields with markers (System ID `SYSID-B1`, IEEE
  data `IEEE-C1`, PnP ID vendor `0A0B` / product `0C0D` / version `0E0F`),
  and firmware `x.y.z` vs software `x.y.z.0`, so the Flow app shows which one
  it uses. Temporary: the next version keeps only what's shown.
- The `accessory_model` option is labelled "Part number", as in the Flow app.

## 0.7.5

- **The add-on tells the bike what it is**: a standard Bluetooth Device
  Information record (manufacturer Home Assistant, model BHA2026, hardware
  HA-4200-PI, serial HA-<last 6 of the Pi's Bluetooth address>, firmware and
  software = the add-on version), so the Flow app no longer has to list it as
  a blank "Accessory". The Flow app may only read this when the accessory is
  added, so remove and re-add it there to see it.
- New installs advertise as **Home Assistant Reader** (option `bridge_name`).
  The accessory's manufacturer, model, hardware and serial are options too
  (`accessory_*`); the software version always follows the add-on.
- Calmer log for a bike switched on to ride: "Bike heard: checking whether
  it's charging" / "Not charging: left the bike to the Flow app".

## 0.7.4

- **Messages from the bike**: the bike's current messages (Bosch fault codes)
  decoded with Bosch's own fault table (1,113 codes: severity, component,
  title, what to do), on the page and as a "Bike Messages" sensor. A real
  bike reports 566004, the drive unit's "Don't let yourself be distracted
  when driving" reminder.
- **Energy left** on the page: the battery's own figure (Wh).
- **"Fully charged" notification**, once per charge, from the live data or a
  full reading (option `notify_full`, on by default). Cleared when the charger
  is unplugged.
- The charger row says **Plugged in · full** or **· charging**.
- New installs don't create the hidden per-datapoint debug entities
  (`raw_entities` off by default; existing installs keep their setting).
- Not possible: remaining charge time (the bike refuses to give it out).

## 0.7.3

- **Range per assist mode**, the bike's own estimate (a real bike: ECO 80 km,
  TOUR+ 46 km, eMTB 31 km, TURBO 23 km): a Range card on the page and one
  sensor per mode in Home Assistant.
- The add-on stops asking for full readings on the bike's own live-data link
  once it has stayed silent there (it remembers this per bike); no more 20
  unanswered requests and a warning on every live-data connection.
- Log and notification wording follows the page: "full reading", "Read full
  details".

## 0.7.2

- **Redesigned page.** One bike opens straight onto it:
  - a charge ring, status and freshness ("Full details from 2 h ago, when plugged in");
  - four tiles (battery health, charge cycles, distance, motor hours);
  - Battery / Charging / Motor / Software cards, with updates flagged and where to install them.

  Live riding data setup, bike settings and debug captures are tucked away below. Several bikes show as cards.
- **Clearer words.** "Read full details" says what it gets (health, cycles, motor hours, temperatures,
  software) and its one cost (the Flow app can't connect for about a minute). A read that didn't work is
  explained in plain words, e.g. "the bike was asleep. Switch it on and try again".

## 0.7.1

- The page keeps showing the last full reading (health, cycles, temperatures,
  software versions ...) after the app restarts, instead of blank values
  until the next one. Readings from before 0.7 count as the last good one.

## 0.7.0 – the Bosch eBike page

- **One page for everything** (Open web UI, or the sidebar with *Show in
  sidebar* on): an overview card per bike (charge, health, cycles, distance,
  last full reading), each bike's details (battery, charging, riding hours,
  temperatures, software versions with *update available*), **Read now**,
  **Remove**, and the bike's **name** and **battery size**, saved by the app
  (no YAML). Adding a bike is a short guided list on the same page. Debug
  captures moved to the bottom. Notifications link to the page.
- **Full readings when the bike advertises ("peek").** A real plug-in this
  morning showed: switched off, the bike wakes at plug-in, advertises once,
  connects for live data, and goes back to sleep if that link is dropped, so
  0.6's charger-triggered reads got nothing and cost the live data. Now, when
  your bike advertises, the app connects for a few seconds and asks for the
  charger state: charging, it reads everything; not charging, it lets go at
  once for the Flow app. At most once per 10 minutes. The 0.6 charger and
  full-battery triggers are gone.
- Battery charge and odometer also come from the full reading (for bikes
  without the live feed).
- Quieter log: with a bike added, "nothing heard" scan lines are debug-level
  and the device summary is hourly. While your bike isn't connected the app
  listens almost continuously, since it only advertises briefly at plug-in.
- The bridge's "Connect like the Flow app" button is now **Read bike now**.

## 0.6.0 – MCSP reads that leave the Flow app alone

The first real MCSP session read 125 datapoints (battery health 96 %, 2.4
cycles, motor hours, temperatures, firmware ...). It also showed that, while
the add-on was connected the phone way, the Flow app couldn't connect (one
test; likely one such connection at a time). So:

- **Automatic reads at the right moments only:** about 30 s after the charger
  is plugged in, and when the battery reaches 100 % (seen through the LDI).
  The add-on **never connects to the bike by itself otherwise** (it grabbed
  the bike at every power-on in 0.5). The 6-hourly repeat is gone too.
- **Fixed: one value could stall a whole read.** Datapoints containing raw
  bytes crashed when published, before the request was marked done, so the
  start-up phase never finished. Bytes now publish as hex, and a publishing
  error can no longer interrupt MCSP.
- New or now properly-unit'd sensors: Battery FET and Drive Unit temperature
  (°C), Remaining Energy for Rider (Wh), Lifetime Delivered Energy (Wh) and
  Charge (Ah), **Charging Mode** and **Charge Limit** (the battery's charging
  setting: currently charge-time optimised, no limit; the Flow app has no
  control for it yet), Active Issue (raw).
- Notifications only for button presses; automatic reads show in the bike's
  Status attributes (`mcsp_check`: reason, outcome, time).
- A plug-in read is cancelled if the charger is unplugged during the 30 s
  delay (the bike is about to be ridden).
- A failing debug-capture write (e.g. full disk) now stops the capture instead
  of interrupting the Bluetooth handling.

## 0.5.0 – connect like the Flow app

What the first real bike showed: the LDI works (battery, odometer, speed,
cadence, rider power, light, lock, charger), but MCSP sent nothing at all on
the link the bike opened for the LDI. The Flow app connects the other way
round, so:

- **New button: Connect like the Flow app.** Pauses the LDI (advertising off,
  link dropped), connects to the bike on its next advertisement as the phone
  does, runs MCSP, then disconnects and advertises again so the LDI comes
  back. At most 5 minutes; advertising is always restored; no pairing
  accepted meanwhile. A notification gives the result. It repeats every
  `mcsp_reconnect_hours` only once a bike has answered this way.
- **MCSP stops when the bike is silent**: after 20 unanswered requests with
  nothing at all received, instead of timing out ~700 reads. Not recorded as
  a completed sweep. Status says *MCSP not answering on this link*.
- Bike Status shows how many datapoints answered while exploring.
- **Who opened a link is measured** (the add-on's connect call came before
  BlueZ reported it connected), not assumed: the first real link was opened
  by the bike but logged as the add-on's. Bikes that connect to us for the
  LDI are never connected to automatically.
- The transport handshake goes out in one write, as the Flow app does.
- **Download debug captures from the app's Open web UI page**, no Samba or SSH.
- *Last Seen* updates at most once a minute (it flooded the logbook).

## 0.4.3

- **Fixed: a bike standing still was heard once, then never again.** BlueZ
  only reports a device again when its signal moves by 8 dBm or more, unless
  the scan has a signal-strength filter. Scans now use one that lets
  everything through, so every advertisement counts (and Pair selected bike
  pairs on the next one).
- The log shows when a bike's advertising flags change (limited vs general
  discoverable; may tell pairing mode apart).

## 0.4.2

- **Fixed: notifications never appeared, silently.** A refused notification
  was counted as shown. Now each one is logged as shown, or with Home
  Assistant's error, and the log says at start whether Home Assistant's API
  is reachable.
- The setup notification links **straight to the Bosch eBike Bridge device**.
- **Pair selected bike waits for the bike.** A Bosch bike may advertise only
  briefly; if it hasn't been heard in the last few seconds the app waits up
  to 3 minutes (scanning) and pairs the moment it's heard, instead of trying
  to pair a bike that isn't listening. Setup Status says it's waiting.
- No scanning while pairing (the Pi's single radio jammed: scans got no
  reply).
- Pairing-mode instructions are Bosch's own (System Controller manual): bike
  on, hold the on/off button for more than 3 s, let go when the top bar of
  the charge indicator flashes blue.

## 0.4.1

- **Fixed: the bike wasn't found.** A real Range VLT CX advertises only its
  name and Bosch's discovery service (0xFE02), without the manufacturer data
  the app was looking for. Bikes are now recognised by either. Without
  manufacturer data, pairing mode shows as *unknown*: pick the bike and press
  **Pair selected bike** (Start pairing only auto-pairs a bike that says it's
  ready).
- **Fixed: a bike repeating the same advertisement was missed.** BlueZ sends
  advertisement data once (or from its cache) and afterwards only signal
  updates; those now count as hearing the bike.
- After each scan the log lists how many Bluetooth devices were heard in
  total, their manufacturer IDs and the strongest named ones, and the capture
  has the full list, to tell "nothing heard" from "not recognised".

## 0.4.0 – the whole setup journey

- **Add your bike from Home Assistant, without the Flow app.** Bosch bikes the
  app hears appear in a **Nearby Bosch eBikes** dropdown (with pairing
  mode; signal strength in Setup Status and the setup notification). Pick
  yours and press **Pair selected bike**. Whether a bike accepts this outside
  pairing mode is not yet tested on a real bike; if it doesn't, put it in
  pairing mode and press **Start pairing** (or pick it and press Pair selected
  bike while it's in pairing mode). Paired bikes are remembered and reconnect by themselves;
  the `bikes` option is now only for names and battery sizes.
- **One setup notification** that evolves: how to add a bike and which Bosch
  bikes are heard nearby, dismissed once a bike is added. Replaces the
  per-bike "found nearby" notices.
- **Setup Status** sensor on the bridge device: where setup stands.
- **Status** sensor per bike: connected over LDI and/or MCSP, exploring
  (with sweep progress), released for the Flow app until when.
- **Bike device info** from the bike itself: model, serial number, drive unit
  software and hardware version.
- **Firmware update entities** per component (drive unit, battery,
  controller, display): the version your bike reports against the latest one
  Bosch publishes, with release notes, checked daily. One notification per
  new version, dismissed once installed. A component Bosch's list doesn't
  name shows *unavailable*, never "up to date". Information only, never
  installs. Options `firmware_check` and `firmware_page`.
- Scanning for bikes no longer depends on `mcsp_connect`.
- Scans are visible in the log: each scan's start, errors, and which Bosch
  bikes were heard (or "no Bosch eBike heard").
- Every option now has a name and description in the Configuration tab.
- The "bike connected" and "pairing failed" notifications match the new flow.

## 0.3.2

- **Home Assistant finds the bike itself.** The app now scans for Bosch bikes
  (a short scan every minute while no bike is connected, continuously during
  the pairing window). Press **Start pairing** with the bike in pairing mode
  and the app pairs with it and explores it. No Flow-app step needed for MCSP.
- A Bosch bike heard nearby but not in pairing mode gets a "found nearby"
  notification instead of being ignored silently.
- Outside the pairing window the adapter's *Pairable* setting is put back as
  it was (BlueZ switches it on when a pairing agent registers).

## 0.3.1

- **Setup problems now show up in Home Assistant** as notifications, with what
  to do, instead of only in the log:
  - no MQTT broker registered yet: the app keeps checking every 30 s and
    carries on by itself once Mosquitto registers (Mosquitto drops and
    re-registers its details on every restart), then clears the notice;
  - Bluetooth not reachable;
  - a new bike connected: its address with a ready-to-paste `bikes` entry.
- The app now asks the Supervisor for the MQTT broker itself (no more
  "Service not enabled" error line from the start script).
- Fixed the `bashio::addon.version is deprecated` warning.

## 0.3.0 – exploration release

- **New: MCSP exploration** (the Flow app's Bluetooth channel), read-only:
  - transport handshake, answering the bike's or starting its own;
  - reads and subscribes the Flow app's own start-up set (from the app's
    observed source addresses), then sweeps every readable datapoint once
    per drive-unit firmware, paused while the bike moves;
  - retries when the bike answers NOT_READY, and falls back to the other
    source address if nothing answers;
  - at most 4 requests in flight, 25 ms apart, with back-off on OVERLOADED;
  - every outgoing frame is checked against a read-only allowlist; 185
    command datapoints are excluded from the table;
  - only "unsupported" replies to the bike's requests to the phone; its
    start-up stages are recorded.
- **New: connecting to your bike** as a central to reach MCSP: only bikes in
  `bikes` or already paired; one attempt at a time; released a few minutes
  after exploring; no reconnect for `mcsp_reconnect_hours`.
- **New: Bluetooth inventory**: device properties, every service,
  characteristic and descriptor read, every other notifying characteristic
  recorded.
- **New: debug capture** per run in `/share/bosch_ebike/run-*/`: a JSONL
  event log and `report.json` with run details, milestones, every
  datapoint's value or error, the bike's requests and disconnect reasons.
- **New: Home Assistant entities** for MCSP (motor power, torque, assist
  mode, battery health/temperature/cycles/capacity, hours, software
  versions), MCSP status diagnostics, a hidden entity per decoded datapoint,
  and a **Run MCSP read sweep** button.
- **Changed:** the pairing window no longer opens on start
  (`open_pairing_on_start`); use the button.
- **Changed:** a suspected stale bond is only reported; bonds are removed
  only with the **Forget paired bikes** button.
- **Changed:** the add-on is renamed "Bosch eBike" (same slug, entities kept).

## 0.2.0

- Fixed *System Locked* (inverted), *Charger Connected* (was "Charging"),
  *Diagnostic Tool Connected* (no longer a "problem"), *Light* class; live
  entities go unavailable while the bike is off; unknown instead of off for
  missing values; *Estimated Remaining Energy*, *Last Seen*, *Forget paired
  bikes*, add-on version on the bridge device.

## 0.1.0

- possm's Raspberry Pi bridge packaged as a Home Assistant add-on sharing the
  host's Bluetooth adapter.
