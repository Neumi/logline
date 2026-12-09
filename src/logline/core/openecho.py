"""Open Echo sonar (TUSS4470 shield): the serial protocol, version 3 (and 2).

Mirrors ``arduino/TUSS4470_arduino/protocol.h`` of the Open Echo project. Every packet,
in both directions::

    0xAA 0x55 | type u8 | length u16 LE | payload[length] | checksum u8

checksum = XOR of type, both length bytes and every payload byte. The shield sends
``PKT_ECHO`` per ping (the received signal, one byte per sample, and the bottom it found),
``PKT_SETTINGS`` on request and after each change, ``PKT_TEXT`` messages and ``PKT_REG``
register read-backs.
"""

import struct
from dataclasses import dataclass

SYNC = b"\xaa\x55"
PROTO_VERSION = 3
PKT_ECHO, PKT_SETTINGS, PKT_TEXT, PKT_REG = 0x01, 0x02, 0x03, 0x04
DEVICE_PACKETS = {PKT_ECHO, PKT_SETTINGS, PKT_TEXT, PKT_REG}
CMD_GET_SETTINGS, CMD_SET_PARAM, CMD_PING_ONCE = 0x10, 0x11, 0x14
P_STREAMING = 11  # CMD_SET_PARAM id: 0 = stopped, 1 = continuous pings

MAX_SAMPLES = 20_000
ECHO_TRAILER = 10  # depth u16, temp i16, vdrv u16, seq u16, prescaler u8, status u8 (v2: 9)
MAX_PAYLOAD = MAX_SAMPLES + ECHO_TRAILER
DEPTH_NONE, TEMP_NONE, VDRV_NONE = 0xFFFF, -32768, 0xFFFF
F_CPU = 16e6
SETTINGS_SIZE, SETTINGS_SIZE_V2 = 24, 20


def sample_period(prescaler: int) -> float:
    """Seconds per sample: the ADC takes 13 clock cycles at F_CPU / prescaler."""
    return 13 * prescaler / F_CPU


def xor8(data: bytes | bytearray) -> int:
    x = 0
    for b in data:
        x ^= b
    return x


def build_packet(kind: int, payload: bytes = b"") -> bytes:
    body = bytes([kind]) + struct.pack("<H", len(payload)) + payload
    return SYNC + body + bytes([xor8(body)])


def set_param(param: int, value: int) -> bytes:
    return build_packet(CMD_SET_PARAM, struct.pack("<BI", param, value & 0xFFFFFFFF))


class PacketReader:
    """Splits a byte stream into packets; finds its way back after noise, a cut-off
    packet or a reset of the shield. ``bad``: bytes skipped (bad checksums, noise)."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.bad = 0

    def feed(self, data: bytes) -> list[bytes]:
        """The complete packets (sync to checksum) in what came so far."""
        self.buf += data
        out = []
        b = self.buf
        start = 0
        while True:
            i = b.find(SYNC, start)
            if i < 0:  # keep a trailing 0xAA: it may be the first half of a sync
                start = len(b) - 1 if b.endswith(b"\xaa") else len(b)
                break
            start = i
            if len(b) - i < 5:
                break
            kind, length = b[i + 2], b[i + 3] | (b[i + 4] << 8)
            if kind not in DEVICE_PACKETS or length > MAX_PAYLOAD:
                start, self.bad = i + 1, self.bad + 1
                continue
            total = 6 + length
            if len(b) - i < total:
                break
            if xor8(b[i + 2 : i + total - 1]) != b[i + total - 1]:
                start, self.bad = i + 1, self.bad + 1
                continue
            out.append(bytes(b[i : i + total]))
            start = i + total
        del b[:start]
        if len(b) > 4 * MAX_PAYLOAD:  # never: a packet is at most MAX_PAYLOAD long
            b.clear()
        return out


def unpack(packet: bytes) -> tuple[int, bytes]:
    """(type, payload) of one packet from PacketReader; ValueError if it is not one."""
    if len(packet) < 6 or packet[:2] != SYNC:
        raise ValueError("not an Open Echo packet")
    kind, length = packet[2], packet[3] | (packet[4] << 8)
    if len(packet) != 6 + length or xor8(packet[2:-1]) != packet[-1]:
        raise ValueError("bad Open Echo packet length or checksum")
    return kind, packet[5:-1]


@dataclass(frozen=True, slots=True)
class Echo:
    samples: bytes  # the received signal, 0-255, one per sample from the burst on
    depth_index: int | None  # the sample where the shield found the bottom
    temperature: float | None  # °C (the shield has no sensor yet)
    drive_voltage: float | None  # V
    seq: int  # counts the pings (16 bit): gaps are lost pings
    sample_time: float  # s per sample
    status: int | None  # v3: TUSS4470 status before the burst; 0x80 = VDRV not charged


def decode_echo(p: bytes) -> Echo | None:
    # v3 ends with a status byte that always has bits 6 and 5 set; the v2 prescaler byte
    # (16/32/64/128) never has both
    v3 = len(p) > 0 and (p[-1] & 0x60) == 0x60
    n = len(p) - (10 if v3 else 9)
    if n <= 0:
        return None
    depth, temp, vdrv, seq, presc = struct.unpack_from("<HhHHB", p, n)
    return Echo(
        samples=p[:n],
        depth_index=None if depth == DEPTH_NONE or depth >= n else depth,
        temperature=None if temp == TEMP_NONE else temp / 100,
        drive_voltage=None if vdrv == VDRV_NONE else vdrv / 100,
        seq=seq,
        sample_time=sample_period(presc or 16),
        status=p[-1] if v3 else None,
    )


def decode_settings(p: bytes) -> dict[str, int] | None:
    if len(p) not in (SETTINGS_SIZE, SETTINGS_SIZE_V2):
        return None
    num, blind, freq, interval = struct.unpack_from("<HHIH", p, 1)
    s = {
        "proto": p[0],
        "num_samples": num,
        "blindzone": blind,
        "drive_freq": freq,
        "ping_interval": interval,
        "burst_pulses": p[11],
        "depth_mode": p[12],
        "adc_prescaler": p[18],
        "streaming": p[19],
    }
    return s


def encode_echo(
    samples: bytes, depth_index: int | None, seq: int, prescaler: int = 16, status: int = 0x60
) -> bytes:
    """A PKT_ECHO packet as the shield sends it (the simulator, tests)."""
    trailer = struct.pack(
        "<HhHHBB",
        DEPTH_NONE if depth_index is None else depth_index,
        TEMP_NONE,
        VDRV_NONE,
        seq & 0xFFFF,
        prescaler,
        status,
    )
    return build_packet(PKT_ECHO, samples + trailer)


def encode_settings(
    num_samples: int,
    blindzone: int,
    drive_freq: int,
    ping_interval: int,
    prescaler: int = 16,
    streaming: int = 1,
) -> bytes:
    """A PKT_SETTINGS packet (protocol v3) as the shield sends it (the simulator, tests)."""
    payload = bytes([PROTO_VERSION]) + struct.pack(
        "<HHIH", num_samples, blindzone, drive_freq, ping_interval
    )
    payload += bytes([16, 1, 128, 0x1F, 0, 1, 0x0F, prescaler, streaming, 0, 0, 0, 0])
    return build_packet(PKT_SETTINGS, payload)
