"""Minimal, dependency free protobuf wire-format reader.

Only what is needed to read values out of the opaque base64 "params" blobs
YouTube embeds in its responses. Everything here is defensive: malformed input
returns None instead of raising.
"""
import base64
from urllib.parse import unquote

WIRE_VARINT = 0
WIRE_FIXED64 = 1
WIRE_LENGTH_DELIMITED = 2
WIRE_FIXED32 = 5


def _read_varint(data, pos):
    result = 0
    shift = 0
    while True:
        if pos >= len(data) or shift > 63:
            raise ValueError("truncated or oversized varint")
        byte = data[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return result, pos


def decode_message(data):
    """Decode one protobuf message into {field_number: [values]}.

    Varints and fixed-width values are returned as ints, length-delimited
    values as bytes. Returns None if the data is not a valid message.
    """
    if not isinstance(data, (bytes, bytearray)):
        return None
    fields = {}
    pos = 0
    try:
        while pos < len(data):
            key, pos = _read_varint(data, pos)
            field, wire_type = key >> 3, key & 7
            if field == 0:
                return None
            if wire_type == WIRE_VARINT:
                value, pos = _read_varint(data, pos)
            elif wire_type == WIRE_FIXED64:
                if pos + 8 > len(data):
                    return None
                value = int.from_bytes(data[pos:pos + 8], "little")
                pos += 8
            elif wire_type == WIRE_FIXED32:
                if pos + 4 > len(data):
                    return None
                value = int.from_bytes(data[pos:pos + 4], "little")
                pos += 4
            elif wire_type == WIRE_LENGTH_DELIMITED:
                length, pos = _read_varint(data, pos)
                if pos + length > len(data):
                    return None
                value = bytes(data[pos:pos + length])
                pos += length
            else:
                return None
            fields.setdefault(field, []).append(value)
    except ValueError:
        return None
    return fields


def b64_to_bytes(value):
    """Decode a (possibly URL-quoted) urlsafe or standard base64 string."""
    if isinstance(value, (bytes, bytearray)):
        try:
            value = bytes(value).decode("ascii")
        except UnicodeDecodeError:
            return None
    if not isinstance(value, str):
        return None
    value = unquote(unquote(value)).strip()
    value = value.replace("+", "-").replace("/", "_")
    value += "=" * (-len(value) % 4)
    try:
        return base64.urlsafe_b64decode(value)
    except (ValueError, TypeError):
        return None


def get_path(data, path):
    """Follow a list of steps through nested messages.

    `data` is bytes of a message. Each step is either a field number (the first
    occurrence of that field is used, and it must be a nested message unless it
    is the last step) or the string "b64", meaning the current bytes are a
    base64 string holding another message. Returns the final value or None.
    """
    current = data
    for step in path:
        if step == "b64":
            current = b64_to_bytes(current)
            if current is None:
                return None
            continue
        message = decode_message(current)
        if not message or step not in message:
            return None
        current = message[step][0]
    return current
