# joystick-ignore-check

Version 1.10.0 (2026-11-26). Script: `joystick-ignore-check.py`.

Find keyboards and mice that Linux enumerates as joysticks, and prove a Proton
game no longer sees them.

## Overview

Some keyboards carry a joystick interface. Keychron's Hall-effect firmware is
built with `JOYSTICK_ENABLE = yes` (6 axes, 16 buttons) for its analog gamepad
mode, so udev tags that interface `ID_INPUT_JOYSTICK=1` and Proton's winebus
hands it to the game as a controller. A game that switches to controller mode
when it sees one stops taking the mouse. Deathtrap (AppID 310510) is the
default target.

The fix is two settings per game. The launch option
`SDL_GAMECONTROLLER_IGNORE_DEVICES=0xVVVV/0xPPPP %command%` makes winebus drop
the device; it matches each pair as a case-insensitive `0x%04x/0x%04x` string.
Steam Input must also be disabled for the game, because its virtual pad
(`28de:11ff`) is exempt from the ignore list. `joystick-ignore-check.py` finds
the pairs, checks both settings in Steam's files and proves the result from
Proton's own `trace:hid` log. It writes nothing.

Only the launch options count toward coverage. When the session already
exports the variable (ry-install's `ENV_VARS` does), an INFO row names the
inherited pairs, and `HINT=` repeats them, because a launch-option value
replaces the session one. The proton-cachyos checks read the session too:
each proton-cachyos variable they test, and `WAYLAND_DISPLAY`, counts with this
session's value when the launch options leave it unset, as a Steam client
started from the same session passes it on to the game.

## Requirements

| Component | Requirement                             | Notes |
|-----------|-----------------------------------------|-------|
| OS        | Linux with systemd-udev                 | reads `udevadm info --export-db` and sysfs; tested on CachyOS packages (systemd 262) and Ubuntu 24.04 (255) |
| Python    | >= 3.11                                 | standard library only; tested on 3.11, 3.12, 3.13, 3.14 and 3.15 |
| Steam     | native or Flatpak                       | reads `config/`, `userdata/*/config/` and `logs/` under the Steam root |
| Proton    | Valve Proton 9 to 11, proton-cachyos 11 | upstream Wine never reads the variable |
| Optional  | libSDL2 (`sdl2-compat` on Arch)         | host enumeration probe; `--no-probe` skips it |
| Session   | the desktop user                        | joystick nodes carry `uaccess` for the active seat; an SSH session sees none unless the user is in the `input` group |

## Quick Start

```fish
chmod 0755 joystick-ignore-check.py
./joystick-ignore-check.py --dry-run
./joystick-ignore-check.py
```

`RESULT=FAIL` with a `HINT=` line means a keyboard or mouse enumerates as a
joystick and the game is not shielded from it. Paste the `HINT=` value into
the game's Properties, General, Launch Options, and set Properties, Controller,
Override to Disable Steam Input. `RESULT=NONE` means no keyboard or mouse
enumerates as a joystick; a real controller, listed with FLAG `keep`, can still
put the game in controller mode.

> [!WARNING]
> proton-cachyos deletes `SDL_GAMECONTROLLER_IGNORE_DEVICES` before Wine starts
> in its `sdlinput` mode (`PROTON_USE_SDL`, `PROTON_PREFER_SDL`), and in its
> `wayland` mode (`PROTON_ENABLE_WAYLAND`, `PROTON_USE_WAYLAND`) on a Wayland
> session (`WAYLAND_DISPLAY` set) unless `PROTON_NO_STEAMINPUT=0` is also set.
> `PROTON_ADD_CONFIG` and `STEAM_COMPAT_CONFIG` can turn either mode on too.
> Valve Proton keeps the variable. The `Proton env filter` check reports both
> cases.

## Modes

| Flag                        | Action                                                 | Runs |
|-----------------------------|--------------------------------------------------------|------|
| none                        | check the game's Steam configuration                   | `udevadm`, two probe children |
| `--proton-log [PATH]`       | prove the result from a `PROTON_LOG=+hid` run          | `udevadm` |
| `--hint`                    | print only the launch-options line; JSON with `--json` | `udevadm` |
| `--dry-run`                 | list every step with resolved paths                    | nothing |
| `--version`, `-h`, `--help` | version, usage                                         | nothing |

Diagnostics go to stderr as `key=value` lines; stdout carries the report. The
probe initializes SDL's joystick subsystem the way any game does. Color needs a
terminal and is disabled by a non-empty `NO_COLOR` or `TERM=dumb`; the tables
fall back to ASCII when stdout's encoding cannot encode box drawing.

## Options

| Option              | Default         | Meaning |
|---------------------|-----------------|---------|
| `--appid ID`        | `310510`        | Steam AppID to check, 1 to 4294967295 |
| `--steam-root DIR`  | auto            | Steam directory; tries `~/.local/share/Steam`, `~/.steam/steam`, `~/.steam/root` and both Flatpak paths |
| `--vendors LIST`    | `3434,362d`     | hex vendor ids to flag (Keychron, Lemokey); names containing keychron, lemokey, keyboard, mouse, numpad or keypad are flagged as well |
| `--json`            | off             | one JSON object instead of the tables; a run that exits 3, 4 or 5 prints `exit` and `error` |
| `--debug`           | off             | a `debug=` line per lookup on stderr: udev records, Steam files, compat tool, proton-cachyos modes, blacklist, probe output, log candidates |
| `--no-probe`        | off             | skip the libSDL2 probe |
| `--timeout SEC`     | `20`            | limit for each child process, at most 86400 |
| `--udev-db FILE`    | live `udevadm`  | read a saved `udevadm info --export-db` dump |
| `--sysfs DIR`       | `/sys`          | sysfs root |
| `--proc DIR`        | `/proc`         | procfs root, for the running-Steam note |

An empty `--steam-root`, `--udev-db`, `--sysfs` or `--proc` value is a usage
error; an empty `--proton-log` value searches the default places, as a bare
`--proton-log` does.

## Proof Workflow

1. Run `./joystick-ignore-check.py` and note the `HINT=` line.
2. Put `PROTON_LOG=+hid` in front of the game's launch options
   (`PROTON_LOG=+hid %command%` when there are none), start the game, reach the
   main menu and quit.
3. Run `./joystick-ignore-check.py --proton-log`. `winebus flagged devices`
   FAIL with `exposed to game` proves the cause.
4. Set the launch options to `PROTON_LOG=+hid` followed by the `HINT=` value,
   and set the Controller override to Disable Steam Input. If the board also
   runs on a receiver or over Bluetooth, exit Steam, since `localconfig.vdf`
   lags edits while it runs, and run the check in that mode too: a pair found
   there is merged with the pasted ones into a new `HINT=` line.
5. Start the game, try the mouse in the menus and quit, then run
   `./joystick-ignore-check.py --proton-log` again. `winebus flagged devices`
   PASS with `ignored`, and `Steam virtual pad` PASS, prove the fix.
6. Remove `PROTON_LOG=+hid` from the launch options.

## Checks

| Check                     | Mode    | PASS means |
|---------------------------|---------|------------|
| `hint covers devices`     | config  | every flagged pair matches winebus's needle in the launch options; a set EXCEPT allow-list decides instead |
| `hint token form`         | config  | the hint precedes `%command%`, is not an `@file` value and holds only `0x%04x/0x%04x` tokens |
| `EXCEPT allow-list`       | config  | INFO: `SDL_GAMECONTROLLER_IGNORE_DEVICES_EXCEPT` is set and overrides the ignore list; the `HINT=` line drops flagged pairs from it |
| `session hint`            | config  | INFO: the session exports the hint and the launch options do not; coverage reads the launch options only |
| `Steam Input layer`       | config  | Steam Input is disabled for the game, `controller_blacklist` covers every flagged pair, or proton-cachyos runs with `PROTON_NO_STEAMINPUT=1` |
| `Proton env filter`       | both    | the mapped compat tool, or the logged Proton build, keeps the hint; WARN when only a Wayland session would delete it |
| `libSDL2 probe`           | config  | the host libSDL2 hides every flagged pair under the hint; WARN when it never listed them |
| `Proton hid trace`        | runtime | the log holds `trace:hid` lines |
| `winebus flagged devices` | runtime | winebus exposed no flagged pair and ignored at least one; logged pairs from a `--vendors` vendor count as flagged |
| `Steam virtual pad`       | runtime | no `28de:11ff` pad reached the game |
| `winebus exposed (all)`   | runtime | INFO: every pair the game was given |

`RESULT` is FAIL when any row fails, PASS otherwise, and NONE when the config
check flags no device. In `--json` output, `proton.exposed` labels each pair
`gamepad` or `joystick`; Wine's own mouse and keyboard devices (`845e:0001`,
`845e:0002`) are `wine-mouse` and `wine-keyboard`.

## Exit Codes

| Code | Meaning |
|------|---------|
| 0    | pass, nothing flagged, or `--dry-run` |
| 1    | a check failed, or `--hint` found nothing to flag |
| 2    | usage error |
| 3    | `udevadm` missing, failed or timed out, or `--udev-db` unreadable |
| 4    | no Steam root with `userdata/`, or `localconfig.vdf` unreadable |
| 5    | Proton log not found or unreadable |
| 130  | SIGINT |

Output that cannot be written, to a closed pipe or a full disk, is dropped and
never changes the code; a stdout error other than a closed pipe is reported on
stderr.

## Files Read

- **udev** — `udevadm info --export-db`, then `id/vendor`, `id/product`,
  `id/bustype` and `name` of each joystick node's `inputN` in sysfs.
- **Steam** — `config/loginusers.vdf` for the MostRecent account, that
  account's `userdata/<id>/config/localconfig.vdf` for `LaunchOptions` and
  `UseSteamControllerConfig`, `config/config.vdf` for `controller_blacklist`
  and `CompatToolMapping`, and `logs/controller.txt`.
- **Processes** — `/proc/*/comm`, to note a running Steam client.
- **Proton** — `steam-<appid>.log`, or proton-cachyos's
  `steam-<appid>-<version>.log` (newest first), in `$PROTON_LOG_DIR`, `~` or
  `~/.var/app/com.valvesoftware.Steam`, or the file or directory given to
  `--proton-log`; last session only.

## Troubleshooting

**`RESULT=NONE`.** No joystick node has a flagged vendor or name, so no
keyboard or mouse poses as a controller. A real controller in the device table
(FLAG `keep`) can still switch the game to controller mode; with none
connected, look at pointer capture instead, for example gamescope with
`--force-grab-cursor`.

**`libSDL2 probe` WARN.** The host SDL never listed the flagged pairs: SDL3
has a built-in blacklist that covers some Keychron interfaces, and an SSH
session holds no `uaccess` ACL. Proton's runtime SDL can differ, so the
`--proton-log` result decides.

**`Proton hid trace` FAIL.** The run lacked `PROTON_LOG=+hid`, or the log
belongs to another launch. The row says when the log header's
`Effective WINEDEBUG` had no `+hid` channel; with `+hid` on and nothing
logged, play to the main menu before quitting.

**`Proton env filter` FAIL.** proton-cachyos removed the hint. Drop what the
row names (`PROTON_USE_SDL`, `PROTON_PREFER_SDL`, or `sdlinput` in
`PROTON_ADD_CONFIG` or `STEAM_COMPAT_CONFIG`), set `PROTON_NO_STEAMINPUT=0` in
Wayland mode, or run the game on Valve Proton. A name marked `session` comes
from the desktop session: remove it there, or override it in the launch
options (`PROTON_USE_SDL=0`).

**Steam settings changed but the check still fails.** `localconfig.vdf` can
lag behind edits made while Steam runs, and the script notes a running
client. Exit Steam and re-run, or rely on `--proton-log`.

## Security Notes

The script needs no privileges and opens files read-only; launch-option values
are parsed, never executed. The probe runs the current interpreter with `-I`,
without the two SDL variables; it loads libSDL2 and initializes its joystick
and game-controller subsystems, which is what any SDL game does at startup;
`--no-probe` skips it. Files and child output are decoded as UTF-8 with
invalid bytes replaced, whatever the locale, so a truncated device or process
name cannot stop the run. The report and the diagnostics escape control
characters and invisible formatting characters (bidi overrides, zero-width
marks, line separators), so a device name or a log line cannot drive the
terminal or disguise text. udev records are split on newlines only, so U+2028
and the other Unicode separators in a name cannot add a property line; a
newline in a name is indistinguishable in udev's own text format.

## Sources

- [SDL_HINT_GAMECONTROLLER_IGNORE_DEVICES](https://wiki.libsdl.org/SDL3/SDL_HINT_GAMECONTROLLER_IGNORE_DEVICES)
- [winebus `is_sdl_ignored_device`, Proton 11](https://github.com/ValveSoftware/wine/blob/proton_11.0/dlls/winebus.sys/bus_sdl.c)
- [Proton `PROTON_LOG`](https://github.com/ValveSoftware/Proton/blob/proton_11.0/README.md)
- [proton-cachyos options](https://github.com/CachyOS/proton-cachyos/blob/cachyos_main/README.md)
- [Keychron K2 HE firmware build flags](https://github.com/Keychron/qmk_firmware/blob/hall_effect_playground/keyboards/keychron/k2_he/rules.mk)

## License

MIT. See [LICENSE](LICENSE).
