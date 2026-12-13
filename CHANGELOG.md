1.11.1 (2026-12-12)
-------------------

  - Recognize space-padded Wine timestamps and the Proton 9 virtual pad
    deferral event. Reject incomplete session evidence and exclude the
    logged CachyOS environment from device decisions.
  - Require an explicit file when distinct newest logs tie. Check for
    changes while reading a log. Expose header_complete and incomplete_events.
  - Validate selected Steam IDs and reject ambiguous settings paths.
    Leave empty or unrecognized launcher mappings unverified.
  - Respect explicit ignore overrides. Withhold unsafe list rewrites and
    suggestions that the selected launcher is expected to remove.
  - Compare input identities across sources and catch duplicate events.
    Probe the effective IGNORE or EXCEPT list and report unexpected changes
    in other devices. Lock joystick enumeration where supported.
  - Keep JSON paths Unicode-compatible, align legacy terminal output and
    preserve usage exit codes on closed diagnostic pipes.
  - Add regression cases for all of the above.


1.11.0 (2026-12-12)
-------------------

  - Report INCONCLUSIVE with exit 1 when a warning prevents verification.
  - Match SteamGameId and check all flagged pairs in the last log session.
  - Separate ignored devices, creation attempts, controller creations,
    virtual pad detection and CachyOS emulation.
  - Scope Steam settings to the correct account and KeyValues paths.
    Add --account for an explicit local account selection.
  - Preserve quoted launch data and game arguments. Withhold suggestions
    for unsupported syntax, file lists and ambiguous EXCEPT settings.
  - Use coherent device IDs and input parent records. Limit sysfs lookups
    to matching event paths. Saved dumps use sysfs only with --sysfs.
  - Require complete SDL probe output and a baseline for every target.
  - Add offline regression tests, usage examples and source references.
  - Preserve the earlier release notes below as a historical record.
    Refer to the current README for evidence limits and exit behavior.


1.10.0 (2026-11-26)
-------------------

  - proton: read proton-cachyos's mode variables from the session as well;
    an exported PROTON_USE_SDL=1 passed while the hint was deleted
  - proton: count PROTON_ADD_CONFIG options, keep STEAM_COMPAT_CONFIG
    tokens as written and credit a session PROTON_NO_STEAMINPUT=1
  - proton: wayland mode deletes the hint only with WAYLAND_DISPLAY set;
    without it the env filter row warns instead of failing
  - debug: log the proton-cachyos modes the config check derives
  - readme: Wayland condition, session sources, Python 3.15 tested,
    ASCII tables follow stdout's encoding


1.9.0 (2026-10-29)
------------------

  - proton: find proton-cachyos's steam-APPID-VERSION.log, newest first;
    --proton-log exited 5 on every proton-cachyos 11.0-20261014 run
  - steam: credit proton-cachyos's Steam Input drop only to
    PROTON_NO_STEAMINPUT=1, the one value winebus tests
  - hint: keep the session's inherited pairs in HINT= and name them in a
    session hint INFO row; coverage still reads the launch options only
  - code: split build_parser and report_json under 50 lines; ship a
    ruff.toml so ruff check runs clean
  - readme: session hint row, versioned Proton log, winebus row wording


1.8.0 (2026-09-28)
------------------

  - steam: compare /proc comm names as bytes; a process name that is not
    UTF-8 ended the default run with a traceback
  - udev: read sysfs names as UTF-8 with replacement; a truncated multibyte
    name raised instead of printing U+FFFD
  - udev: accept 1-4 hex digits per id; -1 printed as -001 and fffff
    overflowed the 16-bit pair
  - udev: sort nodes without int(); a superscript digit or a 5000-digit
    node number raised
  - udev: the debug line says ids=mixed when sysfs gave one of the two ids;
    udevadm stderr is cut to its last 200 characters
  - steam: a loginusers.vdf key must be 1-20 ASCII digits; a superscript
    digit or a 5000-digit key raised
  - steam: the HINT line keeps the quotes of an EXCEPT value, so shell
    characters inside it stay quoted
  - steam: the Proton env filter row names the settings that turn sdlinput
    on, and says set, not add, for PROTON_NO_STEAMINPUT=0
  - runtime: label Wine's own HID mouse and keyboard (845e:0001, 845e:0002)
    wine-mouse and wine-keyboard instead of joystick
  - runtime: the Valve Proton PASS row says the build keeps the hint; a log
    mtime outside datetime's range prints ? instead of raising
  - usage: --appid takes 1 to 4294967295 in ASCII digits, --timeout at most
    86400, path options a non-empty value; each used to raise or guess
  - main: --help works under python -OO; files and child output decode as
    UTF-8 whatever the locale
  - dry-run: stop at a missing Steam root instead of printing None/ paths;
    a log candidate counts only as a regular file, as in a real run
  - debug: log the compat tool, blacklist, controller.txt sightings,
    running state and each Proton log candidate
  - docs: README: option limits, empty values, --debug scope, JSON exposed
    labels, env filter fixes, probe interpreter, table padding


1.7.0 (2026-09-26)
------------------

  - log: a closed or full stderr drops diagnostics instead of ending the
    run; 2>&1 | head exited 120 or 0 where the verdict was 1
  - main: a stdout error other than a closed pipe, such as a full disk, is
    reported on stderr instead of a traceback; the exit code stands
  - probe: no empty debug line for the child's final newline


1.6.0 (2026-09-26)
------------------

  - udev: split records on newlines only; a device name holding U+2028 or
    another line separator could smuggle a property into its own record
  - udev: a udevadm that cannot be executed exits 3 with a message
  - probe: escape newlines in device names, so a name cannot forge a DEV
    line; a child that cannot start is a SKIP, not a traceback
  - output: escape bidi overrides, zero-width marks and U+2028 in the report
    and diagnostics; Thai vowel signs and enclosing marks take no column
  - main: a reader that closes the pipe early keeps the exit code; FAIL and
    --json errors used to exit 0


1.5.0 (2026-09-26)
------------------

  - output: escape control characters in the report too; a device name or
    log line could drive the terminal through the tables
  - output: size table cells in terminal columns, so wide characters keep
    the borders aligned; a cut cell ends in an ellipsis
  - output: draw ASCII tables when the locale cannot encode box drawing
  - output: the text report no longer raises with stdout closed
  - usage: with stderr closed, usage text no longer lands on stdout
  - json: a run that exits 3, 4 or 5 still prints one object, with exit
    and error
  - probe: the child prints device names with escapes; a name outside a
    legacy locale's charset killed it and the row blamed libSDL2
  - steam: decode KeyValues escapes such as \t; a tab-separated assignment
    merged into the hint token and fell out of the HINT line
  - steam: name the expanded Steam roots when none has userdata/
  - runtime: accept the log's directory for --proton-log; tell a trace
    that stayed empty with +hid on from a run without +hid


1.4.0 (2026-09-26)
------------------

  - exec: decode child output with replacement; one invalid UTF-8 byte from
    udevadm or the probe ended the run in a traceback
  - hint: drop flagged pairs from an SDL_GAMECONTROLLER_IGNORE_DEVICES_EXCEPT
    allow-list, which winebus consults before the ignore list
  - probe: run the hinted probe with the hint's own value, not every pair
    written anywhere in the line
  - cli: normalize --appid, so a leading zero still matches Steam's key
  - usage: --help names every cause of exits 3, 4 and 5
  - log: escape every control character, not only newline, CR and tab; with
    stderr closed, drop the line rather than write it into stdout
  - main: exit cleanly when started with stdout closed; the final flush
    raised AttributeError
  - output: print undecodable path bytes as escapes instead of raising


1.3.1 (2026-09-26)
------------------

  - hint: the last assignment ahead of %command% wins, as in a shell; flag
    a value that holds no 0xVID/0xPID pair
  - probe: report SKIP, not PASS, when the hinted run fails or times out;
    drop SDL_GAMECONTROLLER_IGNORE_DEVICES_EXCEPT from both runs
  - proton: model proton-cachyos modes exactly, STEAM_COMPAT_CONFIG first,
    then each option variable; match logged option names exactly
  - runtime: count a logged pair as flagged when its vendor is in --vendors,
    so a run made in another connection mode still fails
  - runtime: an I/O error while reading the Proton log exits 5 with a
    message instead of a traceback
  - log: escape backslash, quote, newline, CR and tab so every diagnostic
    stays on one line
  - paths: expand ~ without raising when HOME is unset and the uid has no
    passwd entry; read an unreadable parent directory as absent
  - cli: reject vendor ids above ffff and a non-finite --timeout; --hint
    honors --json; --dry-run --json lists its writes, none
  - output: disable color for TERM=dumb; sort device nodes numerically
  - license: add the MIT LICENSE; SPDX header and copyright line in the script


1.3.0 (2026-09-26)
------------------

  - hint: keep %command% when merging into launch options that had none;
    Steam appended the whole line as game arguments
  - hint: decide coverage with winebus's case-insensitive 0x%04x/0x%04x
    needle; unpadded tokens no longer count
  - hint: parse quoted values holding spaces; an allow-list (_EXCEPT) wins;
    an assignment after %command% is a game argument
  - hint: warn about @file values, which only SDL reads, and 0X prefixes,
    which only winebus reads
  - proton: detect proton-cachyos deleting the hint in its sdlinput and
    wayland modes, from CompatToolMapping and from the log's Options line
  - proton: start a session only at a separator followed by "Proton:"; the
    log header sits between two separators
  - runtime: name a missing +hid channel from the log's Effective WINEDEBUG
  - steam: parse Linux controller.txt, where "type:" follows "Local Device
    Found" on the next line
  - steam: report the compat tool; credit proton-cachyos PROTON_NO_STEAMINPUT
  - main: flush stdout inside the EPIPE handler; Python 3.14 exited 120


1.2.0 (2026-09-26)
------------------

  - runtime: add --proton-log, which proves from winebus trace:hid lines
    whether the game was given a flagged device or a Steam Input pad
  - cli: add --dry-run, listing every step with resolved paths
  - steam: pick the MostRecent account from loginusers.vdf, else the only or
    the newest localconfig.vdf; note a running Steam client
  - detect: flag names that contain keychron or lemokey
  - udev: run udevadm with SYSTEMD_COLORS=0 and strip ANSI from P: lines


1.1.0 (2026-09-26)
------------------

  - main: exit only from the entry point; one CheckError carries the code
  - exec: run children without a shell, stdin closed, bounded by --timeout
  - hint: accept quoted values; read a malformed hex id as 0, not a crash
  - cli: add --timeout, --json and --debug; resolve udevadm to its path


1.0.0 (2026-09-26)
------------------

  - detect: list joystick-class input nodes; flag keyboards and mice by
    vendor (Keychron, Lemokey) and by name
  - check: read an AppID's launch options, Steam Input setting, controller
    blacklist and controller.txt; prove the hint against the host libSDL2
