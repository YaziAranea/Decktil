"""Read the current Wayland CLIPBOARD selection once, without touching PRIMARY or history."""
import array
import os
from pathlib import Path
import select
import socket
import struct
import time

WORD = struct.Struct("=I")
PAIR = struct.Struct("=II")
MANAGERS = ("ext_data_control_manager_v1", "zwlr_data_control_manager_v1")
TEXT_TYPES = ("text/plain;charset=utf-8", "utf8_string", "text/plain")
# Bound an unresponsive clipboard owner and reject oversized offers in full.
MAX_BYTES = 4 * 1024 * 1024


def _string(data):
    size = len(data) + 1
    return WORD.pack(size) + data + bytes(1 + (-size % 4))


def _request(obj, opcode, payload):
    return PAIR.pack(obj, (len(payload) + 8) << 16 | opcode) + payload


def _read(stream, size, deadline):
    result = bytearray()
    while len(result) < size:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        stream.settimeout(remaining)
        block = stream.recv(size - len(result))
        if not block:
            raise ConnectionError("Wayland connection closed")
        result.extend(block)
    return result


def _events(stream, callback, deadline):
    stream.sendall(_request(1, 0, WORD.pack(callback)))  # wl_display.sync
    while True:
        obj, header = PAIR.unpack(_read(stream, 8, deadline))
        size, op = header >> 16, header & 0xffff
        if size < 8 or size % 4:
            raise ValueError("Malformed Wayland event")
        body = _read(stream, size - 8, deadline)
        if obj == 1 and op == 0:
            raise ConnectionError("Wayland request rejected")
        if obj == callback and op == 0:
            return
        yield obj, op, body


def _selection(stream, deadline):
    stream.sendall(_request(1, 1, WORD.pack(2)))  # wl_display.get_registry
    globals_ = {}
    for obj, op, body in _events(stream, 3, deadline):
        if obj == 2 and op == 0:  # wl_registry.global
            name, length = PAIR.unpack_from(body)
            interface = bytes(body[8:8 + length - 1]).decode("ascii")
            globals_.setdefault(interface, name)
    manager = next((name for name in MANAGERS if name in globals_), None)
    if not manager or "wl_seat" not in globals_:
        return None
    for interface, obj in (("wl_seat", 4), (manager, 5)):
        payload = WORD.pack(globals_[interface]) + _string(interface.encode()) + PAIR.pack(1, obj)
        stream.sendall(_request(2, 0, payload))  # wl_registry.bind
    stream.sendall(_request(5, 1, PAIR.pack(6, 4)))  # manager.get_data_device
    offers, selection = {}, None
    for obj, op, body in _events(stream, 7, deadline):
        if obj == 6 and op == 0:  # device.data_offer
            offers[WORD.unpack(body)[0]] = {}
        elif obj == 6 and op == 1:  # device.selection; primary_selection is deliberately ignored
            selection = WORD.unpack(body)[0]
        elif obj in offers and op == 0:
            length = WORD.unpack_from(body)[0]
            mime = bytes(body[4:4 + length - 1])
            normalized = mime.decode("ascii", errors="replace").lower().replace(" ", "")
            offers[obj][normalized] = mime
    mimes = offers.get(selection, {})
    return next(((selection, mimes[key]) for key in TEXT_TYPES if key in mimes), None)


def _receive(stream, offer, deadline):
    obj, mime = offer
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb", buffering=0) as pipe:
        try:
            stream.sendmsg([_request(obj, 0, _string(mime))],
                           [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", [writer]))])
        finally:
            os.close(writer)
        result = bytearray()
        while len(result) <= MAX_BYTES:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([pipe], [], [], remaining)[0]:
                raise TimeoutError
            block = pipe.read(65536)
            if not block:
                if 0 in result:
                    raise ValueError("Clipboard contains an embedded NUL")
                return result.decode("utf-8")
            result.extend(block)
        raise ValueError("Clipboard offer too large")


def current_text():
    """Receive text from an explicit clipboard offer or return empty on failure."""
    try:
        runtime = os.environ["XDG_RUNTIME_DIR"]
        display = os.environ.get("WAYLAND_DISPLAY") or "wayland-0"
        deadline = time.monotonic() + 2
        for _ in range(2):
            with socket.socket(socket.AF_UNIX) as stream:
                stream.settimeout(max(0, deadline - time.monotonic()))
                stream.connect(os.fspath(Path(runtime) / display))
                offer = _selection(stream, deadline)
                if not offer:
                    return ""
                text = _receive(stream, offer, deadline)
                if text:
                    return text
            # A replaced Qt data source can close its pipe before KWin has
            # announced the replacement. Query the current selection once more.
    except (OSError, ValueError, KeyError, struct.error):
        pass
    return ""
