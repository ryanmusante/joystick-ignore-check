#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Ryan Musante
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""joystick-ignore-check 1.10.0 (2026-11-26): keyboards/mice enumerated as joysticks.

Find input devices that Linux classifies as joysticks but are keyboards or mice
(Keychron HE firmware builds a joystick interface), verify the per-game SDL
ignore hint that keeps a Proton game out of controller mode, and prove the
result from Proton's own winebus trace. Proton family only (Valve Proton,
proton-cachyos); upstream Wine never reads the variable. Writes no files; the
optional libSDL2 probe initializes SDL's joystick subsystem the way any game
does (--no-probe skips it).

Modes: default = Steam config check | --proton-log = runtime proof from a
       PROTON_LOG=+hid run | --hint = paste line only | --dry-run = plan only
Exit: 0 pass/none/dry-run | 1 check failed (or --hint with nothing flagged)
      | 2 usage | 3 udevadm missing/failed/timed out, or --udev-db unreadable
      | 4 no Steam root with userdata/, or localconfig.vdf unreadable
      | 5 Proton log not found or unreadable | 130 SIGINT
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import accumulate, takewhile
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn, TextIO

if TYPE_CHECKING:
    from collections.abc import Iterable

VERSION = "1.10.0"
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
MAX_ID = 0xFFFF  # USB/HID vendor and product ids are 16-bit
MAX_APPID = 0xFFFFFFFF  # AppId_t is a uint32; 0 is k_uAppIdInvalid
STEAM_VIRTUAL_PAD = (0x28DE, 0x11FF)
# winebus creates these for Wine's own mouse and keyboard, not for a host device
WINE_INPUT = {(0x845E, 0x0001): "wine-mouse", (0x845E, 0x0002): "wine-keyboard"}
VIRTUAL_TEXT = "detected steam input virtual controller"
SESSION_MARK = "=" * 22  # brackets the session header; a new session is MARK + "Proton:"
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
BOX_ASCII = str.maketrans("╔╤╗╟┼╢╚╧╝║│═─…", "+++++++++||=-~")  # stdout charset lacks box drawing
HIDDEN_CATEGORIES = ("Cf", "Zl", "Zp")  # bidi overrides, zero-width marks, U+2028/U+2029
VDF_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "v": "\v", "b": "\b", "f": "\f", "a": "\a"}
BUS_NAMES = {3: "usb", 5: "bluetooth", 6: "virtual", 24: "i2c", 25: "host"}
STEAM_ROOTS = (
    "~/.local/share/Steam",
    "~/.steam/steam",
    "~/.steam/root",
    "~/.var/app/com.valvesoftware.Steam/.local/share/Steam",
    "~/.var/app/com.valvesoftware.Steam/data/Steam",
)
FLATPAK_HOME = "~/.var/app/com.valvesoftware.Steam"  # Flatpak --persist=. home
SDL_LIB_PATHS = (
    "/usr/lib/libSDL2-2.0.so.0",
    "/usr/lib64/libSDL2-2.0.so.0",
    "/usr/lib/x86_64-linux-gnu/libSDL2-2.0.so.0",
)
VDF_TOKEN = re.compile(r'"((?:\\.|[^"\\])*)"|(\{)|(\})|//[^\n]*|(\S+)')
PAIR_RE = re.compile(r"0x([0-9a-f]{1,4})/0x([0-9a-f]{1,4})", re.IGNORECASE)
HEX16_RE = re.compile(r"[0-9a-fA-F]{1,4}")  # one 16-bit id: no sign, 0x, _ or overflow
HINT_ASSIGN_RE = re.compile(
    rf"\s*(?<![A-Za-z0-9_]){re.escape(HINT_VAR)}=(?:\"[^\"]*\"|'[^']*'|\S*)"
)
EXCEPT_ASSIGN_RE = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(EXCEPT_VAR)}=(\"[^\"]*\"|'[^']*'|\S*)")
TOKEN_RE = re.compile(r"0x[0-9a-f]+/0x[0-9a-f]+", re.IGNORECASE)
CANON_RE = re.compile(r"0x[0-9a-fA-F]{4}/0x[0-9a-fA-F]{4}")  # SDL needs lowercase 0x
BLACKLIST_RE = re.compile(r'"controller_blacklist"\s+"([^"]*)"')
BLACKLIST_PAIR_RE = re.compile(r"\s*([0-9a-f]{1,4})/([0-9a-f]{1,4})\s*", re.IGNORECASE)
# Linux controller.txt puts "type: vvvv pppp" on the line after "Local Device Found"
SEEN_RE = re.compile(
    r"Local Device Found[^\n]*?(?:\n[^\n]*?)?\btype:\s*([0-9a-f]{1,4})\s+([0-9a-f]{1,4})",
    re.IGNORECASE,
)
PROBE_DEV_RE = re.compile(r"^DEV ([0-9a-f]{4}) ([0-9a-f]{4}) (.*)$")
TRACE_RE = re.compile(r"trace:hid:(\w+) (.*)")
DESC_RE = re.compile(r"\{vid ([0-9a-f]{4}), pid ([0-9a-f]{4}),.*?is_gamepad (\d)")
SDL_ADD_RE = re.compile(r"(?:controller|joystick) id -?\d+")
PROTON_VER_RE = re.compile(r"^Proton: (.+)$")
OPTIONS_RE = re.compile(r"^Options: (.*)$")
OPTION_NAME_RE = re.compile(r"'([^']+)'")  # names inside the logged set repr
WINEDEBUG_RE = re.compile(r"^Effective WINEDEBUG: (.*)$")
HID_CHANNEL_RE = re.compile(r"(?:^|,)\s*(?:trace)?\+(?:hid|all)\s*(?:,|$)")
VALVE_BUILD_RE = re.compile(r"\d+ (?:proton|experimental)-")
PROBE = r"""
import ctypes, ctypes.util, sys
sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
SDL_INIT_JOYSTICK_AND_GAMECONTROLLER = 0x2200
lib = ctypes.util.find_library("SDL2") or "libSDL2-2.0.so.0"
try:
    sdl = ctypes.CDLL(lib)
except OSError:
    print("NOLIB"); sys.exit(0)
sdl.SDL_Init.argtypes = [ctypes.c_uint32]; sdl.SDL_Init.restype = ctypes.c_int
sdl.SDL_NumJoysticks.restype = ctypes.c_int
sdl.SDL_JoystickNameForIndex.argtypes = [ctypes.c_int]
sdl.SDL_JoystickNameForIndex.restype = ctypes.c_char_p
sdl.SDL_JoystickGetDeviceVendor.argtypes = [ctypes.c_int]
sdl.SDL_JoystickGetDeviceVendor.restype = ctypes.c_uint16
sdl.SDL_JoystickGetDeviceProduct.argtypes = [ctypes.c_int]
sdl.SDL_JoystickGetDeviceProduct.restype = ctypes.c_uint16
if sdl.SDL_Init(SDL_INIT_JOYSTICK_AND_GAMECONTROLLER) != 0:
    print("INITFAIL"); sys.exit(0)
print("LIB", lib)
for i in range(sdl.SDL_NumJoysticks()):
    name = (sdl.SDL_JoystickNameForIndex(i) or b"?").decode(errors="replace")
    name = name.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")
    print("DEV", f"{sdl.SDL_JoystickGetDeviceVendor(i):04x}",
          f"{sdl.SDL_JoystickGetDeviceProduct(i):04x}", name)
sdl.SDL_Quit()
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
        self.exit(EXIT_USAGE, f"{self.prog}: error: {message}\n")


@dataclass
class Dev:
    """One joystick-class evdev node and the ids SDL matches against."""

    node: str
    vid: int
    pid: int
    bus: str
    name: str
    flagged: bool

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


def hex_or_zero(text: str | None) -> int:
    """Parse a udev hex id; malformed or empty input yields 0 instead of a crash."""
    return hex16(text) or 0


def read_hex(path: Path) -> int | None:
    """Read a sysfs 16-bit hex attribute; None when unreadable or malformed."""
    try:
        return hex16(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None


def getci(pairs: dict[str, str], key: str) -> str | None:
    """Case-insensitive lookup; Steam's KeyValues keys are case-insensitive."""
    return next((v for k, v in pairs.items() if k.lower() == key.lower()), None)


def run_command(
    argv: list[str], timeout: float, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run argv without a shell, stdin closed, output captured as UTF-8, bounded by timeout."""
    return subprocess.run(  # noqa: S603
        argv,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        env=env,
    )


def udev_db(source: Path | None, timeout: float) -> str:
    """Return the udev database text from a saved dump or from udevadm."""
    if source is not None:
        try:
            return source.read_text(encoding="utf-8", errors="replace")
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
            rec[key] = val
        elif line.startswith("P: "):
            rec["P"] = line.removeprefix("P: ")
    return rec


def device_from_record(
    rec: dict[str, str], sysfs: Path, vendors: set[int], *, debug: bool
) -> Dev | None:
    """Build a Dev for a joystick-class event node; ids come from sysfs, else udev."""
    node = rec.get("DEVNAME", "")
    if rec.get("ID_INPUT_JOYSTICK") != "1" or not node.startswith("/dev/input/event"):
        return None
    # the event node's parent inputN dir carries the ids SDL matches against
    parent = (sysfs / rec.get("P", "").lstrip("/")).parent
    vid = read_hex(parent / "id" / "vendor")
    pid = read_hex(parent / "id" / "product")
    source = ("udev", "mixed", "sysfs")[(vid is not None) + (pid is not None)]  # ids from sysfs
    if vid is None:
        vid = hex_or_zero(rec.get("ID_VENDOR_ID"))
    if pid is None:
        pid = hex_or_zero(rec.get("ID_MODEL_ID"))
    bustype = read_hex(parent / "id" / "bustype")
    bus = BUS_NAMES.get(bustype, rec.get("ID_BUS", f"bus{bustype:#x}" if bustype else "?"))
    name = rec.get("NAME", "").strip('"') or rec.get("ID_MODEL", "?")
    with contextlib.suppress(OSError):
        name = (parent / "name").read_text(encoding="utf-8", errors="replace").strip() or name
    flagged = vid in vendors or bool(NAME_RE.search(name))
    dbg(enabled=debug, udev=node, ids=source, vid=f"{vid:04x}", pid=f"{pid:04x}", flagged=flagged)
    return Dev(node, vid, pid, bus, name, flagged)


def node_key(dev: Dev) -> list[tuple[int, str]]:
    """Natural sort key (event5 before event10): an ASCII digit run sorts by length, then text."""
    parts = re.split(r"([0-9]+)", dev.node)
    return [(len(part), part) if i % 2 else (0, part) for i, part in enumerate(parts)]


def joystick_devices(text: str, sysfs: Path, vendors: set[int], *, debug: bool) -> list[Dev]:
    """All joystick-class event nodes in the udev dump, sorted by node."""
    blocks = re.split(r"\n\s*\n", text)
    devs = [device_from_record(parse_record(b), sysfs, vendors, debug=debug) for b in blocks]
    return sorted((d for d in devs if d is not None), key=node_key)


def user_path(text: str) -> Path:
    """Expand ~ without raising when HOME is unset and the uid has no passwd entry."""
    return Path(os.path.expanduser(text))  # noqa: PTH111


def mtime_or_zero(path: Path) -> float:
    """Modification time, or 0 when the file vanished or cannot be stat'ed."""
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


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
    """First candidate Steam directory that has a userdata/ subtree."""
    for cand in [override] if override else list(STEAM_ROOTS):
        path = user_path(cand)
        found = is_dir(path / "userdata")
        dbg(enabled=debug, steam_root_candidate=path, userdata=found)
        if found:
            return path.resolve()
    return None


def read_optional(path: Path) -> str | None:
    """File text, or None when it is missing or unreadable."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def vdf_unescape(value: str) -> str:
    r"""Decode KeyValues escapes: \n, \t and the other C letters; any other \x is x."""
    return re.sub(r"\\(.)", lambda m: VDF_ESCAPES.get(m[1], m[1]), value, flags=re.DOTALL)


def vdf_blocks(text: str, parent: str) -> list[tuple[str, dict[str, str]]]:
    """Every block whose parent key is `parent` (any depth), with its own top-level pairs."""
    stack: list[str] = []
    pending: str | None = None
    open_blocks: list[tuple[int, str, dict[str, str]]] = []
    found: list[tuple[str, dict[str, str]]] = []
    for match in VDF_TOKEN.finditer(text):
        quoted, opener, closer, bare = match.groups()
        if opener:
            stack.append(pending or "")
            pending = None
            if len(stack) > 1 and stack[-2].lower() == parent.lower():
                open_blocks.append((len(stack), stack[-1], {}))
        elif closer:
            if open_blocks and open_blocks[-1][0] == len(stack):
                _, key, pairs = open_blocks.pop()
                found.append((key, pairs))
            if stack:
                stack.pop()
            pending = None
        elif quoted is not None or bare is not None:
            token = vdf_unescape(quoted) if quoted is not None else bare
            if pending is None:
                pending = token
            else:
                if open_blocks and open_blocks[-1][0] == len(stack):
                    open_blocks[-1][2][pending] = token
                pending = None
    return found


def app_nodes(text: str, appid: str) -> list[dict[str, str]]:
    """Every "<appid>" block under any "apps" key (LaunchOptions and Steam Input live apart)."""
    return [pairs for key, pairs in vdf_blocks(text, "apps") if key == appid]


def most_recent_account(root: Path) -> str | None:
    """Account id of the MostRecent login in config/loginusers.vdf, if any."""
    text = read_optional(root / "config" / "loginusers.vdf")
    for key, pairs in vdf_blocks(text or "", "users"):
        if getci(pairs, "MostRecent") == "1" and re.fullmatch(r"[0-9]{1,20}", key):
            return str(int(key) & ACCOUNT_MASK)
    return None


def pick_localconfig(root: Path) -> tuple[Path | None, str, int]:
    """Choose one account's localconfig.vdf: MostRecent login, else the only one, else newest."""
    configs = sorted(root.glob("userdata/*/config/localconfig.vdf"))
    if not configs:
        return None, "none", 0
    recent = most_recent_account(root)
    chosen = next((c for c in configs if c.parents[1].name == recent), None)
    if chosen is not None:
        return chosen, "MostRecent", len(configs)
    if len(configs) == 1:
        return configs[0], "only", 1
    return max(configs, key=mtime_or_zero), "newest", len(configs)


def env_part(launch: str) -> str:
    """Text Steam runs ahead of the game: what precedes %command% (without one, all is args)."""
    head, sep, _ = launch.partition("%command%")
    return head if sep else ""


def env_matches(text: str, var: str) -> list[re.Match[str]]:
    """Every VAR=value (bare, "double" or 'single' quoted) standing as its own word."""
    pattern = rf"(?<![A-Za-z0-9_]){re.escape(var)}=(?:\"([^\"]*)\"|'([^']*)'|(\S*))"
    return list(re.finditer(pattern, text))


def env_value(text: str, var: str) -> str | None:
    """Value VAR ends up with in text (the last assignment wins, as in a shell), or None."""
    matches = env_matches(text, var)
    return None if not matches else next(g for g in matches[-1].groups() if g is not None)


def nonzero(value: str | None) -> bool:
    """Proton's truth test for option variables: set, non-empty and not "0"."""
    return value is not None and value not in ("", "0")


def proton_env(launch: str, var: str) -> str | None:
    """Value Proton inherits for var: the last launch-option assignment, else this session's."""
    value = env_value(env_part(launch), var)
    return os.environ.get(var) if value is None else value


def env_label(launch: str, var: str) -> str:
    """Name a setting for its fix: bare when the launch options set it, else marked session."""
    return var if env_value(env_part(launch), var) is not None else f"session {var}"


def written_pairs(text: str) -> set[Pair]:
    """Every 0xVID/0xPID pair written in text, whatever its case or padding."""
    return {(int(vid, 16), int(pid, 16)) for vid, pid in PAIR_RE.findall(text)}


def winebus_hidden(launch: str, want: set[Pair]) -> tuple[set[Pair], str]:
    """Return flagged pairs winebus drops: EXCEPT allow-list wins, else a needle hit."""
    env = env_part(launch)
    allow = env_value(env, EXCEPT_VAR)
    if allow is not None:
        return {p for p in want if fmt_pair(p) not in allow.lower()}, "EXCEPT list"
    ignore = (env_value(env, HINT_VAR) or "").lower()
    return {p for p in want if fmt_pair(p) in ignore}, "ignore list"


def lists_any(token: str, pairs: set[Pair]) -> bool:
    """Report whether token names one of pairs, as SDL parses it or as winebus's needle finds it."""
    return bool(written_pairs(token) & pairs) or any(fmt_pair(p) in token.lower() for p in pairs)


def allow_without(match: re.Match[str], pairs: set[Pair]) -> str:
    """Drop the tokens naming a flagged pair from one EXCEPT assignment; its quoting stays."""
    raw = match[1]
    quote = raw[0] if len(raw) > 1 and raw[0] == raw[-1] and raw[0] in "\"'" else ""
    value = raw[1:-1] if quote else raw
    tokens = [t for t in re.split(r"[,\s]+", value) if t]
    kept = [t for t in tokens if not lists_any(t, pairs)]
    if value.startswith("@") or len(kept) == len(tokens):
        return match[0]
    return f"{EXCEPT_VAR}={quote}{','.join(kept)}{quote}"


def recommend(launch: str, pairs: set[Pair]) -> str:
    """Launch options to paste: merged hint first, flagged pairs pruned from EXCEPT, rest kept."""
    # A launch-option list replaces the session one, so keep the session pairs in it
    existing = written_pairs(os.environ.get(HINT_VAR, ""))
    for match in HINT_ASSIGN_RE.finditer(launch):
        existing |= written_pairs(match.group(0))
    assignment = f"{HINT_VAR}={','.join(fmt_pair(p) for p in sorted(existing | pairs))}"
    head, sep, tail = HINT_ASSIGN_RE.sub("", launch).partition("%command%")
    if not sep:  # without %command% Steam appends the whole text as game arguments
        head, tail = "", head
    head = EXCEPT_ASSIGN_RE.sub(lambda m: allow_without(m, pairs), head)
    return " ".join(p for p in (assignment, head.strip(), "%command%", tail.strip()) if p)


def steam_blacklist(config_text: str | None) -> set[Pair] | None:
    """Pairs hidden from Steam Input via controller_blacklist; None if config.vdf is unreadable."""
    if config_text is None:
        return None
    match = BLACKLIST_RE.search(config_text)
    if not match:
        return set()
    entries = (BLACKLIST_PAIR_RE.fullmatch(e) for e in match.group(1).split(","))
    return {(int(m[1], 16), int(m[2], 16)) for m in entries if m}


def compat_tool(config_text: str | None, appid: str) -> tuple[str, str]:
    """Compat tool Steam maps to the AppID: its own CompatToolMapping entry, else entry "0"."""
    if config_text is None:
        return "", "unreadable"
    blocks = dict(vdf_blocks(config_text, "CompatToolMapping"))
    for key, how in ((appid, "per-game"), ("0", "global default")):
        name = getci(blocks.get(key, {}), "name")
        if name:
            return name, how
    return "", "none"


def tool_family(name: str) -> str:
    """Classify a compat-tool name or Proton build string: cachyos, valve or other."""
    low = name.lower()
    if "cachyos" in low:
        return "cachyos"
    if low.startswith("proton_") or VALVE_BUILD_RE.match(low):
        return "valve"
    return "other"


def steam_seen(root: Path) -> set[Pair]:
    """Pairs Steam has logged as controllers in logs/controller.txt."""
    text = read_optional(root / "logs" / "controller.txt") or ""
    return {(int(v, 16), int(p, 16)) for v, p in SEEN_RE.findall(text)}


def process_running(proc: Path, comm: str) -> bool:
    """Report whether any process under `proc` has exactly this comm name, compared as bytes."""
    want = comm.encode()
    for entry in proc.glob("[0-9]*/comm"):
        with contextlib.suppress(OSError):
            if entry.read_bytes().removesuffix(b"\n") == want:
                return True
    return False


def steam_info(root: Path, appid: str, proc: Path, *, debug: bool) -> SteamInfo:
    """Collect launch options, Steam Input flag, blacklist, compat tool, sightings, Steam state."""
    cfg, how, count = pick_localconfig(root)
    info = SteamInfo(root, account_how=how, accounts=count)
    if cfg is not None:
        info.account = cfg.parents[1].name
        try:
            nodes = app_nodes(cfg.read_text(encoding="utf-8", errors="replace"), appid)
        except OSError as exc:
            raise CheckError(
                EXIT_STEAM, error="cannot read localconfig", path=cfg, reason=exc.strerror
            ) from exc
        dbg(enabled=debug, localconfig=cfg, how=how, accounts=count, app_nodes=len(nodes))
        for node in nodes:
            info.nodes_seen += 1
            if (launch := getci(node, "LaunchOptions")) is not None:
                info.launch = launch
            if (cfg_value := getci(node, "UseSteamControllerConfig")) is not None:
                info.steam_input_cfg = cfg_value
    config_text = read_optional(root / "config" / "config.vdf")
    info.blacklist = steam_blacklist(config_text)
    info.compat_tool, info.compat_how = compat_tool(config_text, appid)
    info.seen = steam_seen(root)
    info.steam_running = process_running(proc, "steam")
    blacklist = fmt_pairs(info.blacklist) if info.blacklist is not None else "unreadable"
    dbg(enabled=debug, compat_tool=info.compat_tool or "none", how=info.compat_how)
    dbg(enabled=debug, controller_blacklist=blacklist, controller_txt_seen=fmt_pairs(info.seen))
    dbg(enabled=debug, steam_running=info.steam_running)
    return info


def hint_form_row(launch: str) -> Row:
    """Flag hint text SDL and winebus read differently, or that never reaches the env."""
    name = "hint token form"
    if env_matches(launch, HINT_VAR) and not env_matches(env_part(launch), HINT_VAR):
        return [name, "WARN", "hint not before %command%: Steam passes it as game args"]
    value = env_value(env_part(launch), HINT_VAR)
    if value is None:
        return [name, "PASS", "no hint set yet"]
    if value.startswith("@"):
        return [name, "WARN", "@file form: SDL reads the file, winebus never does"]
    tokens = TOKEN_RE.findall(value)
    if not tokens:
        return [name, "WARN", "no 0xVID/0xPID pairs in the value"]
    odd = [t for t in tokens if not CANON_RE.fullmatch(t)]
    if odd:
        return [name, "WARN", "not 0x%04x/0x%04x: " + ",".join(odd)]
    return [name, "PASS", "all tokens 0x%04x/0x%04x"]


def hint_rows(launch: str, want: set[Pair]) -> list[Row]:
    """Coverage exactly as winebus decides it, then token-form and placement checks."""
    hidden, how = winebus_hidden(launch, want)
    missing = want - hidden
    rows = [
        [
            "hint covers devices",
            "FAIL" if missing else "PASS",
            f"{how}: game still sees {fmt_pairs(missing)}"
            if missing
            else f"all flagged hidden ({how})",
        ],
        hint_form_row(launch),
    ]
    if env_value(env_part(launch), EXCEPT_VAR) is not None:
        rows.append(
            ["EXCEPT allow-list", "INFO", "set: overrides ignore list, hides unlisted pads"]
        )
    session = written_pairs(os.environ.get(HINT_VAR, ""))
    if session and env_value(env_part(launch), HINT_VAR) is None:
        note = f"inherited {fmt_pairs(session)}; only launch options are checked"
        rows.append(["session hint", "INFO", note])
    return rows


def steam_input_row(info: SteamInfo, want: set[Pair]) -> Row:
    """Whether Steam Input can still hand the game an emulated pad from a flagged device."""
    name = "Steam Input layer"
    if info.steam_input_cfg == "0":
        return [name, "PASS", "per-app disabled"]
    if info.blacklist is not None and want <= info.blacklist:
        return [name, "PASS", "blacklist covers"]
    no_si = proton_env(info.launch, "PROTON_NO_STEAMINPUT")
    if tool_family(info.compat_tool) == "cachyos" and no_si == "1":  # winebus tests for exactly "1"
        return [name, "PASS", "proton-cachyos PROTON_NO_STEAMINPUT drops the pad"]
    if want & info.seen:
        return [name, "FAIL", f"Steam saw {fmt_pairs(want & info.seen)}"]
    return [name, "WARN", "not disabled/blacklisted; unseen in controller.txt"]


def mode_lists(launch: str) -> tuple[tuple[str, set[str]], ...]:
    """Option lists proton-cachyos adds before its variables decide, names taken verbatim."""
    added = (proton_env(launch, "PROTON_ADD_CONFIG") or "").split(",")
    config = (proton_env(launch, "STEAM_COMPAT_CONFIG") or "").split(",")
    return (
        ("PROTON_ADD_CONFIG", {item.split("=", 1)[0] for item in added if item not in ("", "=")}),
        ("STEAM_COMPAT_CONFIG", {token for token in config if token}),
    )


def cachyos_modes(launch: str) -> set[str]:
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


def mode_sources(launch: str, mode: str) -> list[str]:
    """Name the settings that switch a proton-cachyos mode on, in the order Proton reads them."""
    lists = [var for var, names in mode_lists(launch) if mode in names]
    options = [
        var for var, name in CACHYOS_MODE_VARS if name == mode and nonzero(proton_env(launch, var))
    ]
    return [env_label(launch, var) for var in (*lists, *options)]


def env_filter_row(info: SteamInfo) -> Row:
    """proton-cachyos deletes the hint in sdlinput mode and, on Wayland, in wayland mode."""
    name, tool = "Proton env filter", info.compat_tool
    family = tool_family(tool) if tool else "unknown"
    if family == "valve":
        return [name, "PASS", f"{tool}: Valve Proton keeps the hint"]
    if family != "cachyos":
        return [name, "INFO", f"{tool or 'tool unknown'}: unverified; use --proton-log"]
    modes = cachyos_modes(info.launch)
    if "sdlinput" in modes:
        sources = ",".join(mode_sources(info.launch, "sdlinput"))
        return [name, "FAIL", f"sdlinput deletes hint: drop {sources}"]
    no_si = proton_env(info.launch, "PROTON_NO_STEAMINPUT")
    if "wayland" in modes and (no_si is None or nonzero(no_si)):
        if proton_env(info.launch, "WAYLAND_DISPLAY") is None:  # Proton tests presence only
            return [name, "WARN", "wayland deletes hint on Wayland; WAYLAND_DISPLAY unset here"]
        verb = "add" if no_si is None else "set"
        return [name, "FAIL", f"wayland deletes hint: {verb} PROTON_NO_STEAMINPUT=0"]
    return [name, "PASS", f"{tool}: no hint-dropping mode set"]


def probe_lines(
    stdout: str, *, hinted: bool, debug: bool
) -> tuple[str, list[tuple[Pair, str]]] | None:
    """Parse the probe child's LIB and DEV lines; None when it reported NOLIB or INITFAIL."""
    lib, seen = "", []
    for line in stdout.split("\n"):
        if not line:  # the final newline
            continue
        dbg(enabled=debug, probe=line, hinted=hinted)
        if line in ("NOLIB", "INITFAIL"):
            log(note=f"SDL probe skipped: {line}")
            return None
        if line.startswith("LIB "):
            lib = line.removeprefix("LIB ")
        elif match := PROBE_DEV_RE.match(line):
            seen.append(((int(match[1], 16), int(match[2], 16)), match[3]))
    return lib, seen


def sdl_probe(
    hint: str | None, timeout: float, *, debug: bool
) -> tuple[str, list[tuple[Pair, str]]] | None:
    """Enumerate joysticks through libSDL2 in a child process, with or without the hint."""
    env = {k: v for k, v in os.environ.items() if k not in (HINT_VAR, EXCEPT_VAR)}
    if hint is not None:
        env[HINT_VAR] = hint
    if not sys.executable:
        log(note="SDL probe skipped: no interpreter path")
        return None
    try:
        run = run_command([sys.executable, "-I", "-c", PROBE], timeout, env)
    except subprocess.TimeoutExpired:
        log(note="SDL probe timed out", timeout=timeout)
        return None
    except OSError as exc:
        log(note="SDL probe could not start", reason=exc.strerror)
        return None
    parsed = probe_lines(run.stdout, hinted=hint is not None, debug=debug)
    if parsed is None:
        return None
    if run.returncode != 0:
        log(note="SDL probe failed", rc=run.returncode, stderr=run.stderr.strip()[-STDERR_TAIL:])
        return None
    return parsed


def probe_rows(want: set[Pair], hint_line: str, timeout: float, *, debug: bool) -> list[Row]:
    """Prove (or not) that the hint hides every flagged device from the host libSDL2."""
    base = sdl_probe(None, timeout, debug=debug)
    if base is None:
        return [["libSDL2 probe", "SKIP", "no libSDL2, init failed or timed out"]]
    value = env_value(env_part(hint_line), HINT_VAR) or ""
    hinted = sdl_probe(value, timeout, debug=debug)
    if hinted is None:
        return [["libSDL2 probe", "SKIP", "hinted probe failed or timed out"]]
    lib, base_seen = base
    hinted_seen = hinted[1]
    log(
        libsdl=lib,
        baseline=fmt_pairs({p for p, _ in base_seen}),
        hinted=fmt_pairs({p for p, _ in hinted_seen}),
    )
    if not want & {p for p, _ in base_seen}:
        return [["libSDL2 probe", "WARN", "flagged not enumerated by host SDL (blacklist/perms)"]]
    still = want & {p for p, _ in hinted_seen}
    if still:
        return [["libSDL2 probe", "FAIL", f"hint leaves visible {fmt_pairs(still)}"]]
    return [["libSDL2 probe", "PASS", "hint hides all flagged"]]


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
    return [path for b in bases if b for path in logs_in(user_path(b), appid)]


def first_log(candidates: list[Path], *, debug: bool) -> Path | None:
    """First candidate that is a regular file; --debug logs every candidate tried."""
    for path in candidates:
        found = is_file(path)
        dbg(enabled=debug, proton_log_candidate=path, file=found)
        if found:
            return path
    return None


def classify_trace(trace: ProtonTrace, func: str, msg: str) -> None:
    """Fold one trace:hid line into the ignored/exposed/virtual tallies."""
    trace.hid_lines += 1
    if VIRTUAL_TEXT in msg:
        trace.virtual = True
    desc = DESC_RE.search(msg)
    if desc is None:
        return
    vidpid = (int(desc[1], 16), int(desc[2], 16))
    if "ignoring" in msg:
        trace.ignored.add(vidpid)
    elif func == "bus_create_hid_device" or SDL_ADD_RE.match(msg):
        kind = "gamepad" if desc[3] == "1" else "joystick"
        trace.exposed[vidpid] = WINE_INPUT.get(vidpid, kind)
        if vidpid == STEAM_VIRTUAL_PAD:
            trace.virtual = True


def scan_log_line(trace: ProtonTrace, line: str) -> None:
    """Fold one log line into the trace: header facts, then trace:hid lines."""
    if not trace.proton and (ver := PROTON_VER_RE.match(line)):
        trace.proton = ver[1].strip()
    elif (opts := OPTIONS_RE.match(line)) is not None:
        trace.options = opts[1]
    elif (channels := WINEDEBUG_RE.match(line)) is not None:
        trace.winedebug = channels[1]
    elif (hit := TRACE_RE.search(line)) is not None:
        classify_trace(trace, hit[1], hit[2])


def scan_sessions(path: Path, mtime: str, lines: Iterable[str]) -> ProtonTrace:
    """Fold every line into a trace; a MARK followed by "Proton:" starts a fresh session."""
    trace = ProtonTrace(path, mtime=mtime)
    after_mark = False
    for raw in lines:
        line = raw.rstrip("\r\n")
        if line == SESSION_MARK:
            after_mark = True
            continue
        if after_mark and (ver := PROTON_VER_RE.match(line)):
            trace = ProtonTrace(path, ver[1].strip(), mtime, trace.sessions + 1)
        after_mark = False
        scan_log_line(trace, line)
    return trace


def iso_utc(stamp: float) -> str:
    """ISO-8601 UTC seconds for a file time; '?' when datetime cannot represent it."""
    try:
        return datetime.fromtimestamp(stamp, UTC).isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return "?"


def read_proton_trace(path: Path) -> ProtonTrace:
    """Stream a Proton log; keep the last session (a separator followed by a Proton: line)."""
    try:
        mtime = iso_utc(path.stat().st_mtime)
        with path.open(encoding="utf-8", errors="replace") as handle:
            return scan_sessions(path, mtime, handle)
    except OSError as exc:
        raise CheckError(
            EXIT_NOLOG, error="cannot read Proton log", path=path, reason=exc.strerror
        ) from exc


def runtime_filter_row(trace: ProtonTrace) -> Row:
    """Judge what the logged Proton build and Options imply for the hint."""
    name = "Proton env filter"
    family = tool_family(trace.proton) if trace.proton else "unknown"
    if family == "valve":
        return [name, "PASS", f"{trace.proton}: Valve Proton keeps the hint"]
    if family != "cachyos":
        return [name, "INFO", f"{trace.proton or 'no header'}: no hint filter known"]
    opts = set(OPTION_NAME_RE.findall(trace.options.lower()))
    if "sdlinput" in opts:
        return [name, "FAIL", "proton-cachyos sdlinput deleted the hint"]
    if "wayland" in opts:
        return [name, "WARN", "wayland: hint deleted on Wayland unless PROTON_NO_STEAMINPUT=0"]
    return [name, "PASS", "proton-cachyos: no hint-dropping mode"]


def proton_rows(trace: ProtonTrace, want: set[Pair]) -> list[Row]:
    """Runtime verdict from winebus: flagged devices ignored, no Steam virtual pad."""
    if trace.hid_lines == 0:
        why = "0 trace:hid lines; relaunch with PROTON_LOG=+hid"
        if trace.winedebug and HID_CHANNEL_RE.search(trace.winedebug):
            why = "+hid was on, 0 trace:hid lines: reach the menu before quitting"
        elif trace.winedebug:
            why = "WINEDEBUG lacks +hid; relaunch with PROTON_LOG=+hid"
        return [["Proton hid trace", "FAIL", why], runtime_filter_row(trace)]
    rows = [["Proton hid trace", "PASS", f"{trace.hid_lines} lines, Proton {trace.proton or '?'}"]]
    if want:
        exposed = sorted(want & set(trace.exposed))
        if exposed:
            kinds = ",".join(f"{fmt_pair(p)}={trace.exposed[p]}" for p in exposed)
            rows.append(["winebus flagged devices", "FAIL", f"exposed to game: {kinds}"])
        elif want & trace.ignored:
            rows.append(
                ["winebus flagged devices", "PASS", f"ignored {fmt_pairs(want & trace.ignored)}"]
            )
        else:
            rows.append(["winebus flagged devices", "WARN", "flagged not seen by winebus"])
    rows.append(
        [
            "Steam virtual pad",
            "FAIL" if trace.virtual else "PASS",
            "Steam Input pad exposed to game" if trace.virtual else "none exposed",
        ]
    )
    rows.append(runtime_filter_row(trace))
    rows.append(["winebus exposed (all)", "INFO", fmt_pairs(set(trace.exposed))])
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


def fit(text: str, width: int) -> str:
    """Cut text to at most width columns; a cut ends in an ellipsis."""
    if cell_width(text) <= width:
        return text
    used = accumulate(cell_width(ch) for ch in text)
    keep = sum(1 for _ in takewhile(lambda total: total < width, used))
    return text[:keep] + "…"


def box(headers: list[str], rows: list[Row]) -> str:
    """Render a box-drawn table; cells are escaped and cut to CELL_MAX terminal columns."""
    cells = [[fit(shown(c), CELL_MAX) for c in r] for r in [headers, *rows]]
    if not rows:
        cells.append(["-"] + [""] * (len(headers) - 1))
    widths = [max(map(cell_width, col)) for col in zip(*cells, strict=True)]
    top = "╔" + "╤".join("═" * (w + 2) for w in widths) + "╗"
    mid = "╟" + "┼".join("─" * (w + 2) for w in widths) + "╢"
    bottom = "╚" + "╧".join("═" * (w + 2) for w in widths) + "╝"
    body = [
        "║ "
        + " │ ".join(c + " " * (w - cell_width(c)) for c, w in zip(r, widths, strict=True))
        + " ║"
        for r in cells
    ]
    return "\n".join([top, body[0], mid, *body[1:], bottom])


def paint(word: str) -> str:
    """Color PASS/FAIL/WARN on a terminal; a non-empty NO_COLOR or TERM=dumb disables it."""
    plain = os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb"
    if plain or sys.stdout is None or not sys.stdout.isatty():
        return word
    code = {"PASS": "32", "FAIL": "31", "WARN": "33"}.get(word)
    return f"\033[{code}m{word}\033[0m" if code else word


def nonempty(text: str) -> str:
    """Argparse type: an empty value is a usage error, not a silent fallback to the default."""
    if not text:
        msg = "must not be empty"
        raise argparse.ArgumentTypeError(msg)
    return text


def path_arg(text: str) -> Path:
    """Argparse type for path options; Path("") would silently mean the current directory."""
    return Path(nonempty(text))


def build_parser() -> argparse.ArgumentParser:
    """Declare the command line."""
    parser = UsageParser(
        prog="joystick-ignore-check",
        description=(__doc__ or "").split("\n", 2)[-1].strip(),  # python -OO drops docstrings
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add = parser.add_argument
    mode = parser.add_mutually_exclusive_group().add_argument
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
    mode("--proton-log", nargs="?", const="", metavar="PATH", help="runtime proof from winebus")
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
        default=Path("/sys"),
        metavar="DIR",
        help="sysfs root (default /sys)",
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
    try:
        args.vendor_set = {int(v, 16) for v in args.vendors.split(",") if v.strip()}
    except ValueError:
        parser.error(f"--vendors must be comma-separated hex ids, got {args.vendors!r}")
    if any(not 0 <= v <= MAX_ID for v in args.vendor_set):
        parser.error(f"--vendors ids must be 16-bit hex (0-ffff), got {args.vendors!r}")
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
    source = f"read saved dump {args.udev_db}" if args.udev_db else run
    steps = [
        f"{source}  (SYSTEMD_COLORS=0, stdin closed, timeout {args.timeout:g}s)",
        f"keep ID_INPUT_JOYSTICK=1 /dev/input/event* records; read ids under {args.sysfs}",
        f"flag vendor in {{{args.vendors}}} or name ~ {NAME_RE.pattern}",
    ]
    if args.hint:
        return [*steps, "print the launch-option line; exit 0 (1 when nothing flagged)"]
    if args.proton_log is not None:
        logs = ", ".join(
            f"{c} (file={'yes' if is_file(c) else 'no'})"
            for c in proton_log_candidates(args.proton_log, args.appid)
        )
        return [
            *steps,
            f"read the first file of: {logs}; last session only",
            "header: Proton build, Options, Effective WINEDEBUG; then trace:hid lines",
            "rows: hid trace, flagged ignored vs exposed, Steam virtual pad 28de:11ff",
        ]
    root = find_steam_root(args.steam_root, debug=False)
    if root is None:
        return [*steps, "steam root: NOT FOUND (exit 4 when a device is flagged)"]
    cfg, how, count = pick_localconfig(root)
    libs = ",".join(p for p in SDL_LIB_PATHS if is_file(Path(p))) or "none found"
    return [
        *steps,
        f"steam root: {root}",
        f"read {cfg or 'no localconfig.vdf'} ({how}, {count} account(s)) apps/{args.appid}",
        f"read {root}/config/config.vdf (controller_blacklist, CompatToolMapping)",
        f"read {root}/logs/controller.txt (Local Device Found / type: blocks)",
        f"scan {args.proc}/*/comm for a running steam client",
        "probe: skipped (--no-probe)"
        if args.no_probe
        else f"spawn {sys.executable} -I -c <probe> twice (no hint, hint); libSDL2: {libs}",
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
                    "ignore" if d.flagged else "keep",
                ]
                for d in devs
            ],
        ),
    ]
    if not rep.rows:
        out.append(f"RESULT={rep.result} reason=no keyboard/mouse-class joystick devices")
        return "\n".join(out)
    out += [shown(line) for line in steam_lines(rep)]
    if rep.trace is not None:
        t = rep.trace
        facts = f"proton_log={t.path} mtime={t.mtime} sessions={t.sessions}"
        out.append(shown(f"{facts} proton={t.proton or '?'}"))
    out += [box(["CHECK", "RESULT", "EVIDENCE"], rep.rows), shown(f"HINT={rep.hint}")]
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
        "proton": trace.proton,
        "options": trace.options,
        "effective_winedebug": trace.winedebug,
        "hid_lines": trace.hid_lines,
        "ignored": sorted(map(fmt_pair, trace.ignored)),
        "exposed": {fmt_pair(p): kind for p, kind in sorted(trace.exposed.items())},
        "steam_virtual_pad": trace.virtual,
    }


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
    return json.dumps(report, indent=2)


def verdict(rows: list[Row]) -> str:
    """FAIL when any row failed, else PASS."""
    return "FAIL" if any(r[1] == "FAIL" for r in rows) else "PASS"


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
    info = steam_info(root, args.appid, args.proc, debug=args.debug)
    if info.steam_running:
        log(note="Steam is running; localconfig.vdf can lag UI edits until Steam exits")
    rep.info = info
    dbg(enabled=args.debug, cachyos_modes=",".join(sorted(cachyos_modes(info.launch))) or "none")
    rep.hint = recommend(info.launch, want)
    rep.rows = [*hint_rows(info.launch, want), steam_input_row(info, want), env_filter_row(info)]
    if not args.no_probe:
        rep.rows += probe_rows(want, rep.hint, args.timeout, debug=args.debug)
    rep.result = verdict(rep.rows)
    return rep


def run_runtime(args: argparse.Namespace, devs: list[Dev], want: set[Pair]) -> Report:
    """--proton-log mode: prove from winebus what the game was actually handed."""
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
    logged = set(rep.trace.exposed) | rep.trace.ignored
    want = want | {p for p in logged if p[0] in args.vendor_set}
    rep.hint = recommend("", want) if want else ""
    rep.rows = proton_rows(rep.trace, want)
    rep.result = verdict(rep.rows)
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


def stdout_takes(sample: str) -> bool:
    """Report whether stdout's encoding can write sample (box drawing needs a Unicode locale)."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        sample.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


def run_mode(args: argparse.Namespace) -> int:
    """Read udev, then answer --hint, prove from the Proton log or check Steam's config."""
    if not is_dir(args.sysfs):
        log(warn="sysfs root not a directory; ids fall back to udev properties", sysfs=args.sysfs)
    text = udev_db(args.udev_db, args.timeout)
    devs = joystick_devices(text, args.sysfs, args.vendor_set, debug=args.debug)
    want = {d.pair for d in devs if d.flagged}
    if args.hint:
        line = recommend("", want) if want else ""
        if args.json:
            flagged = sorted(map(fmt_pair, want))
            emit(json.dumps({"version": VERSION, "hint": line, "flagged": flagged}, indent=2))
        elif line:
            emit(line)
        return EXIT_OK if want else EXIT_FAIL
    run = run_runtime if args.proton_log is not None else run_config
    rep = run(args, devs, want)
    if args.json:
        emit(report_json(rep))
    else:
        report = report_text(rep)
        emit(report if stdout_takes("║") else report.translate(BOX_ASCII))
    return EXIT_FAIL if rep.result == "FAIL" else EXIT_OK


def main(argv: list[str]) -> int:
    """Run the checks; return the process exit code."""
    if isinstance(sys.stdout, io.TextIOWrapper):  # undecodable path bytes print as escapes
        sys.stdout.reconfigure(errors="backslashreplace")
    args = parse_args(argv)
    if args.dry_run:
        plan = dry_run_plan(args)
        text = json.dumps({"version": VERSION, "plan": plan, "writes": []}, indent=2)
        steps = "\n".join(f"{i}. {shown(s)}" for i, s in enumerate([*plan, "writes: none"], 1))
        emit(text if args.json else steps)
        return EXIT_OK
    try:
        return run_mode(args)
    except CheckError as err:
        if args.json:  # a machine reader still gets one object on stdout
            detail = {key: str(val) for key, val in err.kv.items()}
            emit(json.dumps({"version": VERSION, "exit": err.code} | detail, indent=2))
        raise


if __name__ == "__main__":
    try:
        try:
            status = main(sys.argv[1:])
        finally:
            flush_stdout()  # a write error surfaces here, not in the exit-time flush (rc 120)
        sys.exit(status)
    except CheckError as err:
        log(**err.kv)
        sys.exit(err.code)
    except KeyboardInterrupt:
        sys.exit(EXIT_SIGINT)
