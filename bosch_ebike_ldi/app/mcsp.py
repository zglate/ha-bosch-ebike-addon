"""
MCSP: the Bosch smart-system channel the Flow app uses over Bluetooth LE.

Two layers, both pure Python (no Bluetooth here):

Transport frames (on characteristics 0011 receive / 0012 send)
    byte0 = channel << 5 | end << 4 | length >> 8,  byte1 = length & 0xFF
    Wire channel 0 carries transport commands; wire channel 1 the messagebus.
    A message can span several frames; one notification can hold several.

Messagebus messages (inside wire channel 1)
    notification  [src | 0x8000 : 2] body
    directed      [src : 2][dst (| 0x8000 = success) : 2][op << 4 | seq]
                  [status, only on a failed response] body
    Addresses are big-endian; bit 15 is a flag, the logical id is & 0x7FFF.

SAFETY: this add-on only ever reads. `check_outgoing` rejects anything that is
not a read, subscribe, unsubscribe, an "unsupported" reply, or one of three
transport setup commands. It is called on every frame before it is sent.
"""
from __future__ import annotations

import re
from typing import NamedTuple

SERVICE_UUID = "00000010-eaa2-11e9-81b4-2a2ae2dbcce4"
RX_UUID = "00000011-eaa2-11e9-81b4-2a2ae2dbcce4"     # bike -> us, notify
TX_UUID = "00000012-eaa2-11e9-81b4-2a2ae2dbcce4"     # us -> bike, write w/o response

COMMAND_CHANNEL = 0
MESSAGEBUS_CHANNEL = 1
MAX_MESSAGE = 16 * 1024          # reassembly limit per channel
DEFAULT_PACKET = 244             # until the link's MTU says otherwise

# Transport commands (wire channel 0): [command id][body]
CMD_VERSION = 1
CMD_ADVANCED_TRANSMIT_WINDOW = 2
CMD_DISABLE_FLOW_CONTROL = 3
CMD_MAX_SEGMENTATION_PACKET = 4
OUR_VERSION = 3

# Messagebus operations
READ, READ_RESPONSE, WRITE, WRITE_RESPONSE = 0, 1, 2, 3
RPC, RPC_RESPONSE, SUBSCRIBE, SUBSCRIBE_RESPONSE = 4, 5, 6, 7
UNSUBSCRIBE, UNSUBSCRIBE_RESPONSE = 8, 9
OP_NAMES = {READ: "READ", READ_RESPONSE: "READ_RESPONSE", WRITE: "WRITE",
            WRITE_RESPONSE: "WRITE_RESPONSE", RPC: "RPC", RPC_RESPONSE: "RPC_RESPONSE",
            SUBSCRIBE: "SUBSCRIBE", SUBSCRIBE_RESPONSE: "SUBSCRIBE_RESPONSE",
            UNSUBSCRIBE: "UNSUBSCRIBE", UNSUBSCRIBE_RESPONSE: "UNSUBSCRIBE_RESPONSE"}

STATUS_NAMES = {0: "SUCCESS", 1: "OVERLOADED", 2: "NO_ROUTE_FOUND", 3: "NOT_READY",
                4: "UNSUPPORTED", 6: "DENIED", 7: "INVALID_VALUE", 8: "MALFORMED",
                9: "TIMEOUT", 10: "TOO_LARGE", 255: "UNKNOWN_ERROR"}
UNSUPPORTED = 4

APP_GATEWAY = 0x4080             # the address our requests come from
FLAG = 0x8000


class UnsafeFrame(RuntimeError):
    """Raised when something other than a read-only frame would be sent."""


# ── Transport frames ─────────────────────────────────────────────────────────

def frame(channel: int, payload: bytes, packet_size: int = DEFAULT_PACKET) -> list[bytes]:
    """Split a channel payload into wire frames that each fit packet_size."""
    chunk = max(1, min(packet_size - 2, 0x0FFF))
    pieces = [payload[i:i + chunk] for i in range(0, len(payload), chunk)] or [b""]
    out = []
    for i, piece in enumerate(pieces):
        end = i == len(pieces) - 1
        header = (channel << 5) | (0x10 if end else 0) | (len(piece) >> 8)
        out.append(bytes([header, len(piece) & 0xFF]) + piece)
    return out


class Deframer:
    """Reassembles channel payloads from notifications. One per connection."""

    def __init__(self) -> None:
        self._pending = b""                  # bytes of an incomplete frame
        self._channels: dict[int, bytes] = {}
        self.dropped_messages = 0            # oversized messages thrown away
        self.dropped_bytes = 0

    def partial_bytes(self) -> int:
        """Bytes held for incomplete frames/messages (lost if reset now)."""
        return len(self._pending) + sum(len(v) for v in self._channels.values())

    def reset(self) -> None:
        self._pending, self._channels = b"", {}

    def feed(self, data: bytes) -> list[tuple[int, bytes]]:
        """Add received bytes; return completed (channel, payload) pairs."""
        buf, done = self._pending + data, []
        while len(buf) >= 2:
            channel = buf[0] >> 5
            end = bool(buf[0] & 0x10)
            length = ((buf[0] & 0x0F) << 8) | buf[1]
            if len(buf) < 2 + length:
                break                        # rest arrives in a later notification
            piece, buf = buf[2:2 + length], buf[2 + length:]
            message = self._channels.pop(channel, b"") + piece
            if len(message) > (LBT_MAX_MESSAGE if channel in LBT_CHANNELS else MAX_MESSAGE):
                self.dropped_messages += 1     # drop oversized message, but count it
                self.dropped_bytes += len(message)
                continue
            if end:
                done.append((channel, message))
            else:
                self._channels[channel] = message
        if len(buf) > MAX_MESSAGE:
            self.dropped_bytes += len(buf)
            buf = b""
        self._pending = buf
        return done


# ── Transport commands (channel 0) ───────────────────────────────────────────

def parse_commands(payload: bytes) -> tuple[int, bytes]:
    """A channel-0 payload is one command: (command id, body)."""
    return (payload[0], payload[1:]) if payload else (0, b"")


def handshake(packet_size: int) -> list[bytes]:
    """Our transport setup: version, max packet size, flow control off."""
    size = max(20, min(packet_size, 0xFFFF))
    commands = [bytes([CMD_VERSION, OUR_VERSION]),
                bytes([CMD_MAX_SEGMENTATION_PACKET, size >> 8, size & 0xFF])]
    commands += [bytes([CMD_DISABLE_FLOW_CONTROL, ch]) for ch in range(1, 8)]
    return [f for c in commands for f in frame(COMMAND_CHANNEL, c)]


# ── Messagebus ───────────────────────────────────────────────────────────────

class Message(NamedTuple):
    kind: str            # "notify", "request" or "response"
    src: int             # logical address (flag removed)
    dst: int | None
    op: int | None
    seq: int | None
    status: int | None   # responses only; 0 = success
    body: bytes


def parse_message(payload: bytes) -> Message:
    if len(payload) < 2:
        raise ValueError("messagebus payload shorter than 2 bytes")
    src_raw = int.from_bytes(payload[:2], "big")
    if src_raw & FLAG:
        return Message("notify", src_raw & 0x7FFF, None, None, None, None, payload[2:])
    if len(payload) < 5:
        raise ValueError("directed message shorter than 5 bytes")
    dst_raw = int.from_bytes(payload[2:4], "big")
    op, seq = payload[4] >> 4, payload[4] & 0x0F
    if op % 2 == 1:                              # odd operations are responses
        if dst_raw & FLAG:
            return Message("response", src_raw, dst_raw & 0x7FFF, op, seq, 0, payload[5:])
        status = payload[5] if len(payload) > 5 else 255
        return Message("response", src_raw, dst_raw, op, seq, status, payload[6:])
    return Message("request", src_raw, dst_raw & 0x7FFF, op, seq, None, payload[5:])


def request(op: int, dst: int, seq: int, body: bytes = b"", src: int = APP_GATEWAY) -> bytes:
    """A request from us to a bike datapoint."""
    return (src.to_bytes(2, "big") + ((dst & 0x7FFF) | FLAG).to_bytes(2, "big")
            + bytes([(op << 4) | (seq & 0x0F)]) + body)


def unsupported_reply(req: Message) -> bytes:
    """Decline a request the bike sent us (we implement no phone features).

    The reply comes from the addressed object in the 0x41xx range, goes back
    to the requester without the success flag, and carries the status byte.
    """
    src = 0x4100 | (req.dst & 0xFF)
    return (src.to_bytes(2, "big") + (req.src & 0x7FFF).to_bytes(2, "big")
            + bytes([((req.op + 1) << 4) | req.seq, UNSUPPORTED]))


class Sequence:
    """4-bit request sequence numbers, wrapping 1..15 (0 is never used)."""

    def __init__(self) -> None:
        self._last = 0

    def next(self) -> int:
        self._last = self._last % 15 + 1
        return self._last


# ── Safety ───────────────────────────────────────────────────────────────────

SAFE_COMMANDS = {CMD_VERSION, CMD_DISABLE_FLOW_CONTROL, CMD_MAX_SEGMENTATION_PACKET}
SAFE_REQUESTS = {READ, SUBSCRIBE, UNSUBSCRIBE}

# The calls (RPC) always allowed: getters that change nothing, each only with
# its exact argument shape. The System Controller is a Bluetooth central for
# wireless remotes (Mini Remote); the Flow app asks it for a remote's battery
# level, passing only the remote's id (a BleCentralPeripheralIdentifier). The
# drive unit answers distance and energy per assist mode, given only the mode's
# id (a ConfigId, at most 10 characters, e.g. "A100GAAAA0"). Any other call, or
# any other argument, is refused.
GET_REMOTE_BATTERY = 0x2220                    # RemoteControl.bleCentralGetBatteryService
# The same remote's standard and Bosch Device Information services (maker,
# model, serial, firmware): same argument as the battery getter. Defined in
# the Flow app's bus table next to it; the app itself doesn't call them.
GET_REMOTE_DIS = 0x221E                        # RemoteControl.bleCentralGetDeviceInformationService
GET_REMOTE_BOSCH_DIS = 0x221F                  # ...GetBoschDeviceInformationService
REMOTE_ID_CALLS = {GET_REMOTE_BATTERY: "RemoteControl.bleCentralGetBatteryService",
                   GET_REMOTE_DIS: "RemoteControl.bleCentralGetDeviceInformationService",
                   GET_REMOTE_BOSCH_DIS: "RemoteControl.bleCentralGetBoschDeviceInformationService"}
GET_ASSIST_MODE_STATISTICS = 0x108C            # DriveUnit.getAssistModeStatistics
ACTIVE_ASSIST_MODES = 0x184E                   # DriveUnit.activeAssistModes: [ConfigId]
SAFE_CALLS = {*REMOTE_ID_CALLS, GET_ASSIST_MODE_STATISTICS}
_MODE_ID = re.compile(rb"[A-Z0-9]{1,10}")
REMOTE_DATABASE = 0x2210                       # RemoteControl.bleCentralDatabase
REMOTE_BATTERY_CHANGED = 0x2221                # RemoteControl.bleCentralBatteryServiceChanged


def _varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte, value = value & 0x7F, value >> 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def remote_id_body(remote_id: int) -> bytes:
    """BleCentralPeripheralIdentifier {value: id}; id 0 is the empty message."""
    return b"" if remote_id == 0 else b"\x08" + _varint(remote_id)


def is_remote_id_body(body: bytes) -> bool:
    """True only for exactly what remote_id_body() produces (ids up to 255)."""
    return any(body == remote_id_body(i) for i in range(256))


def mode_id_body(mode_id: str) -> bytes:
    """ConfigId {value: mode id}."""
    raw = mode_id.encode("ascii")
    return b"\x0a" + bytes([len(raw)]) + raw


def is_mode_id_body(body: bytes) -> bool:
    """True only for a ConfigId holding 1-10 capital letters or digits."""
    return len(body) >= 3 and body[0] == 0x0A and body[1] == len(body) - 2 \
        and _MODE_ID.fullmatch(body[2:]) is not None


def mode_ids(body: bytes) -> list[str]:
    """activeAssistModes: repeated {1: ConfigId{1: id}} -> ids that pass the guard."""
    out = []
    for number, wire, value in _fields(body):
        if number == 1 and wire == 2:
            inner = next((v for n, w, v in _fields(value) if n == 1 and w == 2), b"")
            if _MODE_ID.fullmatch(inner):
                out.append(inner.decode("ascii"))
    return out


def assist_mode_statistics(body: bytes) -> dict | None:
    """AssistModeStatisticsNullable {1: {1: distance m, 2: consumed energy Wh}};
    empty = no value for that mode."""
    inner = next((v for n, w, v in _fields(body) if n == 1 and w == 2), None)
    if inner is None:
        return None
    f = {n: v for n, w, v in _fields(inner) if w == 0}
    return {"m": f.get(1, 0), "wh": f.get(2, 0)}


def _fields(body: bytes) -> list[tuple[int, int, object]]:
    """Top-level protobuf fields: (number, wire type, int or bytes)."""
    out, pos = [], 0
    while pos < len(body):
        key, pos = _read_varint(body, pos)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, pos = _read_varint(body, pos)
        elif wire == 2:
            size, pos = _read_varint(body, pos)
            value, pos = body[pos:pos + size], pos + size
            if pos > len(body):
                raise ValueError("truncated field")
        else:
            raise ValueError(f"wire type {wire}")
        out.append((number, wire, value))
    return out


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        if pos >= len(data) or shift > 63:
            raise ValueError("bad varint")
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return value, pos


def remote_ids(body: bytes) -> list[int]:
    """BleCentralDatabase: repeated BleCentralPeripheralIdentifier -> ids."""
    ids = []
    for number, wire, value in _fields(body):
        if number == 1 and wire == 2:
            inner = dict((n, v) for n, w, v in _fields(value) if w == 0)
            ids.append(int(inner.get(1, 0)))
    return ids


def remote_battery_level(body: bytes) -> int | None:
    """BleBatteryServiceNullable {value: BleBatteryService {battery_level}},
    or a bare BleBatteryService {battery_level}. Only 1..100 counts: an empty
    reply (no value, an empty slot, a remote that didn't answer) is None, never
    0 %, so it can't raise a false "battery low"."""
    level = None
    for number, wire, value in _fields(body):
        if number == 1 and wire == 2:
            inner = dict((n, v) for n, w, v in _fields(value) if w == 0)
            level = inner.get(1)
        elif number == 1 and wire == 0:
            level = value
    return int(level) if isinstance(level, int) and 1 <= level <= 100 else None


# ── Sounds (off unless the user enables the `sounds` option) ─────────────────
# The display/controller's buzzer: RemoteControl.playSound with a PlaySound
# message {1: pattern, 2: Tones {repeated Tone {1: frequency Hz, 2: duration}}}.
# Only Bosch's POSITIVE pattern or a CUSTOM tune within the bounds below.
PLAY_SOUND = 0x2289                            # RemoteControl.playSound
SOUND_POSITIVE, SOUND_CUSTOM = 6, 7            # SoundPatternEnum
TUNE_MAX_NOTES = 32
TUNE_FREQ = (0, 8000)                          # Hz; 0 = a rest
TUNE_NOTE_MAX = 2000                           # per note, in the bike's duration unit
TUNE_TOTAL_MAX = 8000

_NOTE_INDEX = {"C": 0, "C#": 1, "DB": 1, "D": 2, "D#": 3, "EB": 3, "E": 4, "F": 5, "F#": 6,
               "GB": 6, "G": 7, "G#": 8, "AB": 8, "A": 9, "A#": 10, "BB": 10, "B": 11}


def note_frequency(name: str) -> int:
    """'E6' -> 1319 Hz (A4 = 440 Hz, equal temperament); 'R' or 'REST' -> 0."""
    name = name.strip().upper()
    if name in ("R", "REST", "0"):
        return 0
    if name.isdigit():
        return int(name)
    m = re.fullmatch(r"([A-G][#B]?)(-?\d)", name)
    if not m or m.group(1) not in _NOTE_INDEX:
        raise ValueError(f"not a note: {name!r}")
    semitones = _NOTE_INDEX[m.group(1)] + 12 * (int(m.group(2)) + 1) - 69
    return round(440 * 2 ** (semitones / 12))


def parse_tune(text: str) -> list[tuple[int, int]]:
    """'E6:125 G6:125 2637:250 R:50' -> [(Hz, duration), ...]. Raises ValueError
    for anything outside the bounds, so a bad option never reaches the bike."""
    tones = []
    for part in text.replace(",", " ").split():
        note, _, length = part.partition(":")
        if not length.isdigit():
            raise ValueError(f"{part!r}: write it as NOTE:LENGTH, e.g. E6:125")
        tones.append((note_frequency(note), int(length)))
    check_tune(tones)
    return tones


def check_tune(tones: list[tuple[int, int]]) -> None:
    if not 1 <= len(tones) <= TUNE_MAX_NOTES:
        raise ValueError(f"a tune has 1 to {TUNE_MAX_NOTES} notes")
    for freq, length in tones:
        if not TUNE_FREQ[0] <= freq <= TUNE_FREQ[1] or not 1 <= length <= TUNE_NOTE_MAX:
            raise ValueError(f"note {freq} Hz / {length} out of range")
    if sum(length for _, length in tones) > TUNE_TOTAL_MAX:
        raise ValueError("tune too long")


def play_sound_body(pattern: int, tones: list[tuple[int, int]] | None = None) -> bytes:
    """PlaySound {pattern, custom_pattern: Tones} (protobuf)."""
    body = b"\x08" + _varint(pattern)
    if tones:
        inner = b""
        for freq, length in tones:
            tone = (b"\x08" + _varint(freq) if freq else b"") + b"\x10" + _varint(length)
            inner += b"\x0a" + _varint(len(tone)) + tone
        body += b"\x12" + _varint(len(inner)) + inner
    return body


def is_safe_play_sound(body: bytes) -> bool:
    """Exactly POSITIVE (no tones) or CUSTOM with a tune within the bounds."""
    try:
        fields = _fields(body)
        pattern = [v for n, w, v in fields if n == 1 and w == 0]
        tunes = [v for n, w, v in fields if n == 2 and w == 2]
        if len(pattern) != 1 or len(fields) != 1 + len(tunes) or len(tunes) > 1:
            return False
        if pattern[0] == SOUND_POSITIVE:
            return not tunes
        if pattern[0] != SOUND_CUSTOM or not tunes:
            return False
        tones = []
        for n, w, tone in _fields(tunes[0]):
            if n != 1 or w != 2:
                return False
            t = {k: v for k, kw, v in _fields(tone) if kw == 0 and k in (1, 2)}
            if len(_fields(tone)) != len(t):
                return False
            tones.append((t.get(1, 0), t.get(2, 0)))
        check_tune(tones)
        return play_sound_body(SOUND_CUSTOM, tones) == body      # canonical form only
    except ValueError:
        return False


# ── Files from the bike (off unless the user enables the `bike_files` option) ─
# Large Binary Transport (LBT): the bike pushes a file to the app after the app
# asks with an RPC; the transfer runs on MCSP channels 2-5. See
# research/LBT_TRANSFER.md. Allowed with the option: the two "please upload"
# RPCs (a list of any of the five types; a file only of the statistic or
# collected-data-set type), and on the LBT channels only
# ACCEPT (offset 0) and INTERRUPT. Nothing that writes to or deletes on the bike.
UPLOAD_READINESS = 0x22C1          # READY_FOR_UPLOAD 0 / NOT_READY 1
UPLOAD_METADATA = 0x22C2           # bike pushes the list of files (to 0x4204)
UPLOAD_RESOURCE = 0x22C3           # bike pushes one file (to 0x4207 / 0x4205)
FILE_CALLS = {UPLOAD_METADATA, UPLOAD_RESOURCE}
RES_COLLECTED_DATA_SET, RES_DEV_LOG, RES_STATISTIC, RES_USER_DATA, RES_TRUSTED_DATA_PACK = range(5)
FILE_TYPES = {RES_COLLECTED_DATA_SET, RES_STATISTIC}      # may be listed and fetched
# Only ever listed (names and sizes): the Flow app has no handler for these,
# and fetching a data-set file was seen to make the bike start a new log.
LIST_ONLY_TYPES = {RES_DEV_LOG, RES_USER_DATA, RES_TRUSTED_DATA_PACK}
LIST_TYPES = FILE_TYPES | LIST_ONLY_TYPES
UPLOAD_RETURN = {0: "ACCEPTED", 1: "NOT_READY", 2: "DOES_NOT_EXIST", 3: "ERROR",
                 4: "ACCESS_DENIED", 5: "NO_CONTENT"}
LBT_CHANNELS = {2, 3, 4, 5}
LBT_MAX_MESSAGE = 4 * 1024 * 1024  # one LBT message (a PAYLOAD chunk) may be large
LBT_PUSH, LBT_PULL, LBT_ACCEPT, LBT_PAYLOAD, LBT_COMPLETED, LBT_INTERRUPT = range(6)
LBT_FAILURES = {0: "unknown", 1: "unsupported version", 2: "timeout", 3: "unknown resource",
                4: "duplicate resource", 5: "size mismatch", 6: "out of memory"}
RESOURCE_METADATA_DP = 0x4204
FILE_DPS = {0x4205: "collected data set", 0x4207: "statistic"}


def metadata_body(resource_type: int) -> bytes:
    """UploadResourceMetadataParameter {type, destination: MOBILE_APP (0)}."""
    return b"\x08" + _varint(resource_type) if resource_type else b""


def resource_body(resource_type: int, name: str) -> bytes:
    """UploadResourceParameter {type, name: ResourceName {value}, destination 0}."""
    raw = name.encode()
    inner = b"\x0a" + _varint(len(raw)) + raw
    return (b"\x08" + _varint(resource_type) if resource_type else b"") \
        + b"\x12" + _varint(len(inner)) + inner


def _safe_name(name: str) -> bool:
    raw = name.encode()
    return 0 < len(raw) <= 127 and all(32 <= c < 127 for c in raw)


def is_safe_file_call(dp: int, body: bytes) -> bool:
    if dp == UPLOAD_METADATA:
        return any(body == metadata_body(t) for t in LIST_TYPES)
    if dp == UPLOAD_RESOURCE:
        try:
            fields = _fields(body)
            name = next(v for n, w, v in fields if n == 2 and w == 2)
            name = next(v for n, w, v in _fields(name) if n == 1 and w == 2).decode()
            kind = next((v for n, w, v in fields if n == 1 and w == 0), 0)
        except (ValueError, StopIteration, UnicodeDecodeError):
            return False
        return kind in FILE_TYPES and _safe_name(name) and body == resource_body(kind, name)
    return False


def lbt_accept() -> bytes:
    return bytes([LBT_ACCEPT]) + (0).to_bytes(4, "big")


def lbt_interrupt(code: int) -> bytes:
    return bytes([LBT_INTERRUPT, code])


def lbt_completed(received: int) -> bytes:
    """The receiver's COMPLETED(bytes received): the Flow app sends it once it
    has all announced bytes, then waits for the bike's COMPLETED and compares
    (ChannelRequestHandler.handlePushRequest, jadx fallback dump)."""
    return bytes([LBT_COMPLETED]) + received.to_bytes(4, "big")


def is_safe_lbt(payload: bytes) -> bool:
    """Only ACCEPT at offset 0, COMPLETED with a byte count, INTERRUPT with a
    known code. Never PUSH, PULL or PAYLOAD: we send the bike no data."""
    return payload == lbt_accept() or (len(payload) == 5 and payload[0] == LBT_COMPLETED) or (
        len(payload) == 2 and payload[0] == LBT_INTERRUPT and payload[1] in LBT_FAILURES)


def parse_lbt(payload: bytes) -> dict:
    """An LBT message from the bike (big-endian; version 1)."""
    if not payload:
        raise ValueError("empty LBT message")
    kind = payload[0]
    if kind in (LBT_PUSH, LBT_PULL):
        if len(payload) < 9:
            raise ValueError("short LBT header")
        n = payload[8]
        return {"type": "push" if kind == LBT_PUSH else "pull", "version": payload[1],
                "dp": int.from_bytes(payload[2:4], "big"),
                ("size" if kind == LBT_PUSH else "offset"): int.from_bytes(payload[4:8], "big"),
                "id": payload[9:9 + n].decode(errors="replace")}
    if kind == LBT_ACCEPT and len(payload) >= 5:
        return {"type": "accept", "offset": int.from_bytes(payload[1:5], "big")}
    if kind == LBT_PAYLOAD:
        return {"type": "payload", "data": payload[1:]}
    if kind == LBT_COMPLETED and len(payload) >= 5:
        return {"type": "completed", "size": int.from_bytes(payload[1:5], "big")}
    if kind == LBT_INTERRUPT and len(payload) >= 2:
        return {"type": "interrupt", "code": payload[1],
                "reason": LBT_FAILURES.get(payload[1], str(payload[1]))}
    raise ValueError(f"unknown LBT message {payload[:1].hex()}")


def resource_list(body: bytes) -> list[tuple[str, int]]:
    """ResourceMetadataList -> [(name, size)]."""
    out = []
    for n, w, entry in _fields(body):
        if n != 1 or w != 2:
            continue
        name, size = "", 0
        for fn, fw, fv in _fields(entry):
            if fn == 1 and fw == 2:
                name = next((v.decode(errors="replace") for k, kw, v in _fields(fv)
                             if k == 1 and kw == 2), "")
            elif fn == 2 and fw == 0:
                size = fv
        out.append((name, size))
    return out


def upload_return(body: bytes) -> str:
    """UploadRequestReturnEnumMessage {value} -> name (empty = ACCEPTED)."""
    try:
        value = next((v for n, w, v in _fields(body) if n == 1 and w == 0), 0)
    except ValueError:
        return "unreadable"
    return UPLOAD_RETURN.get(value, str(value))


def check_outgoing(channel: int, payload: bytes, sounds: bool = False,
                   files: bool = False) -> None:
    """Raise UnsafeFrame unless the payload is read-only by construction (plus,
    with `sounds`, one bounded play-sound call; with `files`, the upload
    requests and LBT ACCEPT / INTERRUPT)."""
    if files and channel in LBT_CHANNELS:
        if is_safe_lbt(payload):
            return
        raise UnsafeFrame(f"LBT message {payload[:1].hex()} not allowed")
    if channel == COMMAND_CHANNEL:
        if not payload or payload[0] not in SAFE_COMMANDS:
            raise UnsafeFrame(f"transport command {payload[:1].hex()} not allowed")
        return
    if channel != MESSAGEBUS_CHANNEL:
        raise UnsafeFrame(f"channel {channel} not allowed")
    msg = parse_message(payload)
    if msg.kind == "request" and msg.op in SAFE_REQUESTS and not msg.body:
        return
    if msg.kind == "request" and msg.op == RPC and (
            (msg.dst in REMOTE_ID_CALLS and is_remote_id_body(msg.body))
            or (msg.dst == GET_ASSIST_MODE_STATISTICS and is_mode_id_body(msg.body))):
        return
    if sounds and msg.kind == "request" and msg.op == RPC and msg.dst == PLAY_SOUND \
            and is_safe_play_sound(msg.body):
        return
    if files and msg.kind == "request" and msg.op == RPC and msg.dst in FILE_CALLS \
            and is_safe_file_call(msg.dst, msg.body):
        return
    if msg.kind == "response" and msg.status == UNSUPPORTED and not msg.body:
        return
    raise UnsafeFrame(f"{msg.kind} {OP_NAMES.get(msg.op, msg.op)} not allowed")
