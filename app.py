import socket
import struct
import binascii
import os
import time
from datetime import datetime, timezone

from influxdb_client import InfluxDBClient, Point
from influxdb_client.client.write_api import SYNCHRONOUS

# --- InfluxDB config ---
INFLUX_URL         = os.getenv("INFLUX_URL", "")   # required — set via env
INFLUX_ORG         = os.getenv("INFLUX_ORG", "dev")
INFLUX_BUCKET      = os.getenv("INFLUX_BUCKET", "heatpump")
INFLUX_TOKEN       = os.getenv("INFLUX_TOKEN", "")   # required — set via env, never hardcode
MEASUREMENT        = os.getenv("INFLUX_MEASUREMENT", "heatpump")
DEVICE_TAG         = os.getenv("DEVICE_TAG", "comfortzone")
FLUSH_SECONDS      = int(os.getenv("FLUSH_SECONDS", "60"))

# --- UDP / multicast config ---
LISTEN_PORT        = int(os.getenv("LISTEN_PORT", "4001"))
MULTICAST_GROUP    = os.getenv("MULTICAST_GROUP", "")   # e.g. "239.1.2.3"  — leave empty for unicast
MULTICAST_IFACE    = os.getenv("MULTICAST_IFACE", "0.0.0.0")  # local NIC IP to bind multicast to

# --- Frame layout ---
HEADER_LEN  = 21
SIZE_OFFSET = 10   # byte index of the size field in the ComfortZone header


# ---------------------------------------------------------------------------
# InfluxDB snapshot writer
# ---------------------------------------------------------------------------

class SnapshotInfluxWriter:
    def __init__(self):
        if not INFLUX_URL:
            raise RuntimeError("INFLUX_URL env var is required but not set")
        if not INFLUX_TOKEN:
            raise RuntimeError("INFLUX_TOKEN env var is required but not set")

        self.client    = InfluxDBClient(url=INFLUX_URL, token=INFLUX_TOKEN, org=INFLUX_ORG)
        self.write_api = self.client.write_api(write_options=SYNCHRONOUS)

        self.latest_fields: dict = {}
        self.latest_tags:   dict = {}
        self.last_flush:  float = 0.0

    def update(self, fields: dict, source_ip: str):
        self.latest_fields.update(fields)
        self.latest_tags["source_ip"] = source_ip
        self.latest_tags["device"]    = DEVICE_TAG

    def maybe_flush(self):
        now = time.monotonic()
        if now - self.last_flush < FLUSH_SECONDS:
            return
        self.last_flush = now

        if not self.latest_fields:
            return

        ts = datetime.now(timezone.utc)
        p  = Point(MEASUREMENT).time(ts)

        for k, v in self.latest_tags.items():
            p = p.tag(k, str(v))
        for k, v in self.latest_fields.items():
            p = p.field(k, v)

        self.write_api.write(bucket=INFLUX_BUCKET, org=INFLUX_ORG, record=p)
        print(f"[{ts.isoformat(timespec='seconds')}] wrote snapshot: {self.latest_fields}", flush=True)

    def close(self):
        try:
            self.client.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Protocol helpers
# ---------------------------------------------------------------------------

def s16le(payload: bytes, off: int) -> int:
    return int.from_bytes(payload[off:off+2], "little", signed=True)

def u16le(payload: bytes, off: int) -> int:
    return int.from_bytes(payload[off:off+2], "little", signed=False)

def crc8_maxim(data: bytes) -> int:
    crc = 0x00
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8C if (crc & 1) else (crc >> 1)
    return crc & 0xFF

def hexdump(data: bytes) -> str:
    return binascii.hexlify(data, sep=b" ").decode()


# ---------------------------------------------------------------------------
# Frame decoding
# ---------------------------------------------------------------------------

def decode_known(reg_hex: str, payload: bytes) -> dict:
    """Return a dict of named field→value for registers we know how to decode."""
    out = {}

    if reg_hex == "010203040b0d010400" and len(payload) == 114:
        out["TE0_Outdoor_temp"]   = s16le(payload, 52) / 10.0
        out["TE1_Flow_water"]     = s16le(payload, 54) / 10.0
        out["TE2_Return_water"]   = s16le(payload, 56) / 10.0
        out["TE3_Indoor_temp"]    = s16le(payload, 58) / 10.0
        out["TE4_Hot_gas_temp"]   = s16le(payload, 60) / 10.0
        out["TE5_Exchanger_out"]  = s16le(payload, 62) / 10.0
        out["TE6_Evaporator_in"]  = s16le(payload, 64) / 10.0
        out["TE7_Exhaust_air"]    = s16le(payload, 66) / 10.0

    return out


def parse_frame(frame: bytes) -> dict:
    dest    = frame[0:4]
    src     = frame[6:10]
    size    = frame[10]
    cmd     = chr(frame[11]) if 32 <= frame[11] <= 126 else f"\\x{frame[11]:02x}"
    reg     = frame[12:21]
    payload = frame[21:-1]
    crc     = frame[-1]
    return {"dest": dest, "src": src, "size": size, "cmd": cmd,
            "reg": reg, "payload": payload, "crc": crc}


def extract_frames_from_buffer(buf: bytearray) -> list[bytes]:
    """Pull complete, CRC-validated frames from buf (mutates buf in place)."""
    frames = []
    while True:
        if len(buf) < HEADER_LEN + 1:
            break

        size = buf[SIZE_OFFSET]
        if size < HEADER_LEN + 1 or size > 255:
            buf.pop(0)   # resync on misalignment
            continue

        if len(buf) < size:
            break        # wait for more data

        candidate = bytes(buf[:size])
        if crc8_maxim(candidate[:-1]) != candidate[-1]:
            buf.pop(0)   # bad CRC → resync
            continue

        frames.append(candidate)
        del buf[:size]

    return frames


# ---------------------------------------------------------------------------
# Socket setup
# ---------------------------------------------------------------------------

def build_socket() -> socket.socket:
    """
    Create and configure the UDP socket.

    Multicast mode: set MULTICAST_GROUP env var to the group address (e.g. 239.x.x.x).
                    Optionally set MULTICAST_IFACE to the local NIC IP that is on the
                    same VLAN as the Moxa box.
    Unicast mode:   leave MULTICAST_GROUP unset; socket binds 0.0.0.0:LISTEN_PORT.

    NOTE: Docker must be started with --network=host (or network_mode: host in Compose)
          so the container shares the host NIC and can receive multicast traffic.
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)

    if MULTICAST_GROUP:
        # Bind to the multicast group address so we only receive traffic for this group
        sock.bind((MULTICAST_GROUP, LISTEN_PORT))
        # Join the multicast group on the chosen interface
        mreq = struct.pack("4s4s",
                           socket.inet_aton(MULTICAST_GROUP),
                           socket.inet_aton(MULTICAST_IFACE))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
        print(f"Multicast mode: group={MULTICAST_GROUP} iface={MULTICAST_IFACE} port={LISTEN_PORT}", flush=True)
    else:
        sock.bind(("0.0.0.0", LISTEN_PORT))
        print(f"Unicast mode: 0.0.0.0:{LISTEN_PORT}", flush=True)

    return sock


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def main():
    influx  = SnapshotInfluxWriter()
    sock    = build_socket()
    buffers: dict[tuple, bytearray] = {}   # per (ip, port) sender

    try:
        while True:
            data, addr = sock.recvfrom(65535)

            buf = buffers.setdefault(addr, bytearray())
            buf.extend(data)

            for frame in extract_frames_from_buffer(buf):
                f = parse_frame(frame)
                if f["cmd"] == "r":
                    known = decode_known(f["reg"].hex(), f["payload"])
                    if known:
                        for k, v in known.items():
                            print(f"  {k}={v}", flush=True)
                        influx.update(known, source_ip=addr[0])

            influx.maybe_flush()

    except KeyboardInterrupt:
        print("Shutting down…", flush=True)
    finally:
        sock.close()
        influx.close()


if __name__ == "__main__":
    main()
