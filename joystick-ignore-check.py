#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Ryan Musante
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""joystick-ignore-check 1.11.1 (2026-12-12).

Identify joystick nodes that may belong to a keyboard or mouse. Check stored
Steam settings or inspect winebus evidence in a PROTON_LOG=+hid log. A trace
cannot establish what a game used. No settings are changed. The optional
host SDL2 probe initializes joystick support. Use --no-probe to skip it.

Exit codes
  0  PASS, NONE, a generated hint or a dry run
  1  FAIL, INCONCLUSIVE or no usable hint
  2  invalid arguments
  3  udev or device identity error
  4  Steam configuration or account error
  5  missing, unreadable, changing, ambiguous or mismatched Proton log
130  interrupted
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import io
import json
import math
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import accumulate, takewhile
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn, TextIO

if TYPE_CHECKING:
    from collections.abc import Iterable

VERSION = "1.11.1"
HINT_VAR = "SDL_GAMECONTROLLER_IGNORE_DEVICES"
EXCEPT_VAR = "SDL_GAMECONTROLLER_IGNORE_DEVICES_EXCEPT"  # allow-list; wins over HINT_VAR
# proton-cachyos check_environment() order; a later variable overrides an earlier one
CACHYOS_MODE_VARS = (
    ("PROTON_ENABLE_WAYLAND", "wayland"),
    ("PROTON_USE_WAYLAND", "wayland"),
    ("PROTON_PREFER_SDL", "sdlinput"),
    ("PROTON_USE_SDL", "sdlinput"),
)
DEFAULT_APPID = "310510"  # Deathtrap (NeocoreGames)
DEFAULT_VENDORS = "3434,362d"  # Keychron, Lemokey
DEFAULT_TIMEOUT = 20.0
MAX_TIMEOUT = 86400.0  # subprocess's selector poll() overflows past 2**31 ms (~24.8 days)
EXIT_OK = 0
EXIT_FAIL = 1
EXIT_USAGE = 2
EXIT_UDEV = 3
EXIT_STEAM = 4
EXIT_NOLOG = 5
EXIT_SIGINT = 130
CELL_MAX = 64
STDERR_TAIL = 200
ACCOUNT_MASK = 0xFFFFFFFF  # SteamID64 -> userdata/<account id>
# Public universe, individual account, default desktop instance (CSteamID).
STEAM_USER_BASE = (1 << 56) | (1 << 52) | (1 << 32)
PRODUCT_FIELDS = 4  # input PRODUCT uses bus/vendor/product/version
MAX_VDF_DEPTH = 128
MAX_APPID = 0xFFFFFFFF  # AppId_t is a uint32; 0 is k_uAppIdInvalid
STEAM_VIRTUAL_PAD = (0x28DE, 0x11FF)
# winebus creates these for Wine's own mouse and keyboard, not for a host device
WINE_INPUT = {(0x845E, 0x0001): "wine-mouse", (0x845E, 0x0002): "wine-keyboard"}
VIRTUAL_TEXT = "detected steam input virtual controller"
SESSION_MARK = "=" * 22  # Brackets the header and CachyOS environment section.
# The misspelling is part of Proton 9's Wine source.
SDL_DEFER = "deffering steam input virtual controller to a different backend"
NAME_RE = re.compile(r"keychron|lemokey|keyboard|mouse|numpad|keypad", re.IGNORECASE)
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
# every control character becomes an escape: a value cannot split a line or drive the terminal
CONTROL_ESCAPES = {chr(c): f"\\x{c:02x}" for c in (*range(0x20), *range(0x7F, 0xA0))} | {
    "\n": "\\n",
    "\r": "\\r",
    "\t": "\\t",
}
SHOW_ESCAPES = str.maketrans(CONTROL_ESCAPES)  # the report; diagnostics also escape \ and "
LOG_ESCAPES = str.maketrans(CONTROL_ESCAPES | {"\\": "\\\\", '"': '\\"'})
BOX_GLYPHS = "╔╤╗╟┼╢╚╧╝║│═─…"
BOX_ASCII = str.maketrans(BOX_GLYPHS, "+++++++++||=-~")
HIDDEN_CATEGORIES = ("Cf", "Zl", "Zp", "Cs")  # bidi overrides, zero-width marks, U+2028/U+2029
VDF_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "v": "\v", "b": "\b", "f": "\f", "a": "\a"}
BUS_NAMES = {3: "usb", 5: "bluetooth", 6: "virtual", 24: "i2c", 25: "host"}
STEAM_ROOTS = (
    "~/.local/share/Steam",
    "~/.steam/steam",
    "~/.steam/root",
    "~/.steam/debian-installation",
    "~/.local/share/steam",
    "~/.var/app/com.valvesoftware.Steam/.local/share/steam",
    "~/.var/app/com.valvesoftware.Steam/data/steam",
    "~/.var/app/com.valvesoftware.Steam/.local/share/Steam",
    "~/.var/app/com.valvesoftware.Steam/data/Steam",
)
FLATPAK_HOME = "~/.var/app/com.valvesoftware.Steam"  # Flatpak --persist=. home
VDF_TOKEN = re.compile(r'\s+|//[^\n]*|"((?:\\.|[^"\\])*)"|(\{)|(\})|([^\s{}"]+)')
PAIR_RE = re.compile(r"0x([0-9a-fA-F]{4})/0x([0-9a-fA-F]{4})")
HEX16_RE = re.compile(r"[0-9a-fA-F]{1,4}")
EVENT_RE = re.compile(r"/dev/input/(event[0-9]+)")
INPUT_RE = re.compile(r"input[0-9]+")
STEAM_PATH = ("software", "valve", "steam")
LOCAL = ("userlocalconfigstore",)
INSTALL = ("installconfigstore",)
BLACKLIST_PAIR_RE = re.compile(r"\s*([0-9a-f]{1,4})/([0-9a-f]{1,4})\s*", re.IGNORECASE)
# Linux controller.txt puts "type: vvvv pppp" on the line after "Local Device Found"
SEEN_RE = re.compile(
    r"Local Device Found[^\n]*?(?:\n[^\n]*?)?\btype:\s*([0-9a-f]{1,4})[ \t]+([0-9a-f]{1,4})\b",
    re.IGNORECASE,
)
PROBE_DEV_RE = re.compile(r"^DEV ([0-9a-f]{4}) ([0-9a-f]{4}) (.*)$")
TRACE_RE = re.compile(
    r"^(?:(?: {0,2}[0-9]+\.[0-9]{3}(?:[0-9]{3})?:)?(?:[0-9a-fA-F]{4,8}:){1,2})?"
    r"trace:hid:(\w+)[ \t]+(.*)"
)
DESC_RE = re.compile(
    r"\{vid ([0-9a-f]{4}), pid ([0-9a-f]{4}), version [0-9a-f]{4}, "
    r"input -?[0-9]+, uid [0-9a-f]{8}, is_gamepad [01]"
    r"(?:, is_hidraw [01], bus_type [0-9]+)?\}",
    re.IGNORECASE,
)
SDL_ADD_RE = re.compile(r"(?:controller|joystick) id -?\d+\b")
CREATED_RE = re.compile(
    r"creating (?:non-)?hidraw device ([0-9a-f]{4}):([0-9a-f]{4}) with usages "
    r"([0-9a-f]{4}):([0-9a-f]{4})\b",
    re.IGNORECASE,
)
EVDEV_RE = re.compile(r'(?:evdev|hidraw) "[^"]+": (.*)')
GAME_ID_RE = re.compile(r"SteamGameId:\s*([0-9]{1,20})")
PROTON_VER_RE = re.compile(r"^Proton:[ \t]*(.*)$")
OPTIONS_RE = re.compile(r"^Options: (.*)$")
OPTION_NAME_RE = re.compile(r"'([^']+)'")  # names inside the logged set repr
WINEDEBUG_RE = re.compile(r"^Effective WINEDEBUG: (.*)$")
HID_CHANNEL_RE = re.compile(r"(?:^|,)\s*(?:trace)?\+(?:hid|all)\s*(?:,|$)")
CACHY_TOOL_RE = re.compile(r"proton-cachyos(?:-slr|-native)?")
VALVE_TOOL_RE = re.compile(r"proton_(?:[0-9]+(?:_[0-9]+)?|experimental|hotfix)")
PROBE = r"""
import ctypes, sys
sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
SDL_INIT_JOYSTICK_AND_GAMECONTROLLER = 0x2200
lib = "libSDL2-2.0.so.0"
try:
    sdl = ctypes.CDLL(lib)
except OSError:
    print("NOLIB"); sys.exit(0)
sdl.SDL_Init.argtypes = [ctypes.c_uint32]; sdl.SDL_Init.restype = ctypes.c_int
sdl.SDL_Quit.argtypes = []; sdl.SDL_Quit.restype = None
sdl.SDL_NumJoysticks.argtypes = []; sdl.SDL_NumJoysticks.restype = ctypes.c_int
sdl.SDL_JoystickNameForIndex.argtypes = [ctypes.c_int]
sdl.SDL_JoystickNameForIndex.restype = ctypes.c_char_p
sdl.SDL_JoystickGetDeviceVendor.argtypes = [ctypes.c_int]
sdl.SDL_JoystickGetDeviceVendor.restype = ctypes.c_uint16
sdl.SDL_JoystickGetDeviceProduct.argtypes = [ctypes.c_int]
sdl.SDL_JoystickGetDeviceProduct.restype = ctypes.c_uint16
if sdl.SDL_Init(SDL_INIT_JOYSTICK_AND_GAMECONTROLLER) != 0:
    print("INITFAIL"); sys.exit(0)
lock = getattr(sdl, "SDL_LockJoysticks", None)
unlock = getattr(sdl, "SDL_UnlockJoysticks", None)
can_lock = lock is not None and unlock is not None
if can_lock:
    lock.argtypes = unlock.argtypes = []
    lock.restype = unlock.restype = None
    lock()
try:
    count = sdl.SDL_NumJoysticks()
    if count < 0:
        print("ENUMFAIL")
        sys.exit(0)
    print("LIB", lib)
    for i in range(count):
        name = (sdl.SDL_JoystickNameForIndex(i) or b"?").decode(errors="replace")
        name = name.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")
        print("DEV", f"{sdl.SDL_JoystickGetDeviceVendor(i):04x}",
              f"{sdl.SDL_JoystickGetDeviceProduct(i):04x}", name)
finally:
    if can_lock:
        unlock()
    sdl.SDL_Quit()
print("END", count)
"""

Pair = tuple[int, int]
Row = list[str]


class CheckError(Exception):
    """A fatal condition with the exit code the caller should use."""

    def __init__(self, code: int, **kv: object) -> None:
        """Store the exit code and the key=value diagnostics to log."""
        super().__init__(code)
        self.code = code
        self.kv = kv


class UsageParser(argparse.ArgumentParser):
    """argparse whose usage errors exit with EXIT_USAGE, the code the docs name."""

    def error(self, message: str) -> NoReturn:
        """Print the usage line and the error, then exit EXIT_USAGE."""
        if sys.stderr is not None:  # print_usage(None) would write to stdout
            self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"{self.prog}: error: {shown(message)}\n")


@dataclass
class Dev:
    """One joystick-class evdev node and a candidate vendor/product identity."""

    node: str
    vid: int
    pid: int
    bus: str
    name: str
    flagged: bool
    source: str = "unknown"

    @property
    def pair(self) -> Pair:
        """Return the (vendor, product) pair."""
        return (self.vid, self.pid)


@dataclass
class SteamInfo:
    """What the Steam config files say about the target AppID."""

    root: Path
    account: str = "none"
    account_how: str = "none"
    accounts: int = 0
    launch: str = ""
    steam_input_cfg: str | None = None
    nodes_seen: int = 0
    blacklist: set[Pair] | None = None
    seen: set[Pair] = field(default_factory=set)
    steam_running: bool = False
    compat_tool: str = ""
    compat_how: str = "none"


@dataclass
class ProtonTrace:
    """What winebus logged about HID devices during one PROTON_LOG=+hid run."""

    path: Path
    proton: str = ""
    mtime: str = ""
    sessions: int = 0
    options: str = ""
    winedebug: str = ""
    hid_lines: int = 0
    ignored: set[Pair] = field(default_factory=set)
    exposed: dict[Pair, str] = field(default_factory=dict)
    virtual: bool = False
    virtual_ignored: bool = False
    game_id: str = ""
    candidates: set[Pair] = field(default_factory=set)
    created: set[Pair] = field(default_factory=set)
    header_complete: bool = False
    incomplete_events: bool = False

    @property
    def identified(self) -> bool:
        """Require a full header around the selected game's ID and build."""
        return self.header_complete and bool(self.proton and self.game_id)


@dataclass
class Report:
    """Everything the renderers need, gathered by main()."""

    appid: str
    mode: str
    devs: list[Dev]
    info: SteamInfo | None = None
    trace: ProtonTrace | None = None
    rows: list[Row] = field(default_factory=list)
    hint: str = ""
    result: str = "NONE"


def silence(stream: TextIO) -> None:
    """Point the stream's descriptor at /dev/null, so later writes and the exit flush succeed."""
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, stream.fileno())
    os.close(devnull)


def unhide(text: str) -> str:
    r"""Escape formatting and separator characters (U+202E, U+200B, U+2028, ...) as \u escapes."""
    return "".join(
        ch.encode("unicode_escape").decode("ascii")
        if ch > "\x7f" and unicodedata.category(ch) in HIDDEN_CATEGORIES
        else ch
        for ch in text
    )


def log(**kv: object) -> None:
    """Write one key=value line to stderr; escapes keep multi-line values on one line."""
    parts = []
    for key, val in kv.items():
        text = unhide(str(val).translate(LOG_ESCAPES))
        if not text or any(ch.isspace() for ch in text):
            text = f'"{text}"'
        parts.append(f"{key}={text}")
    if sys.stderr is None:  # fd 2 closed at start; print(file=None) would use stdout
        return
    try:
        print(" ".join(parts), file=sys.stderr)  # noqa: T201
    except OSError:  # a closed pipe or a full disk: drop diagnostics, keep the verdict
        silence(sys.stderr)


def dbg(*, enabled: bool, **kv: object) -> None:
    """Log a debug=... line when --debug is on."""
    if enabled:
        log(debug=next(iter(kv)), **kv)


def fmt_pair(vidpid: Pair) -> str:
    """Format a pair the way Proton's winebus needle expects: 0x%04x/0x%04x."""
    return f"0x{vidpid[0]:04x}/0x{vidpid[1]:04x}"


def fmt_pairs(pairs: set[Pair] | None) -> str:
    """Comma-join sorted pairs, or 'none'."""
    return ",".join(map(fmt_pair, sorted(pairs))) if pairs else "none"


def hex16(text: str | None) -> int | None:
    """Parse one 16-bit hex id of 1-4 digits; None for anything else (sign, 0x, _, overflow)."""
    value = (text or "").strip()
    return int(value, 16) if HEX16_RE.fullmatch(value) else None


def read_bytes(path: Path) -> bytes:
    """Read a regular input file. Reject FIFOs and device nodes before opening them."""
    if not is_file(path):
        raise OSError(errno.EINVAL, "expected a readable regular file", str(path))
    return path.read_bytes()


def run_command(
    argv: list[str], timeout: float, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run argv without a shell, stdin closed, output captured as UTF-8, bounded by timeout."""
    run = subprocess.run(  # noqa: S603
        argv,
        capture_output=True,
        check=False,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        env=env,
    )
    # Text mode would turn a bare CR in a device name into a new property.
    return subprocess.CompletedProcess(
        run.args,
        run.returncode,
        run.stdout.decode(errors="replace"),
        run.stderr.decode(errors="replace"),
    )


def udev_db(source: Path | None, timeout: float) -> str:
    """Return the udev database text from a saved dump or from udevadm."""
    if source is not None:
        try:
            return read_bytes(source).decode(errors="replace")
        except OSError as exc:
            raise CheckError(
                EXIT_UDEV, error="cannot read udev db", path=source, reason=exc.strerror
            ) from exc
    udevadm = shutil.which("udevadm")
    if udevadm is None:
        raise CheckError(EXIT_UDEV, error="udevadm not found")
    # P: lines are color-wrapped when SYSTEMD_COLORS forces color into a pipe
    env = {**os.environ, "SYSTEMD_COLORS": "0"}
    try:
        run = run_command([udevadm, "info", "--export-db"], timeout, env)
    except subprocess.TimeoutExpired as exc:
        raise CheckError(EXIT_UDEV, error="udevadm timed out", timeout=timeout) from exc
    except OSError as exc:
        raise CheckError(
            EXIT_UDEV, error="cannot run udevadm", path=udevadm, reason=exc.strerror
        ) from exc
    if run.returncode != 0:
        raise CheckError(
            EXIT_UDEV,
            error="udevadm failed",
            rc=run.returncode,
            stderr=run.stderr.strip()[-STDERR_TAIL:],
        )
    return run.stdout


def parse_record(block: str) -> dict[str, str]:
    """Turn one udev export-db block into a dict of its E: properties plus P: path."""
    rec: dict[str, str] = {}
    for raw in block.split("\n"):  # newline only: U+2028 or FF in a name ends no line
        line = ANSI_RE.sub("", raw.rstrip("\r"))
        if line.startswith("E: ") and "=" in line:
            key, val = line.removeprefix("E: ").split("=", 1)
            if key in rec and key != "P" and rec[key] != val:
                raise CheckError(EXIT_UDEV, error="conflicting udev property", key=key)
            if key != "P":
                rec[key] = val
        elif line.startswith("P: "):
            if "P" in rec:
                raise CheckError(EXIT_UDEV, error="multiple device paths in udev record")
            rec["P"] = line.removeprefix("P: ")
    path = rec.get("P") or rec.get("DEVPATH", "")
    if path and (not path.startswith("/") or rec.get("DEVPATH", path) != path):
        raise CheckError(EXIT_UDEV, error="invalid or conflicting udev path", path=path)
    return rec


def event_parent(rec: dict[str, str], event: str) -> str:
    """Only use the matching inputN directory from an absolute /devices path."""
    raw = rec.get("P") or rec.get("DEVPATH", "")
    if not raw:
        return ""
    path = Path(raw)
    if (
        not raw.startswith("/devices/")
        or ".." in path.parts
        or path.name != event
        or not INPUT_RE.fullmatch(path.parent.name)
    ):
        raise CheckError(EXIT_UDEV, error="invalid event path in udev data", path=raw)
    return str(path.parent)


def attribute(sysfs: Path | None, parent: str, leaf: str) -> str:
    """Read only regular files below the resolved sysfs directory, including final links."""
    if sysfs is None or not parent:
        return ""
    try:
        root = sysfs.resolve(strict=True)
        path = (root / parent.lstrip("/") / leaf).resolve(strict=True)
        if path.is_relative_to(root):
            return read_bytes(path).decode(errors="replace").rstrip("\n")
    except (OSError, RuntimeError, ValueError):
        return ""
    return ""


def input_product(props: dict[str, str], rec: dict[str, str]) -> tuple[int, int, int, int] | None:
    """Validate bus/vendor/product/version on both input records before using either."""
    selected = None
    for entry in (props, rec):
        if "PRODUCT" not in entry:
            continue
        fields = entry["PRODUCT"].split("/")
        if len(fields) != PRODUCT_FIELDS or any(hex16(part) is None for part in fields):
            raise CheckError(EXIT_UDEV, error="malformed input PRODUCT", node=rec["DEVNAME"])
        bus, vid, pid, version = (int(part, 16) for part in fields)
        current = (bus, vid, pid, version)
        if selected is not None and selected != current:
            raise CheckError(EXIT_UDEV, error="conflicting input PRODUCT", node=rec["DEVNAME"])
        selected = current
    return selected


def device_ids(
    sysfs: Path | None,
    parent: str,
    props: dict[str, str],
    rec: dict[str, str],
) -> tuple[Pair, int | None, str]:
    """Require consistent input identities while allowing a receiver's USB IDs to differ."""
    product = input_product(props, rec)
    vid = hex16(attribute(sysfs, parent, "id/vendor"))
    pid = hex16(attribute(sysfs, parent, "id/product"))
    bus = hex16(attribute(sysfs, parent, "id/bustype"))
    if product:
        observed = (bus, vid, pid, hex16(attribute(sysfs, parent, "id/version")))
        if any(a is not None and a != b for a, b in zip(observed, product, strict=True)):
            raise CheckError(
                EXIT_UDEV, error="sysfs conflicts with input PRODUCT", node=rec["DEVNAME"]
            )
        if vid is None or pid is None:
            return (product[1], product[2]), product[0], "input PRODUCT"
        bus = product[0]
    if vid is not None and pid is not None:
        return (vid, pid), bus, "sysfs"
    vid, pid = hex16(rec.get("ID_VENDOR_ID")), hex16(rec.get("ID_MODEL_ID"))
    if vid is None or pid is None:
        raise CheckError(EXIT_UDEV, error="incomplete joystick IDs", node=rec["DEVNAME"])
    return (vid, pid), None, "udev"


def device_from_record(
    rec: dict[str, str],
    parents: dict[str, dict[str, str]],
    sysfs: Path | None,
    vendors: set[int],
    *,
    debug: bool,
) -> Dev | None:
    """Build a device from a joystick-class event and its input parent."""
    node = rec.get("DEVNAME", "")
    if rec.get("ID_INPUT_JOYSTICK") != "1":
        return None
    match = EVENT_RE.fullmatch(node)
    if not match:
        location = rec.get("P") or rec.get("DEVPATH", "")
        if node.startswith("/dev/input/event") or re.search(r"/event[0-9]+$", location):
            raise CheckError(EXIT_UDEV, error="invalid event node", node=node)
        return None
    parent = event_parent(rec, match[1])
    props = parents.get(parent, {})
    if props.get("SUBSYSTEM", "input") != "input":
        raise CheckError(EXIT_UDEV, error="invalid input parent subsystem", node=node)
    (vid, pid), bustype, source = device_ids(sysfs, parent, props, rec)
    bus = BUS_NAMES.get(bustype, rec.get("ID_BUS", f"bus{bustype:#x}" if bustype else "?"))
    name = (
        attribute(sysfs, parent, "name")
        or props.get("NAME", "").strip('"')
        or rec.get("NAME", "").strip('"')
        or rec.get("ID_MODEL", "?")
    )
    flagged = vid in vendors or bool(NAME_RE.search(name))
    dbg(enabled=debug, udev=node, ids=source, vid=f"{vid:04x}", pid=f"{pid:04x}", flagged=flagged)
    return Dev(node, vid, pid, bus, name, flagged, source)


def node_key(dev: Dev) -> list[tuple[int, str]]:
    """Natural sort key (event5 before event10): an ASCII digit run sorts by length, then text."""
    parts = re.split(r"([0-9]+)", dev.node)
    return [(len(part), part) if i % 2 else (0, part) for i, part in enumerate(parts)]


def input_parents(records: list[dict[str, str]]) -> dict[str, dict[str, str]]:
    """Validate all event nodes before filtering and index their input parents."""
    parents = {}
    nodes = set()
    for rec in records:
        path = rec.get("P") or rec.get("DEVPATH")
        if (not path and not rec.get("DEVNAME")) or rec.keys() == {"P"}:
            raise CheckError(EXIT_UDEV, error="invalid or truncated udev record")
        node = rec.get("DEVNAME", "")
        if EVENT_RE.fullmatch(node):
            if node in nodes:
                raise CheckError(EXIT_UDEV, error="duplicate event node", node=node)
            nodes.add(node)
            if rec.get("SUBSYSTEM", "input") != "input":
                raise CheckError(EXIT_UDEV, error="invalid event subsystem", node=node)
            if rec.get("ID_INPUT_JOYSTICK", "0") not in ("0", "1"):
                raise CheckError(EXIT_UDEV, error="invalid ID_INPUT_JOYSTICK", node=node)
        if path and INPUT_RE.fullmatch(Path(path).name):
            if path in parents:
                raise CheckError(EXIT_UDEV, error="duplicate input parent", path=path)
            parents[path] = rec
    return parents


def joystick_devices(text: str, sysfs: Path | None, vendors: set[int], *, debug: bool) -> list[Dev]:
    """Index input parents independently of record order. Preserve embedded carriage returns."""
    if "\0" in text:
        raise CheckError(EXIT_UDEV, error="NUL byte in udev data")
    blocks = re.split(r"\n(?:[ \t]*\n)+", text.replace("\r\n", "\n").removeprefix("\ufeff"))
    records = [parse_record(b) for b in blocks if b.strip()]
    if not records:
        raise CheckError(EXIT_UDEV, error="empty udev export")
    parents = input_parents(records)
    devs = [
        d for r in records if (d := device_from_record(r, parents, sysfs, vendors, debug=debug))
    ]
    return sorted(devs, key=node_key)


def user_path(text: str) -> Path:
    """Expand ~ without raising when HOME is unset and the uid has no passwd entry."""
    return Path(os.path.expanduser(text))  # noqa: PTH111


def mtime_or_zero(path: Path) -> int:
    """Nanosecond modification time or zero if metadata is unavailable."""
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def is_dir(path: Path) -> bool:
    """Path.is_dir that reads an unreadable parent as "no" on every supported Python."""
    try:
        return path.is_dir()
    except OSError:
        return False


def is_file(path: Path) -> bool:
    """Path.is_file that reads an unreadable parent as "no" on every supported Python."""
    try:
        return path.is_file()
    except OSError:
        return False


def find_steam_root(override: str | None, *, debug: bool) -> Path | None:
    """Find a single Steam installation, resolving aliases before checking ambiguity."""
    candidates: list[Path] = []
    for cand in [override] if override else list(STEAM_ROOTS):
        path = user_path(cand)
        found = is_dir(path / "userdata")
        dbg(enabled=debug, steam_root_candidate=path, userdata=found)
        if found:
            with contextlib.suppress(OSError, RuntimeError):
                root = path.resolve(strict=True)
                if root not in candidates:
                    candidates.append(root)
    if len(candidates) > 1:
        raise CheckError(
            EXIT_STEAM,
            error="multiple Steam roots, select --steam-root",
            roots=", ".join(map(str, candidates)),
        )
    return candidates[0] if candidates else None


def read_optional(path: Path) -> str | None:
    """File text, or None when it is missing or unreadable."""
    try:
        return read_bytes(path).decode(errors="replace")
    except OSError:
        return None


VdfPath = tuple[str, ...]


class Vdf(dict[VdfPath, dict[str, set[str]]]):
    """Keep duplicate blocks visible without rejecting unrelated client data."""

    def __init__(self) -> None:
        """Start with an unnamed document root."""
        super().__init__({(): {}})
        self.repeated: set[VdfPath] = set()

    def add_block(self, path: VdfPath) -> None:
        """Track repeated blocks even if their scalar keys do not overlap."""
        if path in self:
            self.repeated.add(path)
        self.setdefault(path, {})

    def check_path(self, path: VdfPath) -> None:
        """Reject repeated blocks and scalar ancestors along the path in use."""
        for depth, key in enumerate(path):
            if path[: depth + 1] in self.repeated or key in self.get(path[:depth], {}):
                raise CheckError(EXIT_STEAM, error="ambiguous Steam block", block="/".join(path))


def vdf_unescape(value: str) -> str:
    """Decode known escapes, preserving unknown ones literally."""
    escapes = {**VDF_ESCAPES, '"': '"', "\\": "\\"}
    return re.sub(r"\\(.)", lambda m: escapes.get(m[1], m[0]), value)


def parse_vdf(text: str, root: VdfPath) -> Vdf:
    """Parse the text KeyValues subset Steam uses. Keep case-folded paths and duplicates."""
    text = text.removeprefix("\ufeff")
    blocks = Vdf()
    stack: VdfPath = ()
    pending = None
    pos = 0
    while pos < len(text):
        match = VDF_TOKEN.match(text, pos)
        if match is None:
            raise CheckError(EXIT_STEAM, error="malformed KeyValues token", offset=pos)
        pos = match.end()
        quoted, opener, closer, bare = match.groups()
        if opener:
            if not pending or len(stack) >= MAX_VDF_DEPTH:
                raise CheckError(EXIT_STEAM, error="invalid KeyValues block", offset=pos)
            stack += (pending.lower(),)
            blocks.add_block(stack)
            pending = None
        elif closer:
            if not stack or pending is not None:
                raise CheckError(EXIT_STEAM, error="unexpected KeyValues closing brace", offset=pos)
            stack = stack[:-1]
        elif quoted is not None or bare is not None:
            token = vdf_unescape(quoted) if quoted is not None else bare
            if pending is None:
                pending = token
            else:
                blocks[stack].setdefault(pending.lower(), set()).add(token)
                pending = None
    if stack or pending is not None or root not in blocks or "\0" in text:
        raise CheckError(EXIT_STEAM, error="invalid or truncated KeyValues", expected=root[0])
    blocks.check_path(root)
    return blocks


def setting(data: Vdf, path: VdfPath, key: str) -> str | None:
    """Refuse conflicting values for the same setting instead of guessing their precedence."""
    data.check_path(path)
    values = data.get(path, {}).get(key.lower(), set())
    if len(values) > 1 or (*path, key.lower()) in data:
        raise CheckError(
            EXIT_STEAM, error="ambiguous Steam setting", setting="/".join((*path, key))
        )
    return next(iter(values), None)


def load_vdf(path: Path, root: VdfPath) -> Vdf:
    """Report missing, undecodable or malformed files with the exact path."""
    try:
        return parse_vdf(read_bytes(path).decode(), root)
    except (OSError, UnicodeError) as exc:
        raise CheckError(
            EXIT_STEAM, error="cannot read Steam settings", path=path, reason=str(exc)
        ) from exc
    except CheckError as exc:
        exc.kv["path"] = path
        raise


def optional_vdf(path: Path, root: VdfPath) -> Vdf | None:
    """Only a missing file allows fallback. Unreadable metadata must not select another user."""
    try:
        path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise CheckError(EXIT_STEAM, error="cannot inspect Steam settings", path=path) from exc
    return load_vdf(path, root)


def most_recent_account(root: Path) -> str | None:
    """Accept a unique active public individual SteamID with the default instance."""
    path = root / "config" / "loginusers.vdf"
    users = optional_vdf(path, ("users",))
    if users is None:
        return None
    active = []
    if users[("users",)]:
        raise CheckError(EXIT_STEAM, error="invalid login entry, select --account", path=path)
    for key in users:
        if key[:-1] != ("users",):
            continue
        flag = setting(users, key, "MostRecent")
        if flag not in (None, "0", "1"):
            raise CheckError(
                EXIT_STEAM, error="invalid MostRecent flag, select --account", path=path
            )
        if flag == "1":
            active.append(key[1])
    if not active:
        return None
    if (
        len(active) != 1
        or not re.fullmatch(r"[1-9][0-9]{16}", active[0])
        or not STEAM_USER_BASE < int(active[0]) <= STEAM_USER_BASE + ACCOUNT_MASK
    ):
        raise CheckError(EXIT_STEAM, error="invalid MostRecent login, select --account", path=path)
    return str(int(active[0]) & ACCOUNT_MASK)


def pick_localconfig(root: Path, account: str | None = None) -> tuple[Path, str, int]:
    """Select the requested account, MostRecent, or the only plausible account."""
    try:
        configs = {
            p.name: p / "config" / "localconfig.vdf"
            for p in (root / "userdata").iterdir()
            if re.fullmatch(r"[1-9][0-9]{0,9}", p.name)
            and int(p.name) <= ACCOUNT_MASK
            and is_dir(p)
        }
    except OSError as exc:
        raise CheckError(EXIT_STEAM, error="cannot list Steam accounts", root=root) from exc
    selected = account or most_recent_account(root)
    if selected is None and len(configs) == 1:
        return next(iter(configs.values())), "only", 1
    if selected not in configs:
        raise CheckError(
            EXIT_STEAM,
            error="no matching unique Steam account, select --account",
            account=selected or "unknown",
            available=",".join(sorted(configs)),
        )
    return configs[selected], "explicit" if account else "MostRecent", len(configs)


@dataclass
class Launch:
    """Literal launch assignments, their original spelling and the untouched game arguments."""

    values: dict[str, str] = field(default_factory=dict)
    keep: list[str] = field(default_factory=list)
    tail: str = ""
    problem: str = ""


# Only literal NAME=value words before a standalone marker are modeled.
# A wrapper, expansion or other shell grammar requires manual review.
WORD_RE = re.compile(r"""([A-Za-z_][A-Za-z0-9_]*)=("[^"]*"|'[^']*'|[^ \t'"]*)(?=[ \t]|$)""")
UNSAFE_RE = re.compile(r"[$\x60\\;&|<>()\r\n]")
MARKER = "%command%"


def parse_launch(text: str) -> Launch:
    """Parse a conservative literal subset without executing or reconstructing shell syntax."""
    if shown(text.replace("\t", "")) != text.replace("\t", "") or UNSAFE_RE.search(text):
        return Launch(problem="control, expansion or shell syntax needs manual review")
    head, marker, tail = text.partition(MARKER)
    if not marker:
        head, tail = "", head
    if (
        MARKER in tail
        or (head and head[-1] not in " \t")
        or (marker and tail and tail[0] not in " \t")
    ):
        return Launch(problem="expected a single standalone %command%")
    result = Launch(tail=tail)
    try:
        shlex.split(tail)
    except ValueError:
        return Launch(problem="unbalanced argument quotes")
    pos = 0
    while pos < len(head):
        while pos < len(head) and head[pos] in " \t":
            pos += 1
        if pos == len(head):
            break
        match = WORD_RE.match(head, pos)
        if not match:
            return Launch(problem="wrapper or nonliteral assignment before %command%")
        key, raw = match.groups()
        result.values[key] = raw[1:-1] if raw.startswith(("'", '"')) else raw
        if key not in (HINT_VAR, EXCEPT_VAR):
            result.keep.append(match[0])
        pos = match.end()
    return result


def nonzero(value: str | None) -> bool:
    """Proton's truth test for option variables."""
    return value not in (None, "", "0")


def proton_env(launch: Launch, var: str) -> str | None:
    """Prefer explicit launch settings over the checker session."""
    return launch.values.get(var, os.environ.get(var))


def env_label(launch: Launch, var: str) -> str:
    """Identify settings inferred from the checker environment."""
    return var if var in launch.values else f"session {var}"


def parse_pairs(value: str) -> set[Pair] | None:
    """Parse whole comma-delimited pairs. Never extract a valid prefix from a malformed ID."""
    pairs = set()
    for raw in value.split(","):
        token = raw.strip(" \t")
        match = PAIR_RE.fullmatch(token)
        if not match:
            return None
        pairs.add((int(match[1], 16), int(match[2], 16)))
    return pairs


def merge_problem(launch: Launch, pairs: set[Pair]) -> str:
    """Explain when producing a pasteable recommendation would change unrelated settings."""
    if launch.problem:
        return launch.problem
    if "\t" in launch.tail or any("\t" in w for w in launch.keep):
        return "embedded tabs need manual review"
    if STEAM_VIRTUAL_PAD in pairs or any(0 in pair for pair in pairs):
        return "virtual pad or zero ID needs manual review"
    if EXCEPT_VAR not in launch.values and EXCEPT_VAR in os.environ:
        return "check inherited EXCEPT in the Steam session first"
    return ""


def recommendation(launch: Launch, pairs: set[Pair]) -> tuple[str, str]:
    """Generate one reviewable line, or explain why a safe merge cannot be made."""
    if problem := merge_problem(launch, pairs):
        return "", problem
    # An explicit value (including an empty one) overrides the caller's environment.
    prior = proton_env(launch, HINT_VAR)
    inherited = parse_pairs(prior) if prior else set()
    if inherited is None or any(0 in p for p in inherited):
        return "", "merge @file, zero ID or noncanonical ignore list manually"
    words = [f"{HINT_VAR}={fmt_pairs(pairs | inherited)}"]
    if EXCEPT_VAR in launch.values:
        allow = parse_pairs(launch.values[EXCEPT_VAR])
        if not allow or any(0 in p for p in allow) or not allow - pairs:
            return "", "review EXCEPT manually, invalid or empty remaining list"
        words.append(f"{EXCEPT_VAR}={fmt_pairs(allow - pairs)}")
    tail = launch.tail
    if tail and tail[0] not in " \t":
        tail = " " + tail
    return " ".join([*words, *launch.keep, MARKER]) + tail, ""


def steam_blacklist(data: Vdf | None) -> set[Pair] | None:
    """Read the observed controller_blacklist locations, ignoring comments and other roots."""
    if not data:
        return None
    values = {
        v
        for path in (INSTALL, INSTALL + STEAM_PATH)
        if (v := setting(data, path, "controller_blacklist")) is not None
    }
    if len(values) > 1:
        return None
    raw = next(iter(values), "")
    pairs = set()
    for token in raw.split(",") if raw else ():
        match = BLACKLIST_PAIR_RE.fullmatch(token)
        if not match:
            return None
        pairs.add((int(match[1], 16), int(match[2], 16)))
    return pairs


def compat_tool(data: Vdf | None, appid: str) -> tuple[str, str]:
    """Look up the app-specific tool before the global default."""
    if not data:
        return "", "unreadable"
    path = (*INSTALL, *STEAM_PATH, "compattoolmapping")
    for key, how in ((appid, "per-game"), ("0", "global default")):
        block = (*path, key)
        name = setting(data, block, "name")
        if block in data:
            return name or "", how
    return "", "none"


def tool_family(name: str) -> str:
    """Match known Steam tool IDs. Version strings from log headers are a separate input."""
    low = name.lower()
    if CACHY_TOOL_RE.fullmatch(low):
        return "cachyos"
    if VALVE_TOOL_RE.fullmatch(low):
        return "valve"
    return "other"


def steam_seen(root: Path) -> set[Pair]:
    """Pairs Steam has logged as controllers in logs/controller.txt."""
    text = read_optional(root / "logs" / "controller.txt") or ""
    return {(int(v, 16), int(p, 16)) for v, p in SEEN_RE.findall(text)}


def process_running(proc: Path, comm: str) -> bool:
    """Report whether any process under `proc` has exactly this comm name, compared as bytes."""
    want = comm.encode()
    with contextlib.suppress(OSError):
        for entry in proc.glob("[0-9]*/comm"):
            with contextlib.suppress(OSError):
                if (
                    re.fullmatch(r"[0-9]+", entry.parent.name)
                    and read_bytes(entry).removesuffix(b"\n") == want
                ):
                    return True
    return False


def steam_info(
    root: Path, appid: str, proc: Path, *, debug: bool, account: str | None = None
) -> SteamInfo:
    """Use the distinct Steam launch and per-app controller settings branches."""
    cfg, how, count = pick_localconfig(root, account)
    local = load_vdf(cfg, LOCAL)
    info = SteamInfo(root, account=cfg.parents[1].name, account_how=how, accounts=count)
    game = (*LOCAL, *STEAM_PATH, "apps", appid)
    controller = (*LOCAL, "apps", appid)
    info.nodes_seen = sum(p in local for p in (game, controller))
    info.launch = setting(local, game, "LaunchOptions") or ""
    info.steam_input_cfg = setting(local, controller, "UseSteamControllerConfig")
    dbg(enabled=debug, localconfig=cfg, how=how, accounts=count, app_nodes=info.nodes_seen)
    path = root / "config" / "config.vdf"
    data = optional_vdf(path, INSTALL)
    info.blacklist = steam_blacklist(data)
    info.compat_tool, info.compat_how = compat_tool(data, appid)
    info.seen = steam_seen(root)
    info.steam_running = process_running(proc, "steam")
    blacklist = fmt_pairs(info.blacklist) if info.blacklist is not None else "unreadable"
    dbg(enabled=debug, compat_tool=info.compat_tool or "none", how=info.compat_how)
    dbg(enabled=debug, controller_blacklist=blacklist, controller_txt_seen=fmt_pairs(info.seen))
    dbg(enabled=debug, steam_running=info.steam_running)
    return info


def hint_rows(launch: Launch, want: set[Pair]) -> list[Row]:
    """Check literal per-game coverage. An inherited EXCEPT can invalidate a local ignore list."""
    if launch.problem:
        return [["launch syntax", "WARN", launch.problem]]
    rows = []
    allow = EXCEPT_VAR in launch.values
    var = EXCEPT_VAR if allow else HINT_VAR
    raw = launch.values.get(var, "")
    parsed = parse_pairs(raw)
    if not allow and EXCEPT_VAR in os.environ:
        rows.append(["EXCEPT allow-list", "WARN", "session EXCEPT may override launch hint"])
    if HINT_VAR in os.environ and HINT_VAR not in launch.values:
        inherited = parse_pairs(os.environ[HINT_VAR])
        detail = fmt_pairs(inherited) if inherited else "unparsed or empty"
        rows.append(["session hint", "INFO", f"excluded from coverage: {detail}"])
    if var in launch.values and parsed is None:
        rows.append(["hint token form", "FAIL", "empty, @file or malformed list, check manually"])
        return rows
    if allow:
        rows.append(
            ["EXCEPT allow-list", "INFO", "unlisted pairs filtered, ignore list overridden"]
        )
    missing = want & (parsed or set()) if allow else want - (parsed or set())
    if STEAM_VIRTUAL_PAD in want:
        missing.add(STEAM_VIRTUAL_PAD)
    rows.append(
        [
            "hint covers devices",
            "FAIL" if missing else "PASS",
            f"uncovered {fmt_pairs(missing)}" if missing else "all flagged pairs covered",
        ]
    )
    if parsed:
        rows.append(
            ["hint token form", "PASS", "canonical EXCEPT" if allow else "canonical ignore list"]
        )
    if HINT_VAR + "=" in launch.tail or EXCEPT_VAR + "=" in launch.tail:
        rows.append(
            ["game arguments", "INFO", "assignments in arguments do not set the environment"]
        )
    return rows


def cachyos_suppression_requested(launch: Launch) -> bool:
    """Handle explicit suppression, forced SDL mode and the Wayland setdefault."""
    modes = cachyos_modes(launch)
    no_si = proton_env(launch, "PROTON_NO_STEAMINPUT")
    if no_si is None and "wayland" in modes and proton_env(launch, "WAYLAND_DISPLAY") is not None:
        no_si = "1"
    return no_si == "1" or "sdlinput" in modes


def steam_input_row(info: SteamInfo, want: set[Pair], launch: Launch) -> Row:
    """Assess the stored override separately from historical sightings."""
    name = "Steam Input layer"
    cachyos = tool_family(info.compat_tool) == "cachyos" and not launch.problem
    if cachyos:
        # The October 2026 build uses atoi for emulation but compares suppression to literal "1".
        emulate = proton_env(launch, "PROTON_EMULATE_STEAMINPUT") or ""
        if re.match(r"[ \t\r\n\v\f]*[+-]?0*[1-9]", emulate):
            return [name, "WARN", "PROTON_EMULATE_STEAMINPUT may create a virtual pad"]
    if info.steam_input_cfg == "0":
        return [name, "PASS", "per-app disabled in localconfig"]
    if info.blacklist is not None and want <= info.blacklist:
        return [name, "PASS", "stored blacklist covers all flagged pairs"]
    if cachyos and cachyos_suppression_requested(launch):
        return [name, "WARN", "pad suppression depends on Wine build, check --proton-log"]
    if info.steam_input_cfg == "2":
        return [name, "FAIL", "per-app Steam Input enabled"]
    return [name, "WARN", "no verified override or full blacklist"]


def compat_options(raw: str) -> set[str]:
    """Skip command-line arguments, including their escaped commas."""
    config = set()
    parts = iter(raw.split(","))
    for token in parts:
        if token.startswith("cmdlineappend:"):
            segment = token
            while (len(segment) - len(segment.rstrip("\\"))) % 2:
                segment = next(parts, "")
        elif token:
            config.add(token)
    return config


def mode_lists(launch: Launch) -> tuple[tuple[str, set[str]], ...]:
    """Option lists proton-cachyos adds before its variables decide, names taken verbatim."""
    added = (proton_env(launch, "PROTON_ADD_CONFIG") or "").split(",")
    config = compat_options(proton_env(launch, "STEAM_COMPAT_CONFIG") or "")
    return (
        ("PROTON_ADD_CONFIG", {item.split("=", 1)[0] for item in added if item not in ("", "=")}),
        ("STEAM_COMPAT_CONFIG", config),
    )


def cachyos_modes(launch: Launch) -> set[str]:
    """proton-cachyos compat modes: the option lists add, then each option variable decides."""
    modes = {name for _, names in mode_lists(launch) for name in names}
    for var, mode in CACHYOS_MODE_VARS:
        value = proton_env(launch, var)
        if value is not None:
            if nonzero(value):
                modes.add(mode)
            else:
                modes.discard(mode)
    return modes


def mode_sources(launch: Launch, mode: str) -> list[str]:
    """Name the settings that switch a proton-cachyos mode on, in the order Proton reads them."""
    lists = [var for var, names in mode_lists(launch) if mode in names]
    options = [
        var for var, name in CACHYOS_MODE_VARS if name == mode and nonzero(proton_env(launch, var))
    ]
    return [env_label(launch, var) for var in (*lists, *options)]


def env_filter_row(info: SteamInfo, launch: Launch) -> Row:
    """Estimate removal of IGNORE only. The checked CachyOS launcher keeps EXCEPT."""
    name, tool = "Proton env filter", info.compat_tool
    family = tool_family(tool)
    if family == "valve" and not launch.problem:
        return [name, "PASS", f"{tool}: no known launcher removal"]
    if family != "cachyos" or launch.problem:
        return [name, "WARN", "unverified tool or launch syntax, check the log"]
    return cachyos_filter_row(launch)


def cachyos_filter_row(launch: Launch) -> Row:
    """Apply the selected CachyOS mode and environment precedence."""
    name = "Proton env filter"
    if EXCEPT_VAR in launch.values:
        return [name, "PASS", "EXCEPT retained in checked CachyOS launcher"]
    modes = cachyos_modes(launch)
    if "sdlinput" in modes:
        sources = ",".join(mode_sources(launch, "sdlinput"))
        return [name, "FAIL", f"sdlinput removes IGNORE via {sources}"]
    no_si = proton_env(launch, "PROTON_NO_STEAMINPUT")
    if "wayland" in modes and (no_si is None or nonzero(no_si)):
        if proton_env(launch, "WAYLAND_DISPLAY") is None:
            return [name, "WARN", "Wayland may remove IGNORE, WAYLAND_DISPLAY unset here"]
        return [name, "FAIL", "Wayland removes IGNORE, check PROTON_NO_STEAMINPUT=0"]
    return [name, "PASS", "CachyOS launcher, no known removal predicted"]


def probe_lines(
    stdout: str, *, hinted: bool, debug: bool
) -> tuple[str, list[tuple[Pair, str]]] | None:
    """Require a complete protocol with a matching count, even for zero devices."""
    lib = ""
    seen = []
    for line in stdout.removesuffix("\n").split("\n"):
        dbg(enabled=debug, probe=line, hinted=hinted)
        if not lib and line.startswith("LIB "):
            lib = line[4:]
        elif lib and (match := PROBE_DEV_RE.fullmatch(line)):
            seen.append(((int(match[1], 16), int(match[2], 16)), match[3]))
        elif lib and line == f"END {len(seen)}":
            if stdout.endswith(f"\n{line}\n") and stdout.count("\nEND ") == 1:
                return lib, seen
            break
        else:
            log(note="SDL probe unavailable or invalid", reply=line[:STDERR_TAIL])
            return None
    return None


def sdl_probe(
    hint: str | None, timeout: float, *, debug: bool, allowlist: bool = False
) -> tuple[str, list[tuple[Pair, str]]] | None:
    """Enumerate joysticks through libSDL2 in a child process, with or without the hint."""
    env = {k: v for k, v in os.environ.items() if k not in (HINT_VAR, EXCEPT_VAR)}
    if hint is not None:
        env[EXCEPT_VAR if allowlist else HINT_VAR] = hint
    if not sys.executable:
        log(note="SDL probe skipped: no interpreter path")
        return None
    try:
        run = run_command([sys.executable, "-I", "-B", "-c", PROBE], timeout, env)
    except subprocess.TimeoutExpired:
        log(note="SDL probe timed out", timeout=timeout)
        return None
    except OSError as exc:
        log(note="SDL probe could not start", reason=exc.strerror)
        return None
    if run.returncode != 0:
        log(note="SDL probe failed", rc=run.returncode, stderr=run.stderr.strip()[-STDERR_TAIL:])
        return None
    return probe_lines(run.stdout, hinted=hint is not None, debug=debug)


def probe_rows(
    want: set[Pair], value: str, timeout: float, *, debug: bool, allowlist: bool = False
) -> list[Row]:
    """Compare the effective proposed hint against the host SDL2 baseline."""
    base = sdl_probe(None, timeout, debug=debug)
    if base is None:
        return [["libSDL2 probe", "SKIP", "no libSDL2, init failed or timed out"]]
    hinted = sdl_probe(value, timeout, debug=debug, allowlist=allowlist)
    if hinted is None:
        return [["libSDL2 probe", "SKIP", "hinted probe failed or timed out"]]
    lib, base_seen = base
    hinted_seen = hinted[1]
    log(
        libsdl=lib,
        tested=EXCEPT_VAR if allowlist else HINT_VAR,
        baseline=fmt_pairs({p for p, _ in base_seen}),
        hinted=fmt_pairs({p for p, _ in hinted_seen}),
    )
    return compare_probes(
        want, value, [p for p, _ in base_seen], [p for p, _ in hinted_seen], allowlist=allowlist
    )


def compare_probes(
    want: set[Pair], value: str, baseline: list[Pair], hinted: list[Pair], *, allowlist: bool
) -> list[Row]:
    """Check target visibility and verify the unrelated device inventory stayed stable."""
    still = want.intersection(hinted)
    if still:
        return [["libSDL2 probe", "FAIL", f"proposed list leaves visible {fmt_pairs(still)}"]]
    if any(0 in pair for pair in hinted):
        return [["libSDL2 probe", "WARN", "hinted enumeration contains unknown device IDs"]]
    unseen = want.difference(baseline)
    if unseen:
        return [["libSDL2 probe", "WARN", f"absent in baseline: {fmt_pairs(unseen)}"]]
    listed = parse_pairs(value) or set()
    excluded = (set(baseline).union(hinted) - listed) if allowlist else want | listed
    before = Counter(p for p in baseline if p not in excluded)
    after = Counter(p for p in hinted if p not in excluded)
    if before != after:
        return [["libSDL2 probe", "WARN", "unrelated joystick inventory changed, retry probe"]]
    policy = "EXCEPT" if allowlist else "IGNORE"
    return [["libSDL2 probe", "PASS", f"all targets disappeared with proposed {policy} list"]]


def logs_in(base: Path, appid: str) -> list[Path]:
    """steam-<appid>.log and proton-cachyos's steam-<appid>-<version>.log in base, newest first."""
    try:
        versioned = list(base.glob(f"steam-{appid}-*.log"))
    except OSError:
        versioned = []
    return sorted([base / f"steam-{appid}.log", *versioned], key=mtime_or_zero, reverse=True)


def proton_log_candidates(arg: str | None, appid: str) -> list[Path]:
    """--proton-log PATH, else Proton's default dirs: $PROTON_LOG_DIR, ~, Flatpak Steam's ~."""
    if arg:
        given = user_path(arg)
        return logs_in(given, appid) if is_dir(given) else [given]
    bases = [os.environ.get("PROTON_LOG_DIR"), "~", FLATPAK_HOME]
    paths = dict.fromkeys(path for b in bases if b for path in logs_in(user_path(b), appid))
    return sorted(paths, key=mtime_or_zero, reverse=True)


def first_log(candidates: list[Path], *, debug: bool) -> Path | None:
    """Require a unique newest regular file, allowing aliases of the same inode."""
    newest: dict[tuple[int, int], Path] = {}
    latest = None
    for path in candidates:
        try:
            info = path.stat()
        except OSError:
            dbg(enabled=debug, proton_log_candidate=path, file=False)
            continue
        found = stat.S_ISREG(info.st_mode)
        dbg(enabled=debug, proton_log_candidate=path, file=found)
        if not found:
            continue
        if latest is None or info.st_mtime_ns > latest:
            newest.clear()
            latest = info.st_mtime_ns
        if info.st_mtime_ns == latest:
            newest.setdefault((info.st_dev, info.st_ino), path)
    if len(newest) > 1:
        raise CheckError(
            EXIT_NOLOG,
            error="multiple newest logs, select a file with --proton-log",
            paths=", ".join(map(str, newest.values())),
        )
    return next(iter(newest.values()), None)


def explicit_ignore(func: str, msg: str, desc: re.Match[str]) -> bool:
    """Accept complete SDL or udev ignore records from the checked winebus versions."""
    if msg[: desc.start()] != "ignoring ":
        return False
    suffix = msg[desc.end() :]
    if func == "sdl_add_device":
        return suffix in {"", ", in SDL blacklist", ", in Wine blacklist"}
    return func == "udev_add_device" and suffix in {", in SDL ignore list", ", in SDL blacklist"}


def record_creation(trace: ProtonTrace, msg: str) -> None:
    """Record confirmed joystick, gamepad and multi-axis usages on the Generic Desktop page."""
    kinds = {"0004": "joystick", "0005": "gamepad", "0008": "multi-axis"}
    match = CREATED_RE.fullmatch(msg)
    if not match:
        trace.incomplete_events |= msg.startswith("creating ")
        return
    if match[3] == "0001" and (kind := kinds.get(match[4])):
        pair = int(match[1], 16), int(match[2], 16)
        trace.created.add(pair)
        trace.exposed[pair] = kind
        trace.virtual |= pair == STEAM_VIRTUAL_PAD


def classify_trace(trace: ProtonTrace, func: str, msg: str) -> None:
    """Separate successful controller creation, earlier attempts and explicit ignores."""
    trace.hid_lines += 1
    if func == "bus_main_thread":
        record_creation(trace, msg)
        return
    if func == "sdl_add_device" and msg == SDL_DEFER:
        trace.virtual = True
        return
    if func == "udev_add_device":
        event = EVDEV_RE.fullmatch(msg)
        if not event:
            return
        msg = event[1]
        if msg.startswith(VIRTUAL_TEXT):
            trace.virtual = True
        if msg.startswith("ignoring steam input virtual controller"):
            trace.virtual_ignored = True
    record_descriptor(trace, func, msg)


def record_descriptor(trace: ProtonTrace, func: str, msg: str) -> None:
    """Record recognized descriptor events and flag truncated controller messages."""
    desc = DESC_RE.search(msg)
    if desc is None:
        if func in {"sdl_add_device", "bus_create_hid_device", "udev_add_device"}:
            trace.incomplete_events |= msg.startswith(
                ("desc ", "joystick id ", "controller id ", "emulating steam input", "ignoring {")
            )
        return
    pair = int(desc[1], 16), int(desc[2], 16)
    if explicit_ignore(func, msg, desc):
        trace.ignored.add(pair)
    elif func == "sdl_add_device" and msg.startswith("emulating steam input with "):
        trace.virtual = True
        trace.candidates.add(pair)
    elif (func == "bus_create_hid_device" and msg.startswith("desc ")) or (
        func == "sdl_add_device" and SDL_ADD_RE.match(msg)
    ):
        trace.candidates.add(pair)
        trace.virtual |= pair == STEAM_VIRTUAL_PAD


def scan_log_line(trace: ProtonTrace, line: str, *, header: bool) -> None:
    """Only trust settings inside a Proton header."""
    if header:
        if line.startswith("SteamGameId:"):
            match = GAME_ID_RE.fullmatch(line)
            trace.game_id = str(int(match[1])) if match and not trace.game_id else "invalid"
        elif opts := OPTIONS_RE.match(line):
            trace.options = opts[1]
        elif channels := WINEDEBUG_RE.match(line):
            trace.winedebug = channels[1]
    elif hit := TRACE_RE.match(line):
        classify_trace(trace, hit[1], hit[2])


def scan_sessions(path: Path, mtime: str, lines: Iterable[str]) -> ProtonTrace:
    """Recognize framed Proton headers and keep CachyOS environment text out of HID evidence."""
    trace = ProtonTrace(path, mtime=mtime)
    phase = "start"
    framed = False
    for raw in lines:
        line = raw.removesuffix("\n").removesuffix("\r")
        if line == SESSION_MARK:
            if phase in {"header", "environment"}:
                trace.header_complete = framed
                phase = "closed"
            else:
                trace.header_complete = False
                phase = "divider"
            continue
        if phase in {"start", "divider"} and (ver := PROTON_VER_RE.match(line)):
            trace = ProtonTrace(path, ver[1].strip(), mtime, trace.sessions + 1)
            framed = phase != "start"
            phase = "header"
            continue
        if phase == "closed" and line == "Inherited environment":
            trace.header_complete = False
            phase = "environment"
            continue
        if phase == "environment":
            continue
        if phase != "header" or TRACE_RE.match(line):
            phase = "body"
        scan_log_line(trace, line, header=phase == "header")
        if line and not raw.endswith("\n") and SESSION_MARK.startswith(line):
            trace.header_complete = False
    if trace.game_id == "invalid":
        raise CheckError(EXIT_NOLOG, error="invalid or duplicate SteamGameId", path=path)
    return trace


def iso_utc(stamp: float) -> str:
    """ISO-8601 UTC seconds for a file time; '?' when datetime cannot represent it."""
    try:
        return datetime.fromtimestamp(stamp, UTC).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return "?"


def read_proton_trace(path: Path) -> ProtonTrace:
    """Stream a Proton log and retain the last session."""
    try:
        with path.open(encoding="utf-8", errors="replace", newline="\n") as handle:
            before = os.fstat(handle.fileno())
            trace = scan_sessions(path, iso_utc(before.st_mtime), handle)
            after = path.stat()
            if (
                not os.path.samestat(before, after)
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_size != after.st_size
            ):
                raise CheckError(EXIT_NOLOG, error="log changed while being read, retry", path=path)
            return trace
    except OSError as exc:
        raise CheckError(
            EXIT_NOLOG, error="cannot read Proton log", path=path, reason=exc.strerror
        ) from exc


def runtime_filter_row(trace: ProtonTrace) -> Row:
    """Mode flags are secondary evidence. They cannot establish the final environment."""
    name = "Proton env filter"
    if "cachyos" not in trace.proton.lower():
        return [name, "INFO", "final SDL variables unavailable in standard header"]
    opts = set(OPTION_NAME_RE.findall(trace.options))
    if "sdlinput" in opts:
        return [name, "INFO", "CachyOS sdlinput normally removes IGNORE"]
    if "wayland" in opts:
        return [name, "INFO", "Wayland may remove IGNORE depending on environment"]
    return [name, "INFO", "no removal mode identified in header"]


def trace_header_rows(trace: ProtonTrace) -> list[Row]:
    """Report whether the session identifies the game and contains relevant traces."""
    rows = []
    if not trace.proton or not trace.header_complete:
        rows.append(["Proton header", "WARN", "missing or incomplete session header"])
    if trace.incomplete_events:
        rows.append(["winebus event", "WARN", "incomplete controller record, collect a fresh log"])
    if not trace.game_id:
        rows.append(["SteamGameId", "WARN", "missing from log header, cannot verify AppID"])
    if trace.hid_lines:
        rows.append(["Proton hid trace", "PASS", f"{trace.hid_lines} lines"])
    else:
        why = "no trace:hid lines, relaunch with PROTON_LOG=+hid"
        if HID_CHANNEL_RE.search(trace.winedebug):
            why = "+hid enabled but no trace lines, check the launch"
        rows.append(["Proton hid trace", "WARN", why])
    return rows


def proton_rows(trace: ProtonTrace, want: set[Pair]) -> list[Row]:
    """Require matched game identity and positive evidence for each target."""
    rows = trace_header_rows(trace)
    name = "winebus flagged devices"
    ordinary = {p for p in want if 0 not in p and p != STEAM_VIRTUAL_PAD}
    if not want:
        rows.append([name, "WARN", "no target pairs in device list or recognized events"])
    if ordinary != want:
        rows.append([name, "WARN", "virtual pad or zero ID cannot establish ordinary coverage"])
    if created := want & trace.created:
        rows.append([name, "FAIL", f"controller creation logged for {fmt_pairs(created)}"])
    if pending := (want & trace.candidates) - trace.created:
        rows.append([name, "WARN", f"creation unconfirmed for {fmt_pairs(pending)}"])
    if missing := want - trace.ignored - trace.created - trace.candidates:
        rows.append([name, "WARN", f"no decision logged for {fmt_pairs(missing)}"])
    if ignored := want & trace.ignored:
        complete = (
            trace.identified
            and not trace.incomplete_events
            and ignored == want == ordinary
            and not want.intersection(trace.created | trace.candidates)
        )
        rows.append([name, "PASS" if complete else "INFO", f"ignored {fmt_pairs(ignored)}"])
    if trace.virtual:
        rows.append(["Steam virtual pad", "FAIL", "detection, emulation or creation logged"])
    else:
        detail = "explicitly ignored" if trace.virtual_ignored else "no detection in this trace"
        rows.append(["Steam virtual pad", "INFO", detail])
    rows.append(runtime_filter_row(trace))
    rows.append(["controllers created", "INFO", fmt_pairs(trace.created)])
    return rows


def shown(text: str) -> str:
    """Text as the report prints it: control and formatting characters escaped."""
    return unhide(text.translate(SHOW_ESCAPES))


def cell_width(text: str) -> int:
    """Terminal columns text needs: 2 for wide East Asian characters, 0 for marks (Mn, Me)."""
    return sum(
        0
        if unicodedata.category(ch) in ("Mn", "Me")
        else 2
        if unicodedata.east_asian_width(ch) in "WF"
        else 1
        for ch in text
    )


def fit(text: str, width: int, marker: str = "…") -> str:
    """Cut text to at most width columns, ending a cut with a single-column marker."""
    if cell_width(text) <= width:
        return text
    used = accumulate(cell_width(ch) for ch in text)
    keep = sum(1 for _ in takewhile(lambda total: total < width, used))
    return text[:keep] + marker


def box(headers: list[str], rows: list[Row]) -> str:
    """Render a box-drawn table; cells are escaped and cut to CELL_MAX terminal columns."""
    unicode_frame = stdout_takes(BOX_GLYPHS)

    def frame(glyphs: str) -> str:
        return glyphs if unicode_frame else glyphs.translate(BOX_ASCII)

    def cell(value: str) -> str:
        text = shown(value)
        if not stdout_takes(text):
            # Backslash escapes occupy more columns than the original characters.
            encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
            text = text.encode(encoding, errors="backslashreplace").decode(encoding)
        return fit(text, CELL_MAX, frame("…"))

    cells = [[cell(c) for c in r] for r in [headers, *rows]]
    if not rows:
        cells.append(["-"] + [""] * (len(headers) - 1))
    widths = [max(map(cell_width, col)) for col in zip(*cells, strict=True)]
    top = "╔" + "╤".join("═" * (w + 2) for w in widths) + "╗"
    mid = "╟" + "┼".join("─" * (w + 2) for w in widths) + "╢"
    bottom = "╚" + "╧".join("═" * (w + 2) for w in widths) + "╝"
    body = [
        frame("║ ")
        + frame(" │ ").join(c + " " * (w - cell_width(c)) for c, w in zip(r, widths, strict=True))
        + frame(" ║")
        for r in cells
    ]
    return "\n".join([frame(top), body[0], frame(mid), *body[1:], frame(bottom)])


def paint(word: str) -> str:
    """Color the verdict on a terminal unless NO_COLOR is nonempty or TERM is dumb."""
    plain = os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb"
    if plain or sys.stdout is None or not sys.stdout.isatty():
        return word
    code = {"PASS": "32", "FAIL": "31", "INCONCLUSIVE": "33"}.get(word)
    return f"\033[{code}m{word}\033[0m" if code else word


def nonempty(text: str) -> str:
    """Argparse type: an empty value is a usage error, not a silent fallback to the default."""
    if not text:
        msg = "must not be empty"
        raise argparse.ArgumentTypeError(msg)
    return text


def path_arg(text: str) -> Path:
    """Argparse type for path options; Path("") would silently mean the current directory."""
    return user_path(nonempty(text))


def build_parser() -> argparse.ArgumentParser:
    """Declare the command line."""
    parser = UsageParser(
        prog="joystick-ignore-check",
        allow_abbrev=False,
        description=(__doc__ or "").split("\n", 2)[-1].strip(),  # python -OO drops docstrings
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add = parser.add_argument
    mode = parser.add_mutually_exclusive_group().add_argument
    add("--account", metavar="ID", help="local numeric Steam userdata account ID")
    add("--version", action="version", version=f"%(prog)s {VERSION}")
    add(
        "--appid",
        default=DEFAULT_APPID,
        metavar="ID",
        help=f"Steam AppID, 1-{MAX_APPID} (default {DEFAULT_APPID})",
    )
    add(
        "--steam-root",
        type=nonempty,
        metavar="DIR",
        help="Steam install dir (default: search the usual places)",
    )
    add(
        "--vendors",
        default=DEFAULT_VENDORS,
        metavar="LIST",
        help=f"hex vendor ids ({DEFAULT_VENDORS})",
    )
    mode("--hint", action="store_true", help="print only the launch-option line")
    mode(
        "--proton-log",
        nargs="?",
        const="",
        metavar="PATH",
        help="inspect winebus events for this game",
    )
    add("--dry-run", action="store_true", help="print steps and resolved paths; run nothing")
    add("--json", action="store_true", help="machine output: one JSON object")
    add("--debug", action="store_true", help="key=value line per lookup on stderr")
    add("--no-probe", action="store_true", help="skip the libSDL2 enumeration probe")
    add_input_options(parser)
    return parser


def add_input_options(parser: argparse.ArgumentParser) -> None:
    """Declare the timeout and the data-source overrides."""
    add = parser.add_argument
    add(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        metavar="SEC",
        help=f"seconds per child, at most {MAX_TIMEOUT:g} (default {DEFAULT_TIMEOUT:g})",
    )
    add(
        "--udev-db",
        type=path_arg,
        metavar="FILE",
        help="read a saved `udevadm info --export-db` dump",
    )
    add(
        "--sysfs",
        type=path_arg,
        default=None,
        metavar="DIR",
        help="sysfs root (live default /sys, saved dump default off)",
    )
    add(
        "--proc",
        type=path_arg,
        default=Path("/proc"),
        metavar="DIR",
        help="procfs root (default /proc)",
    )


def parse_args(argv: list[str]) -> argparse.Namespace:
    """Parse and validate the command line."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.sysfs is None and args.udev_db is None:
        args.sysfs = Path("/sys")
    vendors = [v.strip() for v in args.vendors.split(",")] if args.vendors else []
    if any(not re.fullmatch(r"(?:0[xX])?[0-9a-fA-F]{1,4}", v) for v in vendors):
        parser.error(f"--vendors requires comma-separated 16-bit hex IDs, got {args.vendors!r}")
    args.vendor_set = {int(v, 16) for v in vendors}
    if args.account is not None:
        if not re.fullmatch(r"[1-9][0-9]{0,9}", args.account) or int(args.account) > ACCOUNT_MASK:
            parser.error(
                "--account must identify a numeric Steam userdata directory (1-4294967295)"
            )
        if args.hint or args.proton_log is not None:
            parser.error("--account applies only to the Steam configuration check")
    if not re.fullmatch(r"[0-9]{1,10}", args.appid) or not 0 < int(args.appid) <= MAX_APPID:
        parser.error(f"--appid must be a Steam AppID (1-{MAX_APPID}), got {args.appid!r}")
    args.appid = str(int(args.appid))
    if not math.isfinite(args.timeout) or not 0 < args.timeout <= MAX_TIMEOUT:
        parser.error(f"--timeout must be seconds in (0, {MAX_TIMEOUT:g}], got {args.timeout!r}")
    return args


def dry_run_plan(args: argparse.Namespace) -> list[str]:
    """List the steps a real run takes, with resolved paths; execute nothing."""
    udevadm = shutil.which("udevadm")
    run = f"run {udevadm or 'MISSING:udevadm (exit 3)'} info --export-db"
    source = (
        f"read saved dump {args.udev_db}"
        if args.udev_db
        else f"{run} (SYSTEMD_COLORS=0, stdin closed, timeout {args.timeout:g}s)"
    )
    steps = [
        source,
        f"keep ID_INPUT_JOYSTICK=1 /dev/input/event* records; sysfs {args.sysfs or 'off'}",
        f"flag vendor in {{{args.vendors}}} or name ~ {NAME_RE.pattern}",
    ]
    if args.hint:
        return [*steps, "print a template if available, exit 1 if absent or withheld"]
    if args.proton_log is not None:
        logs = ", ".join(
            f"{c} (file={'yes' if is_file(c) else 'no'})"
            for c in proton_log_candidates(args.proton_log, args.appid)
        )
        return [
            *steps,
            f"use the unique newest file in {logs} (tie exits 5), last session only",
            "check SteamGameId, Proton build, Options and Effective WINEDEBUG",
            "compare ignores, attempts, controller creation and virtual pad events",
        ]
    try:
        root = find_steam_root(args.steam_root, debug=False)
        if root is None:
            return [*steps, "steam root: NOT FOUND (exit 4 when a device is flagged)"]
        cfg, how, count = pick_localconfig(root, args.account)
    except CheckError as exc:
        return [*steps, f"Steam settings would exit {exc.code} if flagged: {exc.kv['error']}"]
    return [
        *steps,
        f"steam root: {root}",
        f"read {cfg} ({how}, {count} account(s)) apps/{args.appid}",
        f"read {root}/config/config.vdf (controller_blacklist, CompatToolMapping)",
        f"read {root}/logs/controller.txt (Local Device Found / type: blocks)",
        f"scan {args.proc}/*/comm for a running steam client",
        "probe: skipped (--no-probe)"
        if args.no_probe
        else f"spawn {sys.executable} -I -B -c <probe> up to twice with libSDL2-2.0.so.0",
    ]


def steam_lines(rep: Report) -> list[str]:
    """Build the Steam facts block of the text report."""
    info = rep.info
    if info is None:
        return []
    blacklist = fmt_pairs(info.blacklist) if info.blacklist is not None else "unreadable"
    out = [f"steam_root={info.root} account={info.account} ({info.account_how} of {info.accounts})"]
    if info.nodes_seen == 0:
        out.append(f"localconfig: no apps/{rep.appid} node (game never configured or run?)")
    return [
        *out,
        f"LaunchOptions[{rep.appid}]={info.launch!r}",
        f"UseSteamControllerConfig[{rep.appid}]={info.steam_input_cfg}",
        f"compat_tool={info.compat_tool or 'unknown'} ({info.compat_how})",
        f"controller_blacklist={blacklist}",
        f"controller_txt_seen={fmt_pairs(info.seen)}",
    ]


def report_text(rep: Report) -> str:
    """Render the human report: device table, facts, check table, hint, result."""
    devs = rep.devs
    flagged = sum(d.flagged for d in devs)
    header = f"joystick-ignore-check {VERSION} mode={rep.mode} appid={rep.appid}"
    out = [
        f"{header} devices={len(devs)} flagged={flagged}",
        box(
            ["NODE", "VID:PID", "BUS", "NAME", "FLAG"],
            [
                [
                    d.node,
                    f"{d.vid:04x}:{d.pid:04x}",
                    d.bus,
                    d.name,
                    "match" if d.flagged else "other",
                ]
                for d in devs
            ],
        ),
    ]
    if not rep.rows:
        out.append(f"RESULT={rep.result} reason=no joystick matched the selected heuristics")
        return "\n".join(out)
    out += [shown(line) for line in steam_lines(rep)]
    if rep.trace is not None:
        t = rep.trace
        facts = f"proton_log={t.path} mtime={t.mtime} sessions={t.sessions}"
        out.append(shown(f"{facts} proton={t.proton or '?'} SteamGameId={t.game_id or '?'}"))
    out.append(box(["CHECK", "RESULT", "EVIDENCE"], rep.rows))
    if rep.hint:
        if rep.trace is not None:
            out.append("Standalone hint only. Merge with existing launch options manually.")
        if stdout_takes(rep.hint):
            out.append(shown(f"HINT={rep.hint}"))
        else:
            out.append("HINT withheld for this output encoding. Use --json.")
    out.append(f"RESULT={paint(rep.result)}")
    return "\n".join(out)


def steam_json(info: SteamInfo | None) -> dict[str, object] | None:
    """Return the Steam-side facts of the report, or None when Steam was not read."""
    if info is None:
        return None
    return {
        "root": str(info.root),
        "account": info.account,
        "account_selection": info.account_how,
        "accounts": info.accounts,
        "app_nodes": info.nodes_seen,
        "launch_options": info.launch,
        "use_steam_controller_config": info.steam_input_cfg,
        "controller_blacklist": sorted(map(fmt_pair, info.blacklist))
        if info.blacklist is not None
        else None,
        "controller_txt_seen": sorted(map(fmt_pair, info.seen)),
        "compat_tool": info.compat_tool,
        "compat_tool_source": info.compat_how,
        "steam_running": info.steam_running,
    }


def proton_json(trace: ProtonTrace | None) -> dict[str, object] | None:
    """Return the winebus trace facts of the report, or None without --proton-log."""
    if trace is None:
        return None
    return {
        "log": str(trace.path),
        "mtime": trace.mtime,
        "sessions": trace.sessions,
        "steam_game_id": trace.game_id or None,
        "header_complete": trace.header_complete,
        "incomplete_events": trace.incomplete_events,
        "candidates": sorted(map(fmt_pair, trace.candidates)),
        "created": sorted(map(fmt_pair, trace.created)),
        "steam_virtual_pad_ignored": trace.virtual_ignored,
        "proton": trace.proton,
        "options": trace.options,
        "effective_winedebug": trace.winedebug,
        "hid_lines": trace.hid_lines,
        "ignored": sorted(map(fmt_pair, trace.ignored)),
        "exposed": {fmt_pair(p): kind for p, kind in sorted(trace.exposed.items())},
        "steam_virtual_pad": trace.virtual,
    }


def json_output(payload: dict[str, object]) -> str:
    """Keep undecodable Linux path bytes readable without emitting lone JSON surrogates."""

    def clean(value: object) -> object:
        if isinstance(value, str):
            return value.encode("utf-8", errors="backslashreplace").decode("utf-8")
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items()}
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    return json.dumps(clean(payload), indent=2)


def report_json(rep: Report) -> str:
    """Serialize the full report as one JSON object."""
    devices = [
        {
            "node": d.node,
            "vid": f"{d.vid:04x}",
            "pid": f"{d.pid:04x}",
            "bus": d.bus,
            "name": d.name,
            "flagged": d.flagged,
            "id_source": d.source,
        }
        for d in rep.devs
    ]
    checks = [{"check": c, "result": r, "evidence": e} for c, r, e in rep.rows]
    report = {
        "version": VERSION,
        "mode": rep.mode,
        "appid": rep.appid,
        "devices": devices,
        "steam": steam_json(rep.info),
        "proton": proton_json(rep.trace),
        "checks": checks,
        "hint": rep.hint,
        "result": rep.result,
    }
    return json_output(report)


def verdict(rows: list[Row]) -> str:
    """Return success only for complete evidence in this mode."""
    statuses = {r[1] for r in rows}
    if "FAIL" in statuses:
        return "FAIL"
    return "INCONCLUSIVE" if "WARN" in statuses or "PASS" not in statuses else "PASS"


def run_config(args: argparse.Namespace, devs: list[Dev], want: set[Pair]) -> Report:
    """Default mode: check Steam's stored config (and the host libSDL2) for the AppID."""
    rep = Report(args.appid, "config", devs)
    if not want:
        return rep
    root = find_steam_root(args.steam_root, debug=args.debug)
    if root is None:
        raise CheckError(
            EXIT_STEAM,
            error="Steam root with userdata/ not found",
            tried=",".join(
                str(user_path(c)) for c in ([args.steam_root] if args.steam_root else STEAM_ROOTS)
            ),
        )
    info = steam_info(root, args.appid, args.proc, debug=args.debug, account=args.account)
    if info.steam_running:
        log(note="Steam is running; localconfig.vdf can lag UI edits until Steam exits")
    rep.info = info
    launch = parse_launch(info.launch)
    dbg(enabled=args.debug, cachyos_modes=",".join(sorted(cachyos_modes(launch))) or "none")
    rep.hint, problem = recommendation(launch, want)
    removal = env_filter_row(info, launch)
    rep.rows = [
        *hint_rows(launch, want),
        steam_input_row(info, want, launch),
        removal,
    ]
    if problem:
        rep.rows.append(["manual review", "WARN", problem])
    elif removal[1] == "FAIL":
        rep.hint = ""
        rep.rows.append(["manual review", "WARN", "resolve launcher removal before using IGNORE"])
    elif not args.no_probe:
        proposed = parse_launch(rep.hint).values
        allowlist = EXCEPT_VAR in proposed
        value = proposed[EXCEPT_VAR if allowlist else HINT_VAR]
        rep.rows += probe_rows(want, value, args.timeout, debug=args.debug, allowlist=allowlist)
    rep.result = verdict(rep.rows)
    return rep


def run_runtime(args: argparse.Namespace, devs: list[Dev], want: set[Pair]) -> Report:
    """Match the requested AppID before attributing evidence or suggesting a hint."""
    rep = Report(args.appid, "runtime", devs)
    tried = proton_log_candidates(args.proton_log, args.appid)
    path = first_log(tried, debug=args.debug)
    if path is None:
        raise CheckError(
            EXIT_NOLOG,
            error="Proton log not found",
            tried=",".join(map(str, tried)),
            fix="launch the game with PROTON_LOG=+hid, quit, rerun",
        )
    rep.trace = read_proton_trace(path)
    if rep.trace.game_id and rep.trace.game_id != args.appid:
        raise CheckError(
            EXIT_NOLOG,
            error="Proton log is for another AppID",
            expected=args.appid,
            actual=rep.trace.game_id,
            path=path,
        )
    logged = rep.trace.created | rep.trace.candidates | rep.trace.ignored
    want = want | {p for p in logged if p[0] in args.vendor_set and p not in WINE_INPUT}
    rep.rows = proton_rows(rep.trace, want)
    if want and rep.trace.identified and not rep.trace.incomplete_events:
        rep.hint, problem = recommendation(Launch(), want)
        if problem:
            rep.rows.append(["manual review", "INFO", problem])
    rep.result = verdict(rep.rows) if rep.trace.identified else "INCONCLUSIVE"
    return rep


def drop_stdout(exc: OSError) -> None:
    """Retire stdout after a failed write; only a closed pipe goes unreported."""
    if not isinstance(exc, BrokenPipeError):
        log(error="cannot write output", reason=exc.strerror)
    silence(sys.stdout)


def emit(text: str) -> None:
    """Print to stdout; a write error drops the text and keeps the exit code."""
    try:
        print(text)  # noqa: T201
        if sys.stdout is not None:
            sys.stdout.flush()
    except OSError as exc:
        drop_stdout(exc)


def flush_stdout() -> None:
    """Flush stdout before exit (argparse's --help/--version text too), like emit()."""
    if sys.stdout is None:  # fd 1 closed at start
        return
    try:
        sys.stdout.flush()
    except OSError as exc:
        drop_stdout(exc)


def flush_stderr() -> None:
    """Drain pending argparse diagnostics before shutdown can replace exit 2 with 120."""
    if sys.stderr is None:
        return
    try:
        sys.stderr.flush()
    except OSError:
        silence(sys.stderr)


def stdout_takes(sample: str) -> bool:
    """Report whether stdout's encoding can write sample (box drawing needs a Unicode locale)."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        sample.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def run_mode(args: argparse.Namespace) -> int:
    """Read udev, then answer --hint or inspect the requested source."""
    if args.sysfs is not None and not is_dir(args.sysfs):
        log(warn="sysfs root not a directory; ids fall back to udev properties", sysfs=args.sysfs)
    text = udev_db(args.udev_db, args.timeout)
    devs = joystick_devices(text, args.sysfs, args.vendor_set, debug=args.debug)
    want = {d.pair for d in devs if d.flagged}
    if shared := {d.pair for d in devs if not d.flagged} & want:
        log(warn="filter also matches other nodes with these IDs", pairs=fmt_pairs(shared))
    if args.hint:
        line, problem = recommendation(Launch(), want) if want else ("", "")
        if problem:
            log(warn=problem)
        if args.json:
            flagged = sorted(map(fmt_pair, want))
            emit(
                json_output(
                    {"version": VERSION, "hint": line, "flagged": flagged, "reason": problem},
                )
            )
        elif line:
            emit(line)
        return EXIT_OK if line else EXIT_FAIL
    run = run_runtime if args.proton_log is not None else run_config
    rep = run(args, devs, want)
    if args.json:
        emit(report_json(rep))
    else:
        emit(report_text(rep))
    return EXIT_OK if rep.result in ("PASS", "NONE") else EXIT_FAIL


def main(argv: list[str]) -> int:
    """Run the checks; return the process exit code."""
    if isinstance(sys.stdout, io.TextIOWrapper):  # undecodable path bytes print as escapes
        sys.stdout.reconfigure(errors="backslashreplace")
    args = parse_args(argv)
    if args.dry_run:
        plan = dry_run_plan(args)
        text = json_output({"version": VERSION, "plan": plan, "writes": []})
        steps = "\n".join(f"{i}. {shown(s)}" for i, s in enumerate([*plan, "writes: none"], 1))
        emit(text if args.json else steps)
        return EXIT_OK
    try:
        return run_mode(args)
    except CheckError as err:
        if args.json:  # a machine reader still gets one object on stdout
            detail = {key: str(val) for key, val in err.kv.items()}
            emit(json_output({"version": VERSION, "exit": err.code} | detail))
        raise


if __name__ == "__main__":
    try:
        try:
            status = main(sys.argv[1:])
        finally:
            flush_stdout()  # a write error surfaces here, not in the exit-time flush (rc 120)
            flush_stderr()
        sys.exit(status)
    except CheckError as err:
        log(**err.kv)
        sys.exit(err.code)
    except KeyboardInterrupt:
        sys.exit(EXIT_SIGINT)
