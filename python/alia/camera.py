# SPDX-License-Identifier: MIT
# Copyright (c) 2026 NU Hachimi (Alia Pad cart SDK)
"""The camera for carts (protocol v2: include/alia/camera_proto.h, the devkit's docs/camera.md; the C
API is include/alia/camera.h, same rules).

    cam = Camera()                       # connect (inside a cart, or SOCKET)
    cam.open(1280, 720, full_fov=True)   # the size you draw at; cam.mode says what you got
    while running:
        cam.poll()                       # non-blocking: reads what arrived (call once a frame)
        f = cam.next()                   # the newest frame (older ones go back), or None
        if f: draw(f.buffer_fd, cam.mode, f.params); ...; cam.release(f)   # after its GPU fence
    cam.photo(7)  ...  cam.photos -> {7: jpeg bytes}   (or cam.errors)

Frames are 8-bit Bayer in buffers imported once each (R8, cam.mode.stride; or mmap them). Colour:
the reference GLSL (camera/alia_camera.glsl). No thread: poll() in the game loop, or select() on
cam.fileno(). `pending` is True while the user is being asked; `paused` while a photo is taken
(a new mode and buffers come before frames resume).
"""
from __future__ import annotations

import array
import mmap
import os
import socket
import struct
from dataclasses import dataclass, field

VERSION = 2
SOCKET = "/run/alia-camera/frames.sock"
SANDBOX_SOCKET = "/run/alia/camera.sock"
MAX_HELD = 2

HELLO, OPEN, RELEASE, CLOSE, PHOTO = 1, 2, 3, 4, 5
SERVER_HELLO, MODE, BUFFER, FRAME, PARAMS, PENDING, PAUSED, RESUMED, PHOTO_DONE, ERROR = range(16, 26)
ERRORS = {1: "denied", 2: "revoked", 3: "busy", 4: "unavailable", 5: "suspended", 6: "bad request", 7: "failed"}

# the C structs, field for field (little-endian, sizes asserted in proto.h)
_MODE = struct.Struct("<5I I Q 3I 4s 2I 9f I")
_BUFFER = struct.Struct("<3I")
_FRAME = struct.Struct("<4I Q I 4f I")
_PARAMS_HEAD = struct.Struct("<2I 9f")
_ERROR = struct.Struct("<3I 116s")
_PHOTO_DONE = struct.Struct("<3I")
assert (_MODE.size, _BUFFER.size, _FRAME.size, _ERROR.size) == (96, 12, 48, 128)
_PARAMS_SIZE = _PARAMS_HEAD.size + 12 * 16 * 3 * 4 + 1024 * 4
assert _PARAMS_SIZE == 6444


@dataclass
class Mode:
    width: int
    height: int
    stride: int
    offset: int
    modifier: int
    fps: int
    nbuf: int
    turn: int
    order: str
    black_level: int
    line_time_ns: int
    intrinsics: tuple  # fx, fy, cx, cy, k1, k2, p1, p2, k3 (raw pixels, before turn)
    intrinsics_measured: bool


@dataclass
class Params:
    id: int
    ccm: tuple                    # 9, row-major
    shading: array.array          # 12 x 16 x 3 floats: red gain, luminance gain, blue gain
    tone: array.array             # 1024 floats


@dataclass
class Frame:
    index: int
    sequence: int
    timestamp_ns: int
    exposure_us: int
    gain: float
    wb_red: float
    wb_blue: float
    colour_temperature: float
    params: Params
    buffer_fd: int


class CameraError(Exception):
    def __init__(self, code: int, message: str, request: int = 0):
        super().__init__(f"{ERRORS.get(code, code)}: {message}")
        self.code, self.message, self.request = code, message, request


@dataclass
class Camera:
    path: str | None = None
    mode: Mode | None = None
    buffers: list = field(default_factory=list)      # index -> fd
    params: dict = field(default_factory=dict)       # id -> Params (the newest few)
    pending: bool = False
    paused: bool = False
    photos: dict = field(default_factory=dict)       # request -> JPEG bytes
    errors: list = field(default_factory=list)       # CameraError (not fatal: a photo's)
    server_version: int = 0

    def __post_init__(self):
        path = self.path or (SANDBOX_SOCKET if os.path.exists(SANDBOX_SOCKET) else SOCKET)
        self._s = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self._s.connect(path)
        self._s.setblocking(False)
        self._frames: list[Frame] = []
        self._held: set[int] = set()
        self._send(struct.pack("<2I", HELLO, VERSION))

    def fileno(self) -> int:
        return self._s.fileno()

    def _send(self, b: bytes):
        self._s.send(b)

    def open(self, width: int, height: int, full_fov: bool = True):
        self._send(struct.pack("<4I", OPEN, width, height, int(full_fov)))

    def photo(self, request: int):
        """A JPEG of what the stream shows (its field of view, upright): cam.photos[request]."""
        self._send(struct.pack("<2I", PHOTO, request))

    def release(self, f: Frame):
        if f.index in self._held:
            self._held.discard(f.index)
            self._send(struct.pack("<2I", RELEASE, f.index))

    def next(self) -> Frame | None:
        """The newest frame received; the older unclaimed ones go back to the camera."""
        if not self._frames:
            return None
        *old, newest = self._frames
        for f in old:
            self.release(f)
        self._frames = []
        return newest

    def close(self):
        try:
            self._send(struct.pack("<I", CLOSE))
        except OSError:
            pass
        self._s.close()
        for fd in self.buffers:
            if fd >= 0:
                os.close(fd)
        self.buffers = []

    def poll(self, timeout: float | None = 0) -> bool:
        """Read what has arrived (waiting up to timeout s for the first message; None: forever).
        False once the server hung up. Raises CameraError on a fatal error."""
        self._s.settimeout(timeout)
        first = True
        while True:
            try:
                data, fds, _, _ = socket.recv_fds(self._s, 8192, 1)
            except (BlockingIOError, TimeoutError, socket.timeout):
                return True
            finally:
                if first:
                    self._s.setblocking(False)
                    first = False
            if not data:
                return False
            self._handle(data, fds[0] if fds else -1)

    def _handle(self, d: bytes, fd: int):
        t = struct.unpack_from("<I", d)[0]
        if t == SERVER_HELLO:
            self.server_version = struct.unpack_from("<2I", d)[1]
        elif t == MODE:
            v = _MODE.unpack_from(d)
            for b in self.buffers:
                if b >= 0:
                    os.close(b)
            self._frames, self._held = [], set()
            self.mode = Mode(v[1], v[2], v[3], v[4], v[6], v[7], v[8], v[9], v[10].decode(), v[11], v[12],
                             tuple(v[13:22]), bool(v[22]))
            self.buffers = [-1] * self.mode.nbuf
            self.pending = False
        elif t == BUFFER:
            _, i, _size = _BUFFER.unpack_from(d)
            if 0 <= i < len(self.buffers):
                self.buffers[i], fd = fd, -1
        elif t == PARAMS:
            v = _PARAMS_HEAD.unpack_from(d)
            o = _PARAMS_HEAD.size
            shading = array.array("f", d[o:o + 12 * 16 * 3 * 4])
            tone = array.array("f", d[o + 12 * 16 * 3 * 4:_PARAMS_SIZE])
            self.params[v[1]] = Params(v[1], tuple(v[2:11]), shading, tone)
            for k in sorted(self.params)[:-4]:   # frames name the newest ones only
                del self.params[k]
        elif t == FRAME:
            v = _FRAME.unpack_from(d)
            idx = v[1]
            self._held.add(idx)
            self._frames.append(Frame(idx, v[2], v[4], v[5], v[6], v[7], v[8], v[9], self.params.get(v[3]),
                                      self.buffers[idx] if idx < len(self.buffers) else -1))
        elif t == PENDING:
            self.pending = True
        elif t == PAUSED:
            self.paused = True
        elif t == RESUMED:
            self.paused = False
        elif t == PHOTO_DONE:
            _, req, size = _PHOTO_DONE.unpack_from(d)
            if fd >= 0:
                with mmap.mmap(fd, size, prot=mmap.PROT_READ) as m:
                    self.photos[req] = bytes(m)
        elif t == ERROR:
            _, code, req, msg = _ERROR.unpack_from(d)
            e = CameraError(code, msg.split(b"\0")[0].decode(errors="replace"), req)
            if req:
                self.errors.append(e)
            else:
                raise e
        if fd >= 0:
            os.close(fd)
