"""
Tests for czbridge — ComfortZone UDP frame parser.

Run with:  pytest test_czbridge.py -v
"""

import struct
import pytest

from app import (
    crc8_maxim,
    extract_frames_from_buffer,
    parse_frame,
    decode_known,
    s16le,
    u16le,
    HEADER_LEN,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def build_frame(dest: bytes, src: bytes, cmd: int, reg: bytes, payload: bytes) -> bytes:
    """Construct a complete, CRC-valid frame byte string."""
    assert len(dest) == 4
    assert len(src) == 4
    assert len(reg) == 9

    filler = b"\x00\x00"                  # bytes [4:6] between dest and src
    size   = HEADER_LEN + len(payload) + 1  # total frame length incl. CRC byte

    body = (
        dest               +   # [0:4]
        filler             +   # [4:6]
        src                +   # [6:10]
        bytes([size])      +   # [10]  size field
        bytes([cmd])       +   # [11]  command byte
        reg                +   # [12:21]
        payload                # [21:size-1]
    )
    assert len(body) == size - 1
    return body + bytes([crc8_maxim(body)])


def make_temp_payload(temps: list[float]) -> bytes:
    """
    Build a 114-byte payload with 8 temperature values packed as signed int16-LE
    at offsets 52, 54, 56, 58, 60, 62, 64, 66  (tenths of a degree).
    """
    buf = bytearray(114)
    for i, temp in enumerate(temps):
        struct.pack_into("<h", buf, 52 + i * 2, int(round(temp * 10)))
    return bytes(buf)


# ---------------------------------------------------------------------------
# CRC
# ---------------------------------------------------------------------------

class TestCrc8Maxim:
    def test_zero_byte(self):
        assert crc8_maxim(b"\x00") == 0x00

    def test_single_0xff(self):
        # Known result for 0xFF through the Maxim/Dallas CRC-8
        assert crc8_maxim(b"\xff") == 0x35

    def test_empty(self):
        assert crc8_maxim(b"") == 0x00

    def test_roundtrip(self):
        """Appending the CRC of a message to itself should yield CRC 0x00."""
        data = b"\x01\x02\x03\x04\x05"
        crc  = crc8_maxim(data)
        assert crc8_maxim(data + bytes([crc])) == 0x00

    def test_deterministic(self):
        data = b"\xDE\xAD\xBE\xEF"
        assert crc8_maxim(data) == crc8_maxim(data)


# ---------------------------------------------------------------------------
# Frame extraction
# ---------------------------------------------------------------------------

class TestExtractFrames:
    DEST = b"\x01\x02\x03\x04"
    SRC  = b"\x0a\x0b\x0c\x0d"
    REG  = bytes(9)

    def _frame(self, cmd=ord("r"), payload=b"\x01\x02"):
        return build_frame(self.DEST, self.SRC, cmd, self.REG, payload)

    def test_empty_buffer(self):
        buf = bytearray()
        assert extract_frames_from_buffer(buf) == []
        assert buf == bytearray()

    def test_single_valid_frame(self):
        frame = self._frame()
        buf   = bytearray(frame)
        result = extract_frames_from_buffer(buf)
        assert len(result) == 1
        assert result[0] == frame
        assert len(buf) == 0   # fully consumed

    def test_two_back_to_back_frames(self):
        f1 = self._frame(payload=b"\x01")
        f2 = self._frame(payload=b"\x02\x03")
        buf = bytearray(f1 + f2)
        result = extract_frames_from_buffer(buf)
        assert len(result) == 2
        assert result[0] == f1
        assert result[1] == f2

    def test_partial_frame_left_in_buffer(self):
        frame = self._frame()
        partial = frame[:-4]          # deliberately truncated
        buf = bytearray(partial)
        result = extract_frames_from_buffer(buf)
        assert result == []
        assert bytes(buf) == partial  # nothing consumed

    def test_garbage_prefix_resyncs(self):
        """A few garbage bytes before a valid frame should be skipped."""
        frame   = self._frame()
        garbage = b"\xAA\xBB\xCC"
        buf     = bytearray(garbage + frame)
        result  = extract_frames_from_buffer(buf)
        assert len(result) == 1
        assert result[0] == frame

    def test_bad_crc_discarded(self):
        frame      = bytearray(self._frame())
        frame[-1] ^= 0xFF              # flip the CRC byte → bad
        buf        = bytearray(frame)
        result     = extract_frames_from_buffer(buf)
        assert result == []


# ---------------------------------------------------------------------------
# Frame parsing
# ---------------------------------------------------------------------------

class TestParseFrame:
    DEST = b"\x01\x02\x03\x04"
    SRC  = b"\x0a\x0b\x0c\x0d"
    REG  = bytes.fromhex("010203040b0d010400")

    def test_parsed_fields(self):
        payload = b"\xAA\xBB"
        frame   = build_frame(self.DEST, self.SRC, ord("r"), self.REG, payload)
        f       = parse_frame(frame)

        assert f["dest"]    == self.DEST
        assert f["src"]     == self.SRC
        assert f["cmd"]     == "r"
        assert f["reg"]     == self.REG
        assert f["payload"] == payload
        assert f["crc"]     == frame[-1]
        assert f["size"]    == len(frame)

    def test_non_printable_cmd_formatted(self):
        frame = build_frame(self.DEST, self.SRC, 0x01, self.REG, b"\x00")
        f     = parse_frame(frame)
        assert f["cmd"] == "\\x01"


# ---------------------------------------------------------------------------
# Payload decoding
# ---------------------------------------------------------------------------

KNOWN_REG = "010203040b0d010400"
TEMPS     = [-5.2, 45.0, 40.1, 22.4, 68.3, 35.6, 12.0, 18.7]
FIELD_NAMES = [
    "TE0_Outdoor_temp",
    "TE1_Flow_water",
    "TE2_Return_water",
    "TE3_Indoor_temp",
    "TE4_Hot_gas_temp",
    "TE5_Exchanger_out",
    "TE6_Evaporator_in",
    "TE7_Exhaust_air",
]


class TestDecodeKnown:
    def test_all_temperature_fields_decoded(self):
        payload = make_temp_payload(TEMPS)
        result  = decode_known(KNOWN_REG, payload)

        assert set(result.keys()) == set(FIELD_NAMES)
        for name, expected in zip(FIELD_NAMES, TEMPS):
            assert result[name] == pytest.approx(expected, abs=0.05), name

    def test_negative_temperatures(self):
        temps   = [-15.0, -0.5, -3.3, -22.0, 0.0, 0.0, 0.0, 0.0]
        payload = make_temp_payload(temps)
        result  = decode_known(KNOWN_REG, payload)

        assert result["TE0_Outdoor_temp"] == pytest.approx(-15.0, abs=0.05)
        assert result["TE1_Flow_water"]   == pytest.approx(-0.5,  abs=0.05)
        assert result["TE3_Indoor_temp"]  == pytest.approx(-22.0, abs=0.05)

    def test_wrong_payload_length_returns_empty(self):
        payload = make_temp_payload(TEMPS)[:100]   # too short
        assert decode_known(KNOWN_REG, payload) == {}

    def test_unknown_register_returns_empty(self):
        payload = make_temp_payload(TEMPS)
        assert decode_known("deadbeef00000000ff", payload) == {}

    def test_zero_temps(self):
        payload = make_temp_payload([0.0] * 8)
        result  = decode_known(KNOWN_REG, payload)
        for name in FIELD_NAMES:
            assert result[name] == pytest.approx(0.0, abs=0.05)


# ---------------------------------------------------------------------------
# Integer helpers
# ---------------------------------------------------------------------------

class TestIntHelpers:
    def test_s16le_positive(self):
        data = struct.pack("<h", 1234)
        assert s16le(data, 0) == 1234

    def test_s16le_negative(self):
        data = struct.pack("<h", -500)
        assert s16le(data, 0) == -500

    def test_u16le(self):
        data = struct.pack("<H", 60000)
        assert u16le(data, 0) == 60000

    def test_s16le_offset(self):
        data = b"\x00\x00" + struct.pack("<h", -42)
        assert s16le(data, 2) == -42
