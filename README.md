# joystick-ignore-check

**Version 1.11.1 · 2026-12-12**

Inspect Linux joystick nodes, Steam launch settings and Proton winebus logs
when a keyboard or mouse appears to put a game into controller mode.
[Deathtrap](https://store.steampowered.com/app/310510/Deathtrap/) is the default
game (AppID `310510`). Use `--appid` to select a different game.

The script reads local information and prints suggestions. You control every
change in Steam. Use the desktop account that runs Steam. No root access,
Python packages or network connection are required.

## Quick start

From the extracted project directory, run these commands in fish.

```fish
python3 --version
udevadm --version
python3 -B joystick-ignore-check.py --dry-run
python3 -B joystick-ignore-check.py --no-probe
```

Use Python 3.11 or newer and Linux with systemd-udev. Native and Flatpak
Steam layouts are supported. An optional comparison uses the host SDL2 ABI
(2.0.6 or newer, including [sdl2-compat on Arch](https://archlinux.org/packages/extra/x86_64/sdl2-compat/)).
Omit `--no-probe` to enable it. Access to device nodes depends on your session,
device permissions and sandbox.

| Result | Meaning | What to check next |
| --- | --- | --- |
| `PASS` | The checked settings or the selected log satisfy this mode's criteria. | Verify input in the running game. |
| `FAIL` | Evidence contradicts at least one check. | Read the failed row before changing settings. |
| `INCONCLUSIVE` | A warning limits what the checker can establish. | Check account, tool, device visibility or log completeness. |
| `NONE` | No current joystick node matched the configured heuristics in config mode. | Check other controllers and the device's connection mode. |

**Automation changes since 1.10.0** — both `FAIL` and `INCONCLUSIVE` exit 1.
An unverified runtime log cannot produce `PASS`. An empty export, conflicting
identities or a recognized joystick with incomplete IDs produce an input error.
The checker validates relevant fields, so keep complete udev exports.

## Identify the device

Only `/dev/input/eventN` records with `ID_INPUT_JOYSTICK=1` are evaluated.
The `match` flag means the vendor is selected or the name contains
`keychron`, `lemokey`, `keyboard`, `mouse`, `numpad` or `keypad`, ignoring case.
The `other` flag means neither heuristic matched. Neither label establishes
the device's actual role. A gamepad can match and a keyboard can be missed.

The defaults come from examples in Keychron's firmware tree. The
[K2 HE](https://github.com/Keychron/qmk_firmware/blob/bc56b3c611dcc1a8ed9a2acb8bdc4da5e1a80c27/keyboards/keychron/k2_he/rules.mk#L2-L3)
enables a joystick interface. The [K2 HE vendor](https://github.com/Keychron/qmk_firmware/blob/bc56b3c611dcc1a8ed9a2acb8bdc4da5e1a80c27/keyboards/keychron/k2_he/info.json#L8-L10)
is `3434` and the [Lemokey P1 HE vendor](https://github.com/Keychron/qmk_firmware/blob/bc56b3c611dcc1a8ed9a2acb8bdc4da5e1a80c27/keyboards/lemokey/p1_he/info.json#L8-L10)
is `362d`. Different firmware, receivers and connection modes may report
different IDs. Inspect each mode separately.

The checker compares the bus, vendor, product and version fields available
from sysfs and the input parent or event `PRODUCT`. Conflicting input data,
duplicate event nodes or an invalid joystick flag stop the check. Reconnect
the device and capture a fresh export if your sources disagree.

The checker prefers a complete sysfs pair, then the input `PRODUCT` pair.
The final fallback uses `ID_VENDOR_ID` and `ID_MODEL_ID` together. Those IDs
may describe a receiver and can legitimately differ. See `id_source` in JSON.
A VID/PID filter can affect **every device sharing that pair**, including
other interfaces and controllers. Confirm the pair before using a suggestion.

## Check a game

1. Save the game's existing launch options and controller override so you can
   restore them. Exit Steam if the on-disk values appear stale.
2. Run the configuration check. Confirm the account, tool and flagged devices.
   Use `--steam-root` and `--account` to resolve an ambiguous selection.
   The account is the numeric directory under `userdata`.
3. For a baseline, add `PROTON_LOG=+hid` to the launch environment in Steam.
   For empty options, the complete field is shown below.
4. Launch the game, test the mouse and quit. Read the newest log with
   `--proton-log`. Check its path, modification time, AppID and device rows.
5. Review the configuration report's `HINT=` value. Copy only its value into
   the game's launch options if it preserves your intended settings. Retain
   `PROTON_LOG=+hid` for the comparison. If a virtual pad is suspected, test
   the per-game **Disable Steam Input** override. Change one setting per run
   when you need to isolate the cause.
6. Repeat the same in-game test and log check. Remove the temporary logging
   assignment afterward. Restore original settings if the change interferes
   with a controller you use.

The following text belongs in the Steam launch options field.

```text
PROTON_LOG=+hid %command%
```

Run these checks from fish after a launch.

```fish
python3 -B joystick-ignore-check.py --appid 310510 --proton-log
python3 -B joystick-ignore-check.py --appid 310510 --proton-log --json
```

## How to read the evidence

### Steam configuration

- The checker reads the selected user's stored `LaunchOptions` and
  `UseSteamControllerConfig` from separate branches of `localconfig.vdf`.
  Account selection uses `--account`, then the `MostRecent` login, then a
  unique nonzero numeric account if the flag or login file is absent.
  Automatic selection accepts a public individual SteamID with the default
  instance. Use `--account` for a different layout. An unreadable login
  file, invalid active ID, missing selected user or ambiguous settings path
  stops the check. Repeated blocks in unrelated branches are tolerated.
- A launch line is modeled only for literal environment assignments before
  one standalone `%command%`. The last value for each variable wins.
  Text after the marker, or all text without a marker, remains game arguments.
  If an intended assignment appears in the arguments, remove that misplaced
  copy after reviewing the corrected prefix.
- Coverage requires complete, comma-separated `0xVVVV/0xPPPP` tokens with
  lowercase `0x`. A nonempty canonical
  `SDL_GAMECONTROLLER_IGNORE_DEVICES_EXCEPT` allow-list takes priority over
  `SDL_GAMECONTROLLER_IGNORE_DEVICES`. An allow-list can hide unrelated pads.
  The checker uses conservative complete tokens even where winebus uses
  substring matching. The Steam virtual pad has a separate input path.
- A proposed ignore list adds the selected IDs to the explicit launch list.
  If there is no explicit list, the checker uses valid inherited pairs.
  An explicit empty value clears the inherited list. The current session
  alone never earns coverage. The checker prunes a valid explicit allow-list
  only when at least one entry remains.
- Review inherited EXCEPT settings without an explicit override, `@file`
  values, unsupported shell syntax, zero IDs and noncanonical ID lists
  manually. The checker never opens files named by the two hints. If a known
  launcher mode would remove the proposed IGNORE list, the configuration
  report withholds the suggestion. Resolve the launcher setting first.
- `--hint` and the runtime hint are standalone templates. They do not read
  your Steam launch options. Never replace existing options blindly.
- The Steam Input row considers a stored per-game override of `0`, a complete
  matching `controller_blacklist` or a build-dependent suppression request.
  A suppression request alone yields `WARN` until verified in a log.
  **[medium]** Community tools corroborate the private client fields.
  Confirm the settings in Steam. Historical `controller.txt`
  entries are informational. A running client can have unsaved edits.
- The optional SDL2 probe clears both inherited hints for its baseline.
  Its second run sets only the proposed effective list, EXCEPT if present
  or IGNORE otherwise. A surviving target fails. A partial baseline, unknown
  hinted IDs or changes among devices expected to remain visible trigger a
  warning if no target survives. An unavailable probe reports `SKIP` and
  leaves the verdict to the other checks.
- Keep devices connected for both runs. The probe uses
  [SDL joystick locking](https://wiki.libsdl.org/SDL2/SDL_LockJoysticks)
  when available. Unplugging a target between runs can still mimic success.
  A game can use a different library or runtime.
  [SDL3's built-in exclusions](https://github.com/libsdl-org/SDL/blob/9a8de4ad52eb405b8a42fb15ed78b64d435c37e0/src/joystick/SDL_joystick.c#L474-L479)
  include some Keychron devices, including Keychron Link `3434:d030`.

### Proton and CachyOS

The checker reads the app's `CompatToolMapping` and uses the global default
only when the app has no mapping. An empty entry or unfamiliar tool name
leaves the launcher unverified. The recognized CachyOS identifiers are
`proton-cachyos`, `proton-cachyos-slr` and `proton-cachyos-native`.
A tool name is a prediction. Overrides, updates and Steam's actual environment
may differ. The references below cover particular builds. Forks can change.

| Condition in the checked CachyOS launcher | Effect predicted by the checker |
| --- | --- |
| `sdlinput` enabled | Removes IGNORE and sets `PROTON_NO_STEAMINPUT=1`. |
| `wayland` enabled and `WAYLAND_DISPLAY` present | Defaults `PROTON_NO_STEAMINPUT` to `1`. A nonempty value other than `0` removes IGNORE. |
| Explicit EXCEPT | The two removal paths leave EXCEPT intact. |
| `PROTON_EMULATE_STEAMINPUT` has a nonzero decimal prefix | Warn about possible SDL emulation even when the virtual evdev pad is suppressed. |

Mode sources include `PROTON_ADD_CONFIG`, `STEAM_COMPAT_CONFIG`,
`PROTON_ENABLE_WAYLAND` then `PROTON_USE_WAYLAND`, and
`PROTON_PREFER_SDL` then `PROTON_USE_SDL`. An explicit variable overrides
its mode list. Later aliases take precedence. For predictions, a missing
launch variable inherits this checker's environment. Verify session settings
and review options before disabling a mode. Setting `PROTON_NO_STEAMINPUT=0`
can preserve IGNORE on Wayland but does not cancel `sdlinput`.

The October 2026 [CachyOS package recipe](https://github.com/CachyOS/CachyOS-PKGBUILDS/blob/683ce20a3505985b8c7f11e15ff6582bebd1c583/proton-cachyos-slr/PKGBUILD#L4-L13)
uses a [Wine revision](https://github.com/CachyOS/wine-cachyos/blob/cd14106e4fc0f96006005b07985e49cc1517e9c0/dlls/winebus.sys/bus_udev.c#L1759-L1771)
that tests for the literal value `1` before ignoring the evdev virtual pad.
The [December source branch's Wine revision](https://github.com/CachyOS/wine-cachyos/blob/9e1b158b072aa45e46e316b60cfac44dedeaed3b/dlls/winebus.sys/bus_udev.c#L1759-L1779)
lacks that test. An internal tool name alone cannot identify the Wine code
on disk. Check installed packages on Arch or CachyOS with fish.

```fish
pacman --query | string match --regex '^proton-cachyos'
```

### Runtime trace

The newest matching regular file across all searched directories is used.
If different files tie, select one explicitly with `--proton-log PATH`. Links
to one underlying file count once. If the file changes during the read,
quit the game and retry. Only the last recognized session counts.

| Trace evidence | Interpretation |
| --- | --- |
| Log header | A mismatched, duplicate or malformed `SteamGameId` exits 5. A missing build, ID or header delimiter leaves the session `INCONCLUSIVE`. The CachyOS environment block supplies no device evidence. |
| Target IDs | Current matches plus recognized logged pairs from selected vendors, excluding Wine's synthetic mouse and keyboard from that expansion. |
| Explicit ignore | Every target must have positive ignore evidence. An ignore on one path can coexist with creation on another. |
| SDL addition or HID creation attempt | A candidate alone leaves the outcome unresolved. A truncated controller record prevents a pass. Older builds can lack a later confirmation. |
| Controller creation | A flagged joystick, gamepad or multi-axis controller created by winebus fails the check. |
| Steam virtual pad | Detection, Wine 9 SDL deferral, emulation or creation fails the no-virtual-pad check. An explicit ignore is separate. Absence of a message is limited to this trace. |

Winebus evidence cannot establish which device the game used, whether
the mouse problem was caused by that device, or whether the trace is complete.
Verify the actual game. A device absent from this run can leave the result
inconclusive. Reconnect it and collect another log.

## Options and exit codes

| Option | Behavior |
| --- | --- |
| `--appid ID` | Decimal 1–4294967295. Default `310510`. |
| `--steam-root DIR` | Override native and Flatpak search. Select the directory containing `userdata`. |
| `--account ID` | Select the local numeric userdata account in config mode. |
| `--vendors LIST` | Comma-separated hex IDs, one to four digits, optional `0x`. Default `3434,362d`. Use `--vendors ''` for names only. |
| `--hint` | Print a standalone launch template if available. |
| `--proton-log [PATH]` | Read a log or search a directory. Omit the argument or use an empty string for automatic discovery. Mutually exclusive with `--hint`. |
| `--dry-run` | Show the plan and inspect paths and account metadata without running children. |
| `--no-probe` | Skip the optional host SDL2 comparison. |
| `--timeout SEC` | Per child, greater than zero and at most 86400. Default 20 seconds. |
| `--udev-db FILE` | Read a saved database. Automatic use of live sysfs is disabled. |
| `--sysfs DIR` | Use a matching sysfs tree. Live default `/sys`. |
| `--proc DIR` | Choose the process tree for the running-client note. Default `/proc`. |
| `--json` | Emit a JSON object. Normal reports include devices, Steam or Proton details, checks, hint and result. Errors 3–5 include `exit` and `error`. |
| `--debug` | Add lookup details to stderr. Diagnostics use escaped key-value fields. |
| `--version`, `--help`, `-h` | Print the version or command reference. |

The runtime JSON includes `steam_game_id`, `header_complete`,
`incomplete_events`, `ignored`, `candidates`, `created`, `steam_virtual_pad`
and `steam_virtual_pad_ignored`. The legacy `exposed` map
now labels confirmed controller creations only. A candidate can also occur
in `created`. Table cells may be truncated. Use JSON for unabridged fields.

| Code | Meaning |
| --- | --- |
| 0 | PASS, NONE, a generated hint, help, version or plan |
| 1 | FAIL, INCONCLUSIVE or no usable standalone hint |
| 2 | Argument error |
| 3 | udevadm failure, unreadable or invalid dump, or incomplete joystick identity |
| 4 | Steam installation, account or settings error |
| 5 | Missing, unreadable, changing or tied logs, or a mismatched, malformed or duplicate game ID |
| 130 | Keyboard interrupt during the check |

### Replay a saved export

The following fish commands create a private temporary directory and save
the udev export there. The file can contain device serial numbers. Treat it
as private. Skip the live SDL probe when inspecting a capture from another host.

```fish
set dump_dir (mktemp --directory)
and udevadm info --export-db > "$dump_dir/udev.txt"
and python3 -B joystick-ignore-check.py --udev-db "$dump_dir/udev.txt" --hint --json
```

## Files, privacy and verification

The live database comes from `udevadm info --export-db`. Saved exports are
read as UTF-8 with replacement. Only LF and CRLF delimit properties.
Use trusted dumps. A newline embedded in a raw udev value can
be indistinguishable from a real record boundary.

Steam inputs are `config/loginusers.vdf`, `userdata/<id>/config/localconfig.vdf`,
`config/config.vdf`, `logs/controller.txt` and process names under `/proc`.
Automatic log discovery considers `steam-<appid>.log` and
`steam-<appid>-<version>.log` under `$PROTON_LOG_DIR`, the user's home and
`~/.var/app/com.valvesoftware.Steam`. Supply a path if the game uses
another directory. No launch option is executed by this script.

Use trusted files and libraries. The optional probe runs Python with
`-I -B` and loads the system SDL2 ABI, which may open input devices.
Reports may include account IDs, paths, device names and personal launch
arguments. Review them before sharing. Text output escapes controls and
formatting characters. JSON shows undecodable path bytes as literal escape
text. A closed output pipe does not change the verdict.

Run the offline tests from the extracted project directory.

```fish
python3 -B -m unittest discover --start-directory tests --verbose
```

Optional development checks require [Ruff](https://docs.astral.sh/ruff/configuration/).

```fish
ruff check .
ruff format --check .
```

## Source references

- [systemd database format](https://www.freedesktop.org/software/systemd/man/latest/udevadm.html) and [Linux input identity](https://github.com/torvalds/linux/blob/09a36f3815fa2b8b490d085bd52abe1817fe9b25/drivers/input/input.c#L1733-L1737)
- [SDL ignore list](https://wiki.libsdl.org/SDL3/SDL_HINT_GAMECONTROLLER_IGNORE_DEVICES), [EXCEPT](https://wiki.libsdl.org/SDL2/SDL_HINT_GAMECONTROLLER_IGNORE_DEVICES_EXCEPT) and [SDL2 enumeration errors](https://wiki.libsdl.org/SDL2/SDL_NumJoysticks)
- [Valve Proton logging](https://github.com/ValveSoftware/Proton#runtime-config-options), [winebus filtering](https://github.com/ValveSoftware/wine/blob/957ac7cfa4f533fe995b3cccdddf9646b25f16f0/dlls/winebus.sys/bus_sdl.c#L931-L945), [evdev handling](https://github.com/ValveSoftware/wine/blob/957ac7cfa4f533fe995b3cccdddf9646b25f16f0/dlls/winebus.sys/bus_udev.c#L1759-L1779) and [creation evidence](https://github.com/ValveSoftware/wine/blob/957ac7cfa4f533fe995b3cccdddf9646b25f16f0/dlls/winebus.sys/main.c#L1042-L1070)
- [CachyOS launcher](https://github.com/CachyOS/proton-cachyos/blob/cachyos-11.0-20261015-slr/proton#L2301-L2341), [added options](https://github.com/CachyOS/proton-cachyos/blob/cachyos-11.0-20261015-slr/utilities.py#L73-L88), [Wayland and SDL mode defaults in the December source](https://github.com/CachyOS/proton-cachyos/blob/bd63e3badd6fde797fce0cc166453ecef15ebe8f/proton#L2296-L2336), [virtual pad handling](https://github.com/CachyOS/wine-cachyos/blob/cd14106e4fc0f96006005b07985e49cc1517e9c0/dlls/winebus.sys/bus_udev.c#L1759-L1777) and [emulation](https://github.com/CachyOS/wine-cachyos/blob/cd14106e4fc0f96006005b07985e49cc1517e9c0/dlls/winebus.sys/bus_sdl.c#L1019-L1035)
- [Valve SteamID layout and validity](https://github.com/ValveSoftware/GameNetworkingSockets/blob/27706bd740db333167f4c6b7f7bf7723479f8aaa/include/steam/steamclientpublic.h#L802-L836), [public universe](https://github.com/ValveSoftware/GameNetworkingSockets/blob/27706bd740db333167f4c6b7f7bf7723479f8aaa/include/steam/steamuniverse.h#L13-L22) and [KeyValues lookup](https://github.com/ValveSoftware/source-sdk-2013/blob/80092f45d567dd680e798f1f9245e719f5fe2155/src/tier1/KeyValues.cpp#L1012-L1024)
- [Wine timestamp formats](https://github.com/ValveSoftware/wine/blob/957ac7cfa4f533fe995b3cccdddf9646b25f16f0/dlls/ntdll/unix/debug.c#L394-L413), [Wine 9 virtual pad event](https://github.com/ValveSoftware/wine/blob/015230dc0f78a543032dea0907f6c97304b25ca3/dlls/winebus.sys/bus_sdl.c#L1016-L1020) and [CachyOS environment block](https://github.com/CachyOS/proton-cachyos/blob/bd63e3badd6fde797fce0cc166453ecef15ebe8f/utilities.py#L91-L108)
- [Community Steam settings examples in ChimeraOS](https://github.com/ChimeraOS/chimera/blob/master/chimera_app/steam_config.py) and [Steam ROM Manager](https://github.com/SteamGridDB/steam-rom-manager/blob/master/src/lib/controller-manager.ts)

## License

[MIT](LICENSE) · Copyright © 2026 Ryan Musante
