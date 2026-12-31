# Linux Port Research: AOW4MM on Linux via Proton

> File and line references below predate the move into `aow4mm/`, `tests/` and `tools/`.

Status: research report and implementation plan. This document is the first
commit of a planned series. It changes no behavior. Later commits implement
the design in the order given in section 7, each as an individually
reviewable pull request.

Labels used below: **[Verified]** means confirmed from source code, vendor
documentation, or a cited primary source. **[Inferred]** means reasoned from
verified facts but not directly observed. **[Empirical]** means the claim can
only be settled on a real Linux machine with the game installed; section 8.3
lists the exact checks.

## 1. Objective and scope

Age of Wonders 4 (Steam app 1669000) has no native Linux build and none is
planned **[Verified]**. On Linux it runs under Proton, inside a Wine prefix
managed by Steam. AOW4MM is a Python/PySide6 application and can run
natively on Linux; only the game needs Proton.

Objective: a native Linux build of AOW4MM whose functionality parallels the
Windows build:

- Discover the game, Workshop content, and the Paradox data directory
  (inside the Proton prefix) without manual configuration in the common
  case, with the existing manual folder override as fallback.
- Scan local and Workshop mods, including ACP/RPK package analysis,
  thumbnails, conflicts, and dependency resolution, exactly as on Windows.
- Manage playlists, sync them with Paradox launcher playsets in
  `launcher-v2.sqlite`, and write `content_load.json` in the path format the
  game reads inside Wine.
- Launch the game through Proton with a substituted `content_load.json`,
  restore the original after exit, and support the binary-test workflow
  (repeated trial launches with pass/fail verdicts) with the same semantics
  as Windows.
- Clone Workshop mods to local copies, sync Steam metadata, open mod
  folders, and follow Workshop links.
- Ship two Linux run paths: a start script for source installs and an
  AppImage for a self-contained download (section 6).

Non-goals and constraints:

- Windows behavior must not change. Every platform branch is additive; the
  existing test suite must pass unmodified against the Windows code path.
- The manager itself never runs inside Wine or the game prefix. Running a
  Windows build of the manager under Proton (the pattern some other mod
  managers use) is explicitly rejected: the codebase is portable Python/Qt,
  and a native manager avoids coupling to prefix internals.
- No new network behavior. Steam metadata sync stays as it is.
- Flatpak and Snap Steam installs are discovery targets, not separate
  ports. The manager is not itself packaged as a Flatpak in this series.

## 2. Current state

### 2.1 What the code assumes today

The application is roughly 3,500 lines of Python across `app.py`,
`desktop.py`, `widgets.py`, `folders.py`, `playlist_dialog.py`,
`manager.py`, `library.py`, `locations.py`, `playsets.py`, `steam.py`, and
`i18n.py`, plus 81 unit tests. Its only third-party dependency is
PySide6-Essentials 6.12.1 (`requirements.txt`); everything else is the
Python standard library **[Verified]**.

Windows assumptions, by location **[Verified]**:

| Assumption | Where | Linux consequence |
|---|---|---|
| Steam path from registry, Program Files fallback | `locations.py:50-61` | No registry; roots are fixed XDG-style paths |
| Documents via `SHGetFolderPathW`, OneDrive fallbacks | `locations.py:28-47` | Documents dir is inside the Proton prefix |
| Game-running check via `tasklist.exe`, `CREATE_NO_WINDOW` | `manager.py:210-214` | Both fail on Linux; needs `/proc` scan |
| Direct spawn of `AOW4.exe`, `proc.poll()` as exit signal | `manager.py:285-288`, `250-257` | Exe cannot exec natively; wrapper exit is not game exit |
| `content_load.json` paths are host paths, verbatim | `manager.py:272` | Game inside Wine cannot resolve Linux paths |
| `launcher-v2.sqlite` `dirPath` is a host path | `playsets.py:42`, `83-87` | Same translation problem, both directions |
| `os.startfile` to open mod folders | `manager.py:438` | Attribute does not exist on Linux |
| Case-insensitive filesystem: `*.acp`, `*.rpk`, `thumbnail.*`, `mods` | `library.py:174,243,267,283,310`, `desktop.py:735`, `locations.py:109,130,152` | Misses `*.ACP`, `Mods`, `Thumbnail.PNG` on Linux |
| `.venv\Scripts\pythonw.exe` re-exec and launcher | `app.py:12`, `Start AOW4MM.cmd` | `bin/` layout on Linux |
| `ctypes.windll` error dialog | `app.py:88` | Already guarded by `os.name == "nt"` |
| Segoe UI / Georgia fonts | `widgets.py:139-158,245,333` | Font fallback needed; cosmetic only |
| Data directory beside the app (`data/`) | `app.py`, `manager.py` | AppImage mount is read-only; needs XDG data dir |

Parts that are already portable and should not be touched: the ACP/RPK
parsers and conflict analysis (`library.py`), playlist and dependency
logic, the binary-test subset/verdict algorithm (`manager.py:140-207`),
playset diffing and transactional apply (`playsets.py`, apart from path
strings), Steam metadata sync (`steam.py`), i18n, and the Qt UI structure.
The VDF/appmanifest parsing in `locations.py:64-82,118-124` is reusable
unchanged; Steam writes the same formats on Linux **[Verified]**.

### 2.2 Audit summary

A read-only audit of the repository (main and the v0.1 release) found no
malicious elements: the only network destination is
`api.steampowered.com`, contacted only on manual Steam sync; writes are
bounded to the app's own data directory, `content_load.json` (journaled,
backed up, hash-checked, restored), and launcher playsets (transactional,
soft deletes, backup before first synced edit); the release archive matched
its published SHA256 sums, though the executable is unsigned and the build
is not reproducible. The audit also found real bugs, none of them
Linux-specific: corrupt local JSON can cause a startup crash loop with no
recovery flow; the ACP parser has a quadratic aliasing denial-of-service (a
crafted 32 KB file took about 15 seconds); refresh/sync work on a worker
thread races unsynchronized playlist edits and game launch, with no cancel;
the source launcher never upgrades an existing venv; Steam sync has no
response size cap and records a "checked" timestamp even on total failure;
an enabled clone plus its enabled Workshop original is not blocked at
launch; the portable exe carries roughly 11 MiB of unused Qt payload. These
are tracked as the independent bug-fix track in section 7.3, deliberately
kept out of the port commits.

## 3. Target architecture

### 3.1 Module split

Two new modules; existing modules gain platform branches only at the seams
listed in section 2.1.

`winepaths.py` (new, pure, no I/O beyond reading one directory):

- Parses a prefix `dosdevices/` directory into a drive map
  (`c:` -> `<prefix>/drive_c`, `z:` -> `/`, plus any custom mappings).
- `to_wine(host_path) -> str`: longest-prefix match of the host path
  against drive targets; prefer `C:` for in-prefix paths, else `Z:`; emit
  backslash-separated drive paths (`C:\users\steamuser\...`,
  `Z:\home\<user>\...`). Never emits `S:` (section 3.4).
- `to_host(wine_path) -> Path | None`: resolves a drive-letter path back
  through the drive map; accepts both slash styles and any drive-letter
  case; returns `None` for unknown drives (including a transient `s:` that
  no longer exists) instead of guessing.
- `basename(wine_path) -> str`: splits on both `/` and `\`. This fixes a
  concrete port bug: `Path("C:\\...\\mods\\Foo").name` on Linux does not
  split on backslashes, so local-mod keys derived in `playsets.py:42`
  would never match library scan keys (`library.py:251`) **[Verified]**.
- Pure functions over an injected drive map, so unit tests need no real
  prefix (section 8.2).

Shelling out to `winepath` was considered and rejected: it may not be
installed, it does not know about Proton's transient drives, and the
dosdevices symlink layout is stable and documented by prior art
**[Verified]**.

`platform_support.py` (new): everything that differs by OS, behind one
interface consumed by `locations.py`, `manager.py`, and `app.py`:

- `steam_roots()`, `discover_install()` (section 3.2).
- `launch_game(install, args) -> LaunchHandle` and
  `game_pids(install) -> set[ProcessId]` (sections 4 and 5).
- `open_folder(path)`, `open_workshop_page(workshop_id)`.
- `data_dir()`: beside-the-app on Windows and for source installs;
  `$XDG_DATA_HOME/aow4mm` (default `~/.local/share/aow4mm`) when running
  from an AppImage or when the install directory is not writable.
- Windows implementations wrap the current code paths unchanged.

`Install` record (dataclass, produced by discovery, passed explicitly
instead of re-deriving paths):

```python
@dataclass(frozen=True)
class Install:
    steam_root: Path          # root that owns the library below
    library: Path             # <library>/steamapps
    game: Path                # .../common/Age of Wonders 4
    workshop: Path            # .../workshop/content/1669000
    compatdata: Path | None   # .../compatdata/1669000 (Linux only)
    prefix: Path | None       # compatdata/pfx (Linux only)
    documents: Path           # Paradox data dir (host path)
    local_mods: Path          # documents/mods or documents/Mods as found
    proton: Path | None       # assigned Proton build dir (Linux only)
    drives: DriveMap | None   # parsed dosdevices (Linux only)
```

On Windows `compatdata`, `prefix`, `proton`, and `drives` are `None` and
path translation is the identity, which keeps the Windows write paths
byte-identical to today.

### 3.2 Discovery on Linux

Steam roots to probe, canonicalized and deduplicated **[Verified]**:

- `~/.local/share/Steam` (native; `~/.steam/steam` is usually a symlink to
  it, so canonicalize before deduping).
- `~/.var/app/com.valvesoftware.Steam/.local/share/Steam` (Flatpak).
  One guide instead gives `~/.var/app/com.valvesoftware.Steam/data/Steam`;
  probe both candidates **[Empirical]**.
- `~/snap/steam/common/.local/share/Steam` (Snap).

For each root, libraries come from the existing `steam_libraries()` parser
(`libraryfolders.vdf`, both locations, both formats). The game library is
the one whose `appmanifest_1669000.acf` yields an `installdir` with
`AOW4.exe` present, falling back to `common/Age of Wonders 4`, exactly as
`discover()` does today.

The Paradox data directory is inside the prefix **[Verified]**:

```
<library>/steamapps/
  common/Age of Wonders 4/AOW4.exe        (+ launcher-se/Paradox Launcher.exe)
  workshop/content/1669000/<workshopid>/
  workshop/appworkshop_1669000.acf
  compatdata/1669000/
    pfx/
      drive_c/users/steamuser/Documents/Paradox Interactive/Age of Wonders 4/
        launcher-v2.sqlite  content_load.json  game_data.json
        Config/  Logs/  mods/ (or Mods/)
```

Rules:

- Proton prefixes live in the same library as the game **[Verified]**, but
  after a library move the prefix can lag in the previous library, so probe
  the game library first, then every library, for
  `compatdata/1669000/pfx` **[Verified]**.
- The in-prefix Windows user is always `steamuser` **[Verified]**.
- `documents` is validated with the existing `valid_documents()` markers.
  If `launcher-v2.sqlite` is absent (launcher never run, or bypassed),
  linked/sync mode degrades to unlinked exactly as it does today when the
  file is missing (`manager.py:316`); the manager writing
  `content_load.json` itself is what makes launcher bypass viable
  **[Inferred]**.
- Manual override (`folders.json`, folder picker) keeps working and wins
  over discovery, as today. On Linux the picker additionally accepts a
  prefix or compatdata directory and derives the rest.
- Do not confuse this layout with native-Linux Paradox games, which use
  `~/.local/share/Paradox Interactive/<game>/`. AoW4 under Proton uses
  none of those paths **[Verified]**.

### 3.3 Path translation boundaries

Internal state stays host paths everywhere. Translation happens at exactly
two boundaries, both through `winepaths`:

1. Writing `enabledMods` paths in `content_load.json`
   (`manager.py:272`). Windows form is absolute drive paths,
   backslash-separated **[Verified]**. Expected Proton forms
   **[Inferred, Empirical check 8.3.3]**: Workshop mods as
   `Z:\home\<user>\...steamapps\workshop\content\1669000\<id>`, local mods
   as `C:\users\steamuser\Documents\Paradox Interactive\Age of Wonders 4\mods\<name>`.
   Prior art (Irony Mod Manager) serializes Proton mod paths with forward
   slashes (`C:/`, `S:/`), suggesting the game accepts both; backslash
   form matching the Windows example is the default, forward slash is a
   test variant.
2. Reading and writing `dirPath` in `launcher-v2.sqlite`
   (`playsets.py:42,83-87`). Incoming values are translated to host paths
   for existence checks and canonical comparison against scanned mods
   (drive letter, slash style, and case normalized), or every sync reports
   divergence. Outgoing values in `register()` are the translated Wine
   path, or the Paradox launcher sees a `dirPath` it cannot resolve.

### 3.4 The Proton `S:` game drive hazard

Proton 10 adds a `dosdevices/s:` mapping to the game's steamapps directory
for allowlisted titles; Proton 11 / Experimental enables it unconditionally
**[Verified]**. The mapping is created at launch and removed on exit. For
Paradox titles this makes every Workshop mod appear twice and can make the
engine mount all installed Workshop items regardless of playset
**[Verified for another Paradox title; Empirical for AoW4]**.

Port rules: never serialize `S:` paths; treat incoming `S:` dirPaths as
aliases of the corresponding Workshop host path when comparing; document
the `PROTON_SET_GAME_DRIVE=0 %command%` launch option for users who
observe double-mounting.

### 3.5 Case-sensitivity fixes

Windows hides case bugs; Linux exposes them. Fixes, all safe on Windows:

- Extension matching becomes case-insensitive everywhere: `*.acp`,
  `*.rpk`, `thumbnail.*` (`library.py:174,267,283,310`,
  `desktop.py:735`, `locations.py:109,130,152`). Implement one helper
  (`iter_files(folder, ".acp")` matching on `suffix.casefold()`) rather
  than scattering glob patterns; `Path.glob` case sensitivity is
  platform-dependent and must not be relied on.
- Local mods directory: accept `mods` or `Mods`, prefer whichever exists,
  create `mods` when neither does. Which case the launcher creates inside
  the prefix is **[Empirical]**; Windows guides say `Mods`, current code
  scans `mods`.
- `Content` directory and other fixed names: resolve case-insensitively
  against the actual directory listing instead of assuming.
- Local-mod identity keys stay casefolded (`local:<name>`), matching
  current behavior; two local folders differing only by case are distinct
  on Linux but collide in the key space. Detect and warn rather than
  silently merging **[Inferred]**.
- Clone target naming and reserved-name checks: Windows reserved names
  (CON, PRN, AUX, NUL, COM1...) remain rejected for local clones, because
  the clone lives inside the prefix and is read by Windows code.


## 4. Launch design

Three routes were evaluated. The research produced one disagreement: the
closest architectural precedent (a native Linux Paradox playset manager)
launches through Steam, while the launch-mechanism analysis recommends
direct Proton invocation. This section resolves that disagreement.

**Steam-native launch is a first-class supported configuration.** AoW4
has no Linux build; it runs on Linux because Steam supports it through
Steam's own Proton translation layer, and that native Steam launch path
must keep working flawlessly alongside the manager. Concretely: the
manager must coexist with launching the game through the Steam client,
Paradox launcher included, without corrupting playset or
`content_load.json` state, and must detect a Steam-launched game
instance as busy. Direct Proton launch (Route A) must use the Proton
build Steam assigned to app 1669000 by default, meaning Steam's own
Proton inside the Steam Linux Runtime, so manager launches behave like
Steam launches; GE-Proton and other custom builds are user overrides,
tested in addition and never required. If direct launch cannot match
Steam-native behavior for some feature (overlay, cloud sync, DLC
entitlement), that gap must be documented in the UI and README, and the
applaunch path (Route C) must be kept working so the Steam-native
route is always available. Route C being a fallback applies only to
manager-initiated binary-test trials; it does not demote Steam-native
launch as a supported way to play.

### 4.1 Route A: direct Proton invocation (primary)

```
STEAM_COMPAT_DATA_PATH=<library>/steamapps/compatdata/1669000 \
STEAM_COMPAT_CLIENT_INSTALL_PATH=<steam root> \
SteamAppId=1669000 SteamGameId=1669000 \
<proton>/proton run <game>/AOW4.exe [--continuelastsave]
```

Verified from Proton source **[Verified]**: `STEAM_COMPAT_DATA_PATH` is
mandatory and the prefix is `$STEAM_COMPAT_DATA_PATH/pfx`;
`STEAM_COMPAT_CLIENT_INSTALL_PATH` is read for drive setup;
`SteamAppId`/`SteamGameId` select per-game workarounds; the proton script
blocks in `subprocess.call` on the Wine invocation and exits with its
return code, so the child handle is a real (if not sufficient) exit
signal.

Design points:

- Use the Proton build Steam assigned to app 1669000: read
  `CompatToolMapping` in `<steam root>/config/config.vdf` (per-app entry,
  global fallback), resolve the name across `compatibilitytools.d` in all
  roots, `/usr/share/steam/compatibilitytools.d`, and
  `steamapps/common/Proton*`, handling internal-name to directory
  mismatches (`proton_experimental` vs `Proton - Experimental`). Allow a
  manual override in settings. Using the assigned build matters because
  the prefix was created and upgraded by that build **[Inferred]**.
- Pre-check that the Steam client is running and refuse with a clear
  message otherwise. `SteamAPI_Init` fails without the client
  **[Verified]**, and `SteamAPI_RestartAppIfNecessary` can hijack a direct
  launch back through Steam into the Paradox launcher **[Inferred]**.
  With the client running and `SteamAppId` set, a direct launch in the
  game's own prefix should still reach the client through Proton's
  lsteamclient bridge for DLC ownership and Workshop state **[Inferred,
  Empirical]**.
- Verb choice is an open question **[Empirical]**: `run` performs
  game/Steam drive setup that `waitforexitandrun` skips, while
  `waitforexitandrun` first waits for any previous prefix session to exit
  (`wineserver -w`). Steam itself uses `waitforexitandrun`. Because mod
  paths in `content_load.json` reference mapped drives, drive-setup
  correctness is the deciding factor; both verbs are tested in 8.3.6 and
  the choice is recorded in the launch commit.
- Known costs, all **[Empirical]**: Steam overlay, achievements, and
  playtime tracking may not engage; Steam Cloud sync is driven by the
  client tracking an app session, so direct launches may not sync saves
  and could produce a conflict prompt on the next Steam launch. Irony Mod
  Manager's optional `steam_appid.txt` generation exists for exactly this
  tracking gap and is a candidate mitigation, off by default. DLC
  entitlement may need periodic revalidation through the launcher; the UI
  should note "launch via Steam occasionally" rather than letting missing
  DLC surface mid-binary-test **[Inferred]**.

### 4.2 Route B: umu-launcher (optional backend)

`umu-run` runs Windows games through Proton outside Steam, reproducing the
Steam Runtime container (pressure-vessel) that bare Proton invocation
lacks **[Verified]**. Form: `WINEPREFIX=<prefix> GAMEID=<id>
PROTONPATH=<dir> umu-run <game>/AOW4.exe`. It is packaged on Arch/CachyOS
**[Verified]**.

Trade-off: runtime-container fidelity and protonfixes, against an external
dependency and a runtime download on first use. Decision: optional backend,
used when installed and selected in settings, same prefix, same session
state machine. It must point at Steam's existing
`compatdata/1669000/pfx`; a separate prefix would diverge saves, settings,
and `content_load.json` **[Verified as a general rule]**.

Acceptance findings (real-machine validation, 2026-12-29) — known issues
while these hold: the game starts under umu and loads the substituted
config, but exits within ~7 seconds without reaching the menu and the
Steam client then auto-launches the Paradox launcher (a
SteamAPI_RestartAppIfNecessary-style hijack back through Steam). umu's
Proton also upgraded the prefix and added `w:` (/mnt) and `x:`
($HOME) dosdevices links, after which the manager's longest-prefix drive
matching serializes Workshop paths as `X:\.local\share\...` instead of
`Z:\home\...` (still valid; the game loads `X:` paths). The session state
machine handled both cases correctly (restore byte-identical, no verdict
asked for the never-started case). Until upstream resolves the hijack,
umu should be treated as experimental **[Verified]**.

### 4.3 Route C: `steam -applaunch 1669000` (fallback only)

The precedent for this route is real: at least one native Linux Paradox
manager writes the playset, then starts the game through Steam. For
AOW4MM it is disqualified as the primary route for four reasons:

1. AoW4's Steam launch target is the Paradox launcher
   (`launcher-se/Paradox Launcher.exe`), not `AOW4.exe` **[Verified]**.
   Trailing `-applaunch` arguments land on the launcher; whether it
   forwards `--continuelastsave` is unknown **[Empirical]**. The Windows
   build bypasses the launcher on purpose.
2. The launcher owns playset state and may rewrite `content_load.json`
   from its own playset when Play is pressed, clobbering the substituted
   trial config **[Inferred, Empirical]**. A playset-writing manager does
   not care, because it writes what the launcher would write. AOW4MM's
   binary test substitutes configs the launcher does not know about, so
   this risk is specific to this application and decisive.
3. If Steam is already running, the forwarding `steam` command returns
   immediately **[Verified]**; there is no child exit signal and no exit
   code, only process watching.
4. Every binary-test trial would cost an extra launcher interaction,
   breaking the trial loop's ergonomics even if semantics held.

Resolution: direct Proton (Route A) is primary because it preserves the
Windows semantics the session and binary-test mechanisms were built on:
manager owns `content_load.json`, game exe receives arguments directly,
child process blocks. Route C remains a labeled fallback for users whose
direct launch fails, with degraded binary-test semantics stated in the UI.
A fourth route, a custom compatibility tool that intercepts Steam's launch
and redirects the launcher exe to `AOW4.exe` (the Mod Organizer 2 Linux
pattern), keeps Steam tracking/cloud/overlay but modifies the user's Steam
configuration and carries a large review burden; it is parked unless
direct launch fails the empirical checks.

### 4.4 Opening folders and links

- `os.startfile` becomes Qt `QDesktopServices.openUrl(QUrl.fromLocalFile)`
  with an `xdg-open` subprocess fallback.
- `steam://url/CommunityFilePage/<id>` goes through the
  `x-scheme-handler/steam` MIME handler, which is broken or missing on
  some systems **[Verified]**. Try the handler, and offer an https
  fallback (`steamcommunity.com/sharedfiles/filedetails/?id=<id>`) in
  settings. Flatpak Steam registers its own handler **[Empirical]**.

## 5. Binary-test and session porting

This is the part of the port that must be most careful. The binary test
repeatedly launches trial mod subsets, waits for the game to exit, and
asks for a pass/fail verdict; a wrong exit edge either restores
`content_load.json` under a running game or wedges the manager in a
permanent busy state.

### 5.1 What does not change

Platform-independent, do not touch: subset selection and verdict
bookkeeping (`manager.py:140-207`), trial ordering, the journal format's
core fields (original bytes base64, target path, payload hash), backup
creation, hash-checked restore with external-change detection
(`manager.py:232-248`), and the desktop trial dialog flow. The port
changes only how "the game is running" is determined and how the game is
spawned.

### 5.2 The three coupled seams

1. **Spawn** (`manager.py:285-288`): direct `Popen([exe])` becomes the
   section 4 backend command. The child is a wrapper (proton script,
   umu, or steam shim), not the game.
2. **Busy/exit detection** (`manager.py:210-214,250-257`): `tasklist.exe`
   plus `proc.poll()` becomes a `/proc` scan. Wrapper exit alone is never
   sufficient: the Proton bridge process could in principle exit while
   the game lives on **[Inferred]**, and under the applaunch fallback the
   wrapper exits immediately by design **[Verified]**.
3. **Journal recovery** (`manager.py:225-257`): on manager restart with a
   journal present, current code restores if the game is not running. On
   Linux "not running" must mean the same scan says so, and the journal
   must carry enough state to resume a trial (below).

Because seams 1 and 2 define each other's semantics, launch, process
detection, and the session state machine land as one commit (C6 in
section 7). Splitting them would create intermediate states where restore
can fire under a running game.

### 5.3 Process identity

`pgrep -f AOW4.exe` alone is fragile: it matches the manager's own argv,
shells, and editors, and proves nothing about prefix or user. The scan
instead **[Inferred design]**:

- Iterates `/proc/<pid>/cmdline` (NUL-separated) for `AOW4.exe` as a path
  component.
- Confirms identity via `/proc/<pid>/environ` containing the expected
  `STEAM_COMPAT_DATA_PATH` or `WINEPREFIX`, and matching uid. This
  disambiguates multiple prefixes, installs, and users.
- Records `(pid, starttime)` from `/proc/<pid>/stat` so PID reuse across
  a long binary-test session cannot resurrect a dead trial.
- Distinguishes the game from `Paradox Launcher.exe`, `wineserver`,
  `services.exe`, the Proton `steam.exe` bridge, and pressure-vessel
  wrappers. Wineserver presence is a session marker, never a game-alive
  signal: it can outlive the game or persist for other prefix processes.
- Exact cmdline shapes under Proton are **[Empirical]** (check 8.3.5);
  matchers are finalized against captured process trees, not guessed.

### 5.4 Session state machine

States: `idle -> starting -> running -> exited -> idle` (restore on the
`exited` edge, exactly once).

1. **Pre-launch snapshot.** Scan for game PIDs; refuse to launch if any
   exist (parity with current `busy()`), unless the journal shows they
   belong to our own recoverable session. Write the journal before
   substituting `content_load.json`, as today, extended with: backend,
   phase (`starting`), `started: false`, snapshot PIDs, trial identity.
2. **Starting.** Spawn the backend; keep the child handle. Poll the scan
   (about 1s) for a new game PID not in the snapshot. Startup grace is
   generous (default 180s, configurable): first-run prefix setup, shader
   compilation, and Steam updates can delay appearance **[Inferred]**.
   On first sighting, set phase `running`, `started: true`, record
   observed `(pid, starttime)` pairs in the journal.
3. **Running.** Poll until the observed PID set is empty. Exit requires
   the set empty on consecutive scans (debounce, default 3 scans over
   about 3s) **and** (child exited or a short grace elapsed), so a
   transient scan miss or a respawning child process cannot trigger
   restore. Then restore once via the existing hash-checked path.
4. **Never-started.** Startup grace expires with no PID ever observed:
   restore, report a launch failure, and do **not** ask for a binary-test
   verdict. A trial that never ran carries no information.
5. **Started-then-exited.** However fast, this is a trial outcome: ask
   the verdict. Crash vs clean exit is distinguishable only via backend
   exit code, and Wine exit codes are murky; restore behavior is
   identical either way, exit code is used for messaging only.
6. **Manager restart with journal.** Rescan. Game PID alive: resume
   `running` and restore pending verdict state. No PID and
   `started: true`: treat as exited, restore, ask verdict. No PID and
   `started: false`: treat as never-started, restore, no verdict.
   Journal target mismatch keeps current behavior
   (`manager.py:225-230`).

### 5.5 Failure modes and escape hatch

- **Early restore** (restore while game running): the game may re-read or
  rewrite `content_load.json`, and the trial result is silently wrong.
  Prevented by the debounce plus child/grace conjunction in step 3, and
  by never gating on wineserver or wrapper exit alone.
- **Stuck busy** (game gone, manager waits forever): prevented by
  PID+starttime identity (a reused PID does not count as alive), by the
  never-started timeout, and by treating journal recovery as authoritative
  on restart.
- **Launcher phase under applaunch fallback:** launcher running, game not
  yet spawned, must count as busy for duplicate-launch purposes, and
  closing the launcher without playing is never-started, not a verdict.
- **Manual escape hatch:** a "game has exited / restore now" action in
  the trial dialog, behind a confirmation, for any state the machine
  cannot resolve (hung prefix, scan blindness under `hidepid`, exotic
  Proton builds). It performs the same hash-checked restore and records
  the verdict as manual. The Windows build has no equivalent because
  `tasklist` plus `poll()` cannot wedge this way; Linux needs it.


## 6. Packaging: two Linux paths

Why a venv exists at all: PySide6 is not part of the Python standard
library, and the UI is written in Qt widgets, signals, stylesheets, and
SVG icons. Python's bundled GUI toolkit is tkinter, which would be a
second application, not a port. So PySide6 must be installed somewhere:
system packages, a venv, or inside an AppImage. Those are the two paths
below (the venv is a fallback inside path A, not a third path).

### 6.1 Path A: start script (source install)

`start-aow4mm.sh`, the Linux counterpart of `Start AOW4MM.cmd`, resolving
an interpreter in this order:

1. **System Python with distro PySide6.** On Arch/CachyOS, `pacman -S
   pyside6` provides PySide6 6.12.1, matching the `requirements.txt` pin
   **[Verified at time of writing; re-check at implementation]**. If
   `python3 -c "import PySide6.QtWidgets"` succeeds and the version
   satisfies the pin, run `app.py` directly. No venv, nothing installed.
2. **uv-managed venv.** If `uv` is present, `uv run` / `uv sync` against
   a `pyproject.toml` pinning PySide6-Essentials, in an isolated project
   venv. This is the preferred fallback: reproducible, no system
   pollution.
3. **Stdlib venv.** `python3 -m venv .venv` plus
   `pip install --only-binary=:all: -r requirements.txt`, mirroring the
   Windows launcher.

PEP 668 note: pip-installing into system Python is blocked on Arch
(externally-managed environment), correctly. The script must never suggest
`--break-system-packages`; options 2 and 3 exist precisely to avoid it.

Venv version-check fix (shared with bug-fix B4): the current Windows
launcher installs only if `QtWidgets.pyd` is missing, so an existing venv
never receives a changed pin **[Verified]**. Both launchers should compare
the installed PySide6 version against `requirements.txt` (for example via
`importlib.metadata`) and reinstall on mismatch. The Linux script ships
with the check from the start; the Windows `.cmd` fix is its own
independent commit.

`app.py` re-exec logic (`app.py:12`) becomes platform-aware:
`.venv/bin/python` on Linux, `.venv\Scripts\pythonw.exe` on Windows, and
no re-exec when the current interpreter already imports a satisfying
PySide6 (path A option 1).

### 6.2 Path B: AppImage (self-contained)

Build: PyInstaller **onedir** (not onefile: faster startup, no temp
extraction, and the prune step below operates on real files), then prune,
then `appimagetool` with a desktop entry and icon. The build script is
Linux-only and separate from `build_portable.py`; the Windows portable
build is untouched.

Runtime rules:

- The AppImage mount is read-only, so the data directory moves to
  `$XDG_DATA_HOME/aow4mm` (section 3.1). First run migrates an existing
  beside-the-app `data/` if one is found next to the AppImage file.
- `--smoke-test` (existing in `app.py`) must pass inside the AppImage:
  it already exercises the packaged runtime against scratch data without
  touching game data.
- Wayland and X11 both supported: keep `libqwayland` and `libqxcb`
  platform plugins; Qt picks per session.

Stripping table. The Windows exe is 38.8 MiB and is not minimal: about
7.3 MiB (compressed) is Qt's software-OpenGL fallback, 2.0 MiB Qt
translations for an app with its own i18n, about 1.1 MiB QtNetwork which
the app never imports, plus unused plugins **[Verified by archive
inspection]**. The AppImage applies the same lessons:

| Payload | Keep / drop | Reason |
|---|---|---|
| QtCore, QtGui, QtWidgets, QtSvg + bindings | keep | Imported; QtSvg renders UI icons |
| QtNetwork | drop | Never imported; Steam sync is `urllib` |
| Qt translations (`*.qm`) | drop | App ships its own locales |
| Platform plugins `libqxcb`, `libqwayland` | keep | X11 and Wayland sessions |
| Platform plugins minimal/offscreen | drop, except offscreen in CI smoke builds | Not user-facing |
| Image formats: jpeg, webp | keep | Mod thumbnails (`library.py:310-312`) |
| Image formats: tiff, gif, icns, ico, tga, wbmp | drop | Thumbnails accept png/jpg/jpeg/webp only; png is built into QtGui |
| SVG icon engine | keep | `ui/*.svg` icons |
| TLS backends, networkinformation, touch/generic plugins | drop | QtNetwork dropped; desktop app |
| Stdlib: tkinter, test, idlelib, lib2to3, pydoc, ensurepip | exclude | Never imported (import scan: about 24 stdlib modules used) |
| Debug symbols in `.so` files | strip | Size only |
| UPX | no | Same rationale as Windows `--noupx`: antivirus heuristics, startup cost |

Expected size: roughly 25-35 MiB depending on the Python and Qt builds
bundled **[Inferred]**, against 38.8 MiB for the current Windows exe.
The floor is QtCore/Gui/Widgets plus Python/OpenSSL; below that requires
dropping Qt, which is out of scope.

Import stripping in code: already minimal. The only third-party import is
PySide6 (QtCore/QtGui/QtWidgets plus the QtSvg icon plugin); all other
imports are stdlib and each is used. There is nothing to cut at the
source level; stripping is a bundle concern only.

## 7. Task graph and commit factoring

Factoring rule: maximize commit independence. Each commit should be
individually pull-requestable off upstream main. Changes that genuinely
rely on each other merge into one commit instead of stacking dependent
commits. Logically independent changes that merely touch the same files
stay separate, with a recommended landing order to minimize conflicts.

### 7.1 Port track

```mermaid
graph TD
    C1[C1 research report] --> C2[C2 winepaths module]
    C1 --> C3[C3 platform support + discovery]
    C1 --> C4[C4 case-sensitive scanning]
    C2 --> C5[C5 path translation wiring]
    C3 --> C5
    C3 --> C7[C7 Linux UI integration]
    C5 --> C6[C6 launch + session + binary test]
    C6 --> C8[C8 start script]
    C6 --> C9[C9 AppImage]
    C7 --> C10[C10 docs + acceptance fixes]
    C8 --> C10
    C9 --> C10
```

| Commit | Scope | Files | Depends on | Independent PR |
|---|---|---|---|---|
| C1 | This report | `docs/linux-port.md` | none | yes |
| C2 | `winepaths.py` pure module + unit tests (fake dosdevices) | new files only | C1 (design) | yes |
| C3 | `platform_support.py`, `Install` record, Linux Steam/prefix discovery, manual-override derivation | `platform_support.py`, `locations.py`, `test_locations.py` | C1 | yes |
| C4 | Case-insensitive extension/dir matching, `mods`/`Mods` | `library.py`, `desktop.py`, `locations.py`, tests | none (benefits Windows too) | yes |
| C5 | Translation wiring: `content_load.json` write, `dirPath` read/write, `S:` aliasing | `manager.py`, `playsets.py`, tests | C2, C3 | no, by design |
| C6 | Launch backends (Proton/umu/applaunch), `/proc` scan, session state machine, journal extension, escape hatch | `platform_support.py`, `manager.py`, `desktop.py`, tests | C3, C5 | no, by design |
| C7 | Open folder/link via XDG, https Workshop fallback, font fallback, XDG data dir | `desktop.py`, `widgets.py`, `app.py`, `manager.py` | C3 | yes after C3 |
| C8 | `start-aow4mm.sh` (system PySide6, uv, venv), `app.py` re-exec | new script, `app.py` | C6 functionally; files independent | yes |
| C9 | AppImage build script, prune step, desktop entry, smoke test | new files only | C6, C7 functionally; files independent | yes |
| C10 | README Linux section, tester acceptance fixes | `README.md`, small fixes | C6-C9 | no |

C5 and C6 are the only genuinely coupled commits, and each is one commit
precisely because its parts rely on each other: translation wiring needs
both the pure module (C2) and discovered prefix paths (C3); launch,
detection, and session semantics define each other (section 5.2). C2, C3,
and C4 can be reviewed and merged in any order. C8 and C9 touch only new
files plus `app.py` re-exec, so they are independent as pull requests even
though they are only useful after C6.

### 7.2 Bug-fix track (independent of the port)

Each item is a standalone pull request off main, in any order, none
blocked on the port track:

| Commit | Scope | Files |
|---|---|---|
| B1 | JSON validation and recovery for playlists/settings/steam/clones state, settings schema included (same load path, one commit) | `manager.py`, `app.py`, tests |
| B2 | ACP parser total-work cap (aliasing denial-of-service), offset deduplication | `library.py`, tests |
| B3 | Refresh-worker race: block edits/launch during sync/scan/clone, add cancel | `desktop.py`, tests |
| B4 | Venv upgrade check in Windows launcher | `Start AOW4MM.cmd`, `app.py` |
| B5 | Steam sync robustness: response size cap, no checked-timestamp on total failure, no partial warning for deleted items | `steam.py`, tests |
| B6 | Enabled clone plus enabled original blocked at launch | `manager.py`, tests |
| B7 | Portable exe size pruning (drop opengl32sw, translations, QtNetwork, unused plugins) | `build_portable.py` |
| B8 | CI workflow (tests on Windows and Linux). LICENSE is the maintainer's decision: an issue, not a PR | new workflow file |

### 7.3 File-overlap and landing order

Logical independence does not prevent merge conflicts. Known overlaps:

- `manager.py`: B1, B6, C5, C6, C7. Land B1 and B6 before C5/C6; they are
  small and the port commits then rebase once.
- `desktop.py`: B3, C4, C6, C7. Land B3 before C6 (trial dialog changes);
  C4 is mechanical and rebases cleanly either way.
- `library.py`: B2, C4. Either order; different functions.
- `app.py`: B1, B4, C7, C8. Land B4 with or before C8 so both launchers
  share the version-check design.
- `build_portable.py` (B7) and the AppImage script (C9) share the prune
  list as knowledge, not code; B7 first lets C9 copy a proven list.
- Journal schema: B1 (state validation) and C6 (journal extension) both
  touch session/state loading. B1 first, C6 extends the validated schema.

Recommended order: C1 first (design review), then B1-B8 and C2-C4 in any
order as review bandwidth allows, then C5, C6, C7, then C8 and C9 in
parallel, then C10 after tester acceptance (section 8.3).


## 8. Testing and acceptance plan

### 8.1 Existing tests

The 81 existing tests must pass unmodified. In particular the Windows code
paths (discovery, launch argument construction, restore) keep byte-level
behavior; platform branches are selected by an injected platform value,
not by scattering `os.name` checks, so Windows behavior is testable from
Linux CI and vice versa. B8 adds CI running the suite on both operating
systems; Qt desktop tests run offscreen.

### 8.2 New unit tests

- **winepaths, fake prefix:** build a temp `dosdevices/` with `c:` and
  `z:` symlinks; assert `to_wine`/`to_host` round-trips for in-prefix,
  Workshop, custom-drive, and outside-all-drives paths; `S:` never
  emitted; incoming `S:` and forward-slash forms resolve or alias
  correctly; `basename` splits both slash styles.
- **Discovery, fake Steam tree:** temp roots for native, Flatpak, and
  Snap layouts; multiple libraries via `libraryfolders.vdf`; game and
  compatdata in different libraries; missing launcher database;
  `mods` vs `Mods`; manual override wins.
- **Session exit edge, fake launcher:** inject a fake backend and a fake
  process scan (scripted PID appearances/disappearances with a fake
  clock). Cases: normal start/exit; never-started timeout (restore, no
  verdict); started-then-crashed (verdict asked); scan flicker during
  running (debounce holds, no early restore); wrapper exits while game
  PID remains (no restore); PID reuse with different starttime (treated
  as exited); manager restart in each phase (journal recovery); escape
  hatch restore.
- **Case globbing:** folders containing `Mod.ACP`, `THUMBNAIL.PNG`,
  `Content/` vs `content/`, `Mods/`; assert scan results equal the
  lowercase equivalents.
- **Translation wiring:** golden-file test that a known mod set produces
  the expected `content_load.json` bytes under a fake drive map, and that
  `dirPath` values in each candidate format read back to the same mod
  keys.

### 8.3 Empirical checklist for the test machine

For a CachyOS machine with AoW4 installed via Steam. Ordered read-only
first. Nothing here has been run yet; port code must not hard-code the
**[Empirical]** items until these return.

**Redaction warning:** the Paradox launcher passes
`--pdx-launcher-session-token` in the game's argv. Redact tokens from any
captured command lines before sharing them.

1. **Steam flavor and libraries (read-only).**
   `ls -ld ~/.local/share/Steam ~/.steam/steam ~/.var/app/com.valvesoftware.Steam/.local/share/Steam ~/.var/app/com.valvesoftware.Steam/data/Steam`;
   `cat <root>/steamapps/libraryfolders.vdf`; per library,
   `cat <library>/steamapps/appmanifest_1669000.acf` (confirm
   `installdir`).
2. **Prefix layout (read-only).**
   `ls <library>/steamapps/compatdata/1669000/pfx/drive_c/users/steamuser/Documents/"Paradox Interactive"/"Age of Wonders 4"/`
   Confirm `launcher-v2.sqlite`, `content_load.json`, `game_data.json`,
   `Config`, `Logs`, and whether the local mods dir is `mods` or `Mods`.
   Also `ls -l .../pfx/dosdevices/` at rest and `cat
   .../compatdata/1669000/config_info`.
3. **Ground-truth path forms (most important).** Enable one Workshop mod
   and one local mod in the Paradox launcher, launch once, quit, then
   capture verbatim: `cat .../"Age of Wonders 4"/content_load.json` and
   `sqlite3 .../launcher-v2.sqlite ".schema mods" "SELECT steamId,
   dirPath, source, status FROM mods LIMIT 20;"`. This settles the
   `content_load.json` format, the `dirPath` format, and the schema in
   one step.
4. **Proton assignment (read-only).**
   `grep -A4 -E '"1669000"|CompatToolMapping' ~/.local/share/Steam/config/config.vdf`;
   list installed builds under `steamapps/common/Proton*`,
   `~/.local/share/Steam/compatibilitytools.d/`, and
   `/usr/share/steam/compatibilitytools.d/`; `command -v umu-run`;
   `pacman -Q | grep -iE 'umu|proton|steam|pyside6'`;
   `xdg-mime query default x-scheme-handler/steam`.
5. **Process tree capture.** During a normal Steam launch, in the
   launcher phase, in game, and after exit:
   `ps -eo pid,ppid,etime,args | grep -iE 'AOW4|Paradox|reaper|wineserver|pressure-vessel'`;
   `pstree -ap` on the reaper; `/proc/<pid>/cmdline` and the
   `STEAM_COMPAT`/`WINEPREFIX`/`SteamAppId` lines of
   `/proc/<pid>/environ` for the game PID. While the game runs, re-check
   `dosdevices/` for a transient `s:` mapping, and check in game whether
   Workshop mods are listed twice (S-drive double-mount).
6. **Launch-route trials.** Each: does it wait for game exit, does
   `--continuelastsave` work, is DLC present in game, does the overlay
   engage, does the next Steam launch show a cloud-sync conflict?
   Direct Proton with `run`, then with `waitforexitandrun` (compare drive
   behavior and mod loading); umu if installed; `steam -applaunch
   1669000 --continuelastsave` (does the launcher forward the argument?
   hash `content_load.json` before and after a launcher Play to test
   whether the launcher rewrites it).
7. **Path-variant matrix.** One mod, back up `content_load.json` first,
   launch per variant, check mod presence in game and in `Logs/`:
   `Z:\...` backslash, `Z:/...` forward slash, `C:\...` local,
   `S:\workshop\content\1669000\<id>`, raw Unix path. If `s:` was
   present, also test `PROTON_SET_GAME_DRIVE=0 %command%`.
8. **Failure-mode trials.** Steam not running plus direct Proton (hijack
   into launcher, or clean failure?); `kill -9` the game mid-trial
   (restore exactly once, verdict still asked); kill the manager
   mid-game and restart (journal recovery, no premature restore); launch
   while the game is already running (refused); close the Paradox
   launcher without playing under applaunch fallback (never-started, no
   verdict); `xdg-open` on a mod folder and on a
   `steam://url/CommunityFilePage/<id>` link.
9. **Packaging trials.** Start script with system PySide6 only, then with
   system PySide6 hidden (uv path), then venv path; AppImage
   `--smoke-test`, then full run on Wayland and X11 sessions; confirm
   data lands in `$XDG_DATA_HOME/aow4mm` and discovery works from the
   AppImage.

**Launch-path test matrix.** Every row is checked for: game starts,
mods load exactly per `content_load.json`, DLC is present, clean exit
with `content_load.json` restored byte-identical, and one full
binary-test trial cycle (substitute, launch, exit, verdict, restore)
where the row supports manager-initiated launch. The Steam-client row
is additionally checked for manager coexistence: the manager reports
busy while the Steam-launched instance runs, refuses to substitute
config under it, and playset/`content_load.json` state is uncorrupted
after exit.

| Row | Launch path | Proton build | Acceptance |
|---|---|---|---|
| 1 | Steam client launch, Paradox launcher included (Steam-native) | Steam-assigned | Must pass flawlessly |
| 2 | Manager direct launch (Route A) | Steam-assigned (Steam's own Proton, Steam Linux Runtime) | Must pass flawlessly |
| 3 | Manager direct launch (Route A) | GE-Proton or other custom override | Additional; failures documented, never blocking |
| 4 | Manager launch via umu (Route B), if installed | Steam-assigned via `PROTONPATH` | Additional; skipped if umu absent |
| 5 | Manager applaunch fallback (Route C) | Steam-assigned | Must keep working; degraded binary-test semantics as documented |

Acceptance: checklist items 1-5 answered and recorded in C5/C6 commit
messages; items 6-9 pass on the test machine; launch-path matrix rows
1 and 2 pass flawlessly and row 5 keeps working, with rows 3-4 run in
addition when the builds are available; existing suite green on
Windows and Linux; a full binary-test run (at least one pass, one fail,
one never-started) completes with correct restore and verdict behavior.

## 9. Open questions and risks

1. **`content_load.json` path format under Proton** (number one unknown).
   Expected `Z:\...` / `C:\...` drive paths **[Inferred]**; no verbatim
   launcher-written example was found in public sources. Settled by
   check 8.3.3. If the game instead accepts Unix paths, translation
   simplifies but the `winepaths` layer remains correct.
2. **`dirPath` format in `launcher-v2.sqlite` under Proton.** Candidates
   include `S:/workshop/...`, `Z:\...`, `C:/...`. Settled by 8.3.3.
   Writing must match the launcher's own format or sync diverges.
3. **Launcher rewrite behavior.** Does pressing Play in the Paradox
   launcher rewrite `content_load.json` from its playset? If yes,
   applaunch fallback can never support binary tests, and users must be
   warned that mixing launcher launches with manager trials resets the
   substituted config. Check 8.3.6.
4. **Direct-launch Steam integration.** Overlay, achievements, playtime,
   cloud sync, DLC entitlement freshness. Worst case is a cloud conflict
   prompt or stale DLC; mitigations are the `steam_appid.txt` option and
   a periodic-Steam-launch note. Checks 8.3.6, 8.3.8.
5. **S-drive double-mount on AoW4 specifically**, and whether app 1669000
   is allowlisted on Proton 10. Check 8.3.5. Mitigation documented in
   3.4.
6. **Flatpak Steam paths** conflict between sources; probe both. Snap
   layout is assumed, not verified. Check 8.3.1.
7. **Launcher health under current Proton.** Historically broken or
   dummy on Linux, reports conflict by Proton version **[Verified
   historically, Empirical currently]**. If the launcher does not run,
   `launcher-v2.sqlite` may be absent or stale and sync mode degrades;
   the manager must remain fully usable unlinked.
8. **Proton verb choice** (`run` vs `waitforexitandrun`) and drive-setup
   consequences. Check 8.3.6.
9. **umu prefix sharing.** Pointing umu at Steam's compatdata prefix is
   required for consistency, but two managers of one prefix is a real
   concern; verify no prefix upgrade/downgrade churn when alternating
   Steam and umu launches. Check 8.3.6.
10. **No LICENSE file** for the application code (Qt/PySide notices are
    included). Contributing a multi-commit series implies a license
    grant; the maintainer should be asked to add a license before or
    alongside C1. This is a process risk, not a technical one.
11. **Divergence between manager launch and Steam-native launch.**
    Steam launches AoW4 inside the Steam Linux Runtime container with
    the Proton build it assigned; a bare direct Proton invocation runs
    outside that container, and a GE-Proton override is a different
    build again. Any of these can diverge in libraries, drive setup,
    overlay/cloud/DLC behavior, or prefix state, and alternating Proton
    builds against one prefix invites upgrade/downgrade churn in
    `compatdata/1669000`. Mitigations: default to the Steam-assigned
    build (section 4), treat custom builds as overrides, document any
    feature gap against Steam-native behavior, and gate acceptance on
    the launch-path matrix in section 8.3. Checks 8.3.4, 8.3.6.

## 10. Sources

Game and launcher on Linux:

- Paradox FAQ, no Mac/Linux plans: https://www.paradoxinteractive.com/games/age-of-wonders-4/news/age-of-wonders-4-out-now
- ProtonDB / Deck status: https://queuepick.com/steam-deck/age-of-wonders-4 and https://steamdb.info/app/1669000/patchnotes/
- Launcher problems and bypass workarounds:
  https://steamcommunity.com/app/1669000/discussions/0/3828666171743971258/
  and https://forum.zorin.com/t/howto-play-age-of-wonders-4-on-steam/27599
- PCGamingWiki, config/save locations under compatdata:
  https://www.pcgamingwiki.com/wiki/Age_of_Wonders_4
- Windows `content_load.json` example: https://steamcommunity.com/app/1669000/discussions/0/596270978061886407
- Launcher log showing `--continuelastsave` as a game argument: https://forumcontent.paradoxplaza.com/public/1100306/launcher-2024-04-02.log

Steam, Proton, and prefix layout:

- Proton FAQ, prefixes live in the game library:
  https://github.com/ValveSoftware/Proton/wiki/Proton-FAQ
- Proton source (verbs, environment, blocking behavior):
  https://raw.githubusercontent.com/ValveSoftware/Proton/proton_10.0/proton
- Proton S-drive double-mount report for a Paradox title:
  https://github.com/valvesoftware/proton/issues/9992
- Flatpak Steam data path: https://github.com/ValveSoftware/steam-for-linux/issues/6740
- Prefix location rules and `steamuser`:
  https://github.com/Nexus-Mods/NexusMods.App/issues/150
- SteamAPI initialization and AppID rules:
  https://partner.steamgames.com/doc/api/steam_api
- umu-launcher: https://github.com/Open-Wine-Components/umu-launcher and
  https://man.archlinux.org/man/umu.1.en
- CachyOS gaming packages (Proton-CachyOS, umu):
  https://wiki.cachyos.org/configuration/gaming/
- `steam://` handler breakage:
  https://github.com/ValveSoftware/steam-for-linux/issues/7076

Prior art:

- Irony Mod Manager, native Linux Paradox manager with Proton path
  awareness: https://github.com/bcssov/IronyModManager/releases/tag/v1.27.180
  and https://github.com/bcssov/ironymodmanager/wiki/FAQ
- Irony issue on DLC revalidation: https://github.com/bcssov/ironymodmanager/issues/467
- Adromedary's Paradoxical Launcher, native manager launching via Steam:
  https://github.com/Adromedary/Adromedary-s-Paradoxical-Launcher
- r2modman on Linux, native manager controlling the Proton launch command:
  https://r2modmanplus.org/linux/
- Mod Organizer 2 Linux installer, compatibility-tool redirect pattern:
  https://github.com/furglitch/modorganizer2-linux-installer/blob/HEAD/docs/guide/steam-proton-wrapper.md
- Wine drive mappings and `winepath`:
  https://www.codeweavers.com/blog/aeikum/2019/1/10/working-on-wine-part-3-using-wine-as-a-developer
