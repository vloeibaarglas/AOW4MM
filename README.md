# Age of Wonders 4 Mod Manager

A (Hopefully) better launcher than the vanilla one, meant for large modded playthroughs 
<img width="1435" height="969" alt="thumbnail" src="https://github.com/user-attachments/assets/7e4a45f3-2989-43a1-bd4e-7c14b3f2efe0" />

-Side-by-Side view for easier playlist management

-Better and more advanced mod filtering 

-Mod version and compatibility checker (Experimental):


-	View how many versions a mod is behind, and last updated timestamp. 
  
-	What RPK entries it hooks
  <img width="690" height="656" alt="Screenshot 2026-12-29 114139" src="https://github.com/user-attachments/assets/8f30ac00-8e38-420f-b4a3-92d8a2cd1f22" />
  
-Potentially conflicting RPK hooks in active playlist 
  
-Binary Test utility:

-	For when your mod list is borked. 
  
-	Creates a temporary Test playlist, and automatically manage the modlist halving. 
  
-	Tracks working vs broken mods 
  
-	Steps: 
	
	1. Start a test and the launcher will automatically launch a game session with half of the mods in the playlist enabled, including all dependencies. 
	
	2. Test whatever you need in the game.
	
	3. Upon closing choose if the playlist works. 
	
	4. The test utility will halve the playlist again and relaunch
	
	5. Repeat until you have narrowed down the broken mod
<img width="1421" height="961" alt="Screenshot 2026-12-29 114254" src="https://github.com/user-attachments/assets/64feb9ef-c403-4fa5-bf4c-ff4233533b3d" />


## Portable Windows download

Extract **AOW4MM-Windows-x64.zip** into a writable folder and run **AOW4MM.exe**. Python and Qt are included. The app creates its own `data` folder beside the executable on first run. To keep your existing playlists, exit the game and manager, then put the new executable beside your existing `data` folder. Keep this folder when upgrading. Choose **Menu → Check for updates** on first use to populate Workshop and release metadata.

## Running from source

Double-click **Start AOW4MM.cmd** for the native Windows application. The launcher uses PySide6 Essentials in a private `.venv`, installing it from PyPI if missing and updating it whenever the pinned version in `requirements.txt` changes. The main window runs without a browser or local server. Right-click a Workshop mod and choose **Open in Steam Workshop** to open the item in the Steam desktop client. The mod details button uses the same link.

If the previous browser version is still running, close its console before editing playlists here. Both versions use the same playlist file.

### Linux

Run **./start-aow4mm.sh** from the source folder. It picks the first working option: system Python with a distro PySide6 matching the pinned version (Arch/CachyOS: `pacman -S pyside6`, nothing is installed), then a [uv](https://docs.astral.sh/uv/)-managed project venv from `pyproject.toml`, then a private `.venv` with the pinned PySide6 installed inside it. pip is never run against the system Python.

For a desktop launcher, symlink the script into `~/.local/bin/`, copy `ui/crest.svg` to `~/.local/share/icons/hicolor/scalable/apps/aow4mm.svg`, and copy `aow4mm.desktop` to `~/.local/share/applications/`.

Age of Wonders 4 has no native Linux build; on Linux it runs through Steam Proton. The manager itself runs natively: it discovers the Steam library and the game's Proton prefix, reads and writes the prefix `Documents` folder, and launches `AOW4.exe` directly through the Proton build Steam assigned to the game (umu-launcher and `steam -applaunch` are selectable fallback backends under **Menu → Launch options**). An AppImage can be built from source with `python3 tools/build_appimage.py`; it keeps its data under `$XDG_DATA_HOME/aow4mm`. Design notes and the port plan are in [`docs/linux-port.md`](docs/linux-port.md).

#### Launch options

**Menu → Launch options** (Linux only) selects the launch backend and can run the game inside [Gamescope](https://github.com/ValveSoftware/gamescope).

- **Run in Gamescope** renders the game below the output resolution and scales it up with **AMD FSR 1**, **NVIDIA Image Scaling** or a plain filter. This happens outside the game and works on any graphics card. Pick a render scale, sharpness, frame rate and window mode, and add any other Gamescope flags under **Extra arguments**. For example, `--force-grab-cursor` can help with edge scrolling.
- With the **Steam (Paradox launcher)** backend, Steam starts the game, so these settings are not applied. Enter the equivalent in the game's launch options in Steam, such as `gamescope -W 2560 -H 1440 -w 1706 -h 960 -F fsr -f -- %command%`.

## Custom translations

Use **Menu → Language**. English is included. The manager remembers your selection in `data/settings.json`.

To add a translation, save a UTF-8 JSON file such as `fr.json` in the `locales` folder beside `AOW4MM.exe` or `app.py`. Create the folder if needed. The menu scans that folder at startup and each time you open it. Select a language to apply it immediately.

Use [`locales/en.json`](locales/en.json) in the source tree or `source/locales/en.json` in the portable ZIP as a template. Reserve `en.json` for English. Set `language.name` to the name you want to see in the menu. If you omit it, the menu uses the filename without the extension.

For example, this file translates three labels and leaves the rest in English.

```json
{
  "language.name": "Français",
  "folders.button": "Dossiers",
  "library.search": "Rechercher des mods",
  "playlist.count": "{enabled} activés sur {total}"
}
```

Keep the keys and the names inside braces unchanged. You can reorder placeholders and use `\n` for a line break. Missing, empty or incorrectly formatted entries fall back to English. The menu skips unreadable files and files without any valid entries. If your selected file is missing, the app uses English.

An existing `data/translation.json` still works. It appears as **Custom** unless you give it a language name. The manager uses it by default until you choose a language.

The `date.locale` key sets the Qt locale for month names, such as `fr_FR`. The `date.short`, `date.exact` and `date.picker` keys use Qt date and time formats. In Qt button labels, `&` marks a keyboard shortcut and `&&` displays a literal ampersand.

Existing playlist names, mod metadata, Steam announcements and system messages keep their original text. The `playlist.default` key supplies a name only when the manager creates its first empty playlist. Run **Check for updates** to replace warnings cached by older versions.

## Moving the manager and locating the game

Close the manager and game before moving the entire AOW4MM folder, including `data`, to any writable folder. Start it with **Start AOW4MM.cmd**. The application keeps its settings, playlist files and backups with it.

On startup it checks the Windows Documents location, including redirected folders, and searches Steam's configured libraries. The game installation and Workshop downloads can be on separate drives. If a required folder is missing or a saved path is invalid, the folder picker opens before any playlist is loaded.

Use **Menu → Folders** to check or change these locations.

- **Game Documents** is normally `Documents/Paradox Interactive/Age of Wonders 4`. Select the folder containing the local `mods` directory and launcher data. The manager writes `content_load.json` here during play.
- **Game installation** contains `AOW4.exe`.
- **Steam Workshop** normally ends in `steamapps/workshop/content/1669000`. Keep it on Auto if there are no downloads.

**Browse** sets a manual path. **Auto** clears one override and **Detect all** clears all three in the dialog. **Save** stores manual overrides in `data/folders.json` and rescans immediately. Automatic paths are checked again at every startup. If an interrupted session needs recovery, select its original Game Documents location before switching folders.

## Desktop controls

- Right-click a mod in either pane and select **Open mod folder** to show its directory in Explorer. Double-click the mod name for details.
- **Hide in playlist** hides all entries in the current playlist from the library, including disabled ones.
- Choose **Recently updated** or **May be outdated** to filter the mod library. With **Recently updated**, click the cutoff next to it to choose one of three rules. Existing cutoff values carry over to the new filter.
  - **Last updated after a game version** shows mods updated strictly after the Steam announcement timestamp. **Latest version** follows the newest numbered update or numbered hotfix after each **Check for updates**. Choose a specific version to keep it pinned across syncs and restarts.
  - **Last updated after this date** starts at midnight on the following day in local time.
  - **At most this many game updates behind** includes the limit. A setting of 2 shows mods that are 0, 1 or 2 updates behind. Choose 0 for current mods only.
- Mods without the required date or count are excluded while the filter is active. Use **Check for updates** if release history is empty.
- In **Load order**, uncheck a row to disable it or check it again to enable it. Space toggles the focused row. Disabled mods retain their positions and are excluded from launches, conflict checks and binary tests. Filter the right pane to show enabled, disabled or missing entries.
- Sort the playlist view independently by **Name**, **Last updated** (newest first), or **Uploader**. Row numbers always show the saved load order. Switch back to **Load order** to reorder mods. Sorting leaves game launches and binary-test splits unchanged.
- **Menu → Dark theme** switches the theme. Theme, hide and cutoff preferences persist in `data/settings.json` across playlists and restarts.

## Make an editable copy

Right-click an installed Workshop mod in either pane and choose **Make editable copy**. The manager copies all files, including metadata and nested folders, into the local mods directory under Game Documents. A root file named `Example.acp` produces `mods/Example/`. Choose which name to use if there are multiple root ACP files. Existing directories are never overwritten. The Workshop subscription and load order stay unchanged.

Find the copy with the **Local** filter. Disable the Workshop original before enabling the copy because they share the same internal package ID. The copy retains its installed update date until local files change. Subsequent Workshop updates do not modify it.

## Mods that may be outdated

A mod stores a full copy of every game entry it edits. If a game update changes one of those entries, the mod's copy is out of date. The manager records the game's version of each edited entry when it first sees a version of a mod, then compares after every scan. A mod is marked **May be outdated** when:

- a game update changed an entry the mod edits, or
- the mod edits game content and was last updated before the latest major game update, such as Manta.

If your game runs fine, you don't need to do anything. If it breaks, update or disable these mods first. Game changes from before the manager first saw a mod cannot be detected. Records are kept in `data/game_entries.json` and start over when the mod is updated.

## Mod updates

Steam downloads and updates Workshop mods. The manager never does. A mod is marked **Update available** when Steam's local records list a newer version than the installed one, or when **Check for updates** finds a newer date on the Workshop. Keep Steam running until it has downloaded the update, then choose **Reload mods**. Launching asks for confirmation while an enabled mod is waiting for an update. Local mods are not checked.

## Mod contents

Double-click a mod to see what it changes, by name and grouped by game file. Expand an entry to compare the mod with the current game, and with every other enabled mod that edits the same entry. **+** marks what only this mod has and **−** what only the other version has. New content the mod adds is listed below in one collapsed group.

The files store properties by number, so plain values appear as, for example, **Setting 20: 10 → 12**. The format was worked out from installed files. Anything that cannot be read is reported as such. The manager never writes to game or mod files.

## Playlists

Close the Paradox launcher while editing playlists so its open window cannot overwrite changes. AOW4MM syncs with the local `launcher-v2.sqlite` in Game Documents. It does not contact Paradox cloud services.

On first use without a manager copy, AOW4MM imports launcher playsets into `data/playlists.json`. On each startup it compares playlist names, mod membership, saved load order, enabled flags and the active playlist. Matching copies open without a prompt.

If the copies differ, select a row to inspect individual changes. Choose **Manager** or **Launcher** per playlist, or use either **Use … for all** button. Choosing the side where a playlist is absent removes it from both copies. Check the active playlist and click **Save to both**. **Cancel** leaves both copies untouched. Reopen the comparison with **Manage → Sync playlists**. A pending difference must be resolved before a playlist edit can be saved.

After sync, editing, renaming, duplicating, deleting and switching playlists automatically saves both copies. The manager checks again before writing to avoid overwriting external changes. If the launcher changed, resolve the differences and retry the last edit. Sorting the view and running binary trials do not edit the launcher playsets. Replacing the active playlist under test ends the test.

Before resolving differences and before the first synced edit of a session, the manager saves a pair of backups under `data/backups/playlists-…`. The SQLite backup contains private launcher data. Keep it local. If the launcher database does not exist, edits save locally. Run the launcher once, close it and select **Reload mods** to connect. If the database is locked or unreadable, close the launcher and retry.

- **Manage** creates a blank playlist, renames, duplicates, deletes or imports a fresh copy of a Paradox playset. Use **Reload mods** to check for edits made in Paradox.
- Choose **+** on the left to append a mod. Remove it with **×** on the right, Delete, or the left pane's checkmark. Drag rows in the unfiltered playlist, focus a row and press Alt + Up or Down, or right-click to move it to the top or end.
- Both mod searches match only the displayed mod name, ignoring case. Both panes show the estimated number of releases behind, including for disabled entries. **Group by game file** groups by verified game packs, including DLC. Mods may appear in several groups. The count is unique mods.
- **Reload mods** reads installed files, local Steam records and Paradox playsets again. **Check for updates** refreshes public metadata and patch history. The app never subscribes, unsubscribes, downloads mods or deletes their files. An old playlist can contain unavailable mods. Use its missing count to review them.

## Dependencies

The manager reads package identifiers from ACP field 20 and declared requirements from field 33. Workshop titles can differ from these identifiers. Double-click a mod to see its requirements and which installed mods depend on it.

Adding or enabling a mod that needs other packages prompts you to add or re-enable all required mods, including nested requirements. Declining cancels the change. Newly added requirements go before the mod that needs them. Existing entries keep their positions. Disabling or removing a base automatically disables its dependents and keeps them in the playlist.

If a declared requirement is missing or matches multiple installed packages, the manager reports the package name. Install the required package or resolve the duplicate and rescan. The manager cannot detect dependencies the author omitted from the ACP.

## Launch and recovery

Close the Paradox launcher before launching and keep Steam running. **Launch game** backs up the existing Documents `content_load.json` in `data/backups`, substitutes only the enabled mod list and runs `AOW4.exe` from the game directory. The manager restores the original bytes after the game closes. If the manager is interrupted, restart it to recover from `data/session.json`. If another program changed the file meanwhile, the manager leaves that edit in place. Compare the saved backup manually if needed.

Check **Continue latest save** to launch directly into the game's last save using the Paradox launcher's `--continuelastsave` option. It applies to normal launches and test trials until you uncheck it or close the manager. Use a separate test save, since changing the active mods may prevent a save from loading.

### Find a broken mod

Choose **Menu → Find broken mod** to start with the first half of the enabled mods in load order. Exit the game after each trial and choose **Worked** or **Failed**. On **Mod lists** the next trial starts automatically. On **Test grid** you can review the next group before launching.

- **Default** tests the halves separately. **Worked** switches to the other half. **Failed** splits the failing half. If both halves work separately, the result is inconclusive.
- **Keep passing mods enabled (cumulative)** checks for interactions across halves. **Worked** keeps the current group enabled and adds half the remaining candidates. With eight mods, successful trials load 4, then 6, then 7, then all 8. **Failed** keeps the last working group and splits only the new additions. If adding one mod triggers the failure, it may be interacting with a mod already enabled or with a requirement.

Each trial temporarily loads required mods, even if disabled or outside the playlist. **Trial details** shows new candidates, mods kept enabled and restored requirements separately. Use **End test** to stop. The saved playlist stays unchanged.

After closing the game, choose **Pause test** to play with the full enabled playlist. You can launch normally or continue your last save. Close the game and choose **Resume test** to return to the same trial, even after restarting the manager. Only report the result of the test launch. Playlist editing stays locked until the test ends.

### Test grid

Open it from **Menu → Test grid**, or from the tabs that appear while a test is active. The grid shows the current playlist in load order. Dimmed icons marked **Off** are disabled in the saved playlist. Hover over an icon for its name and status.

- **Green** means the mod worked in a trial. **Red** marks candidates from a failed trial. A group failure can be due to an interaction, so the color is provisional.
- **Yellow** marks the next selection or the current trial awaiting a result. In cumulative mode, the working group stays green. Untested mods have no tint.

**Left-click** to include a mod and **right-click** to exclude it. You can include disabled mods temporarily. **Select enabled** starts from the full enabled playlist. **Clear** empties the selection and **Reset** restores the suggested trial. Required mods are included automatically.

Choose **Test selection** to run a manual trial. If a trial is awaiting a result, report it first. Manual results appear in **Trial details** and update the grid. They leave any pending binary split intact. Choose **Launch trial** to run the suggested group. Ending the test clears the colors and history.

## Interpreting results

- Each enabled mod in the load order shows whether it **Overrides** other mods, is **Overridden** by them, or **Both**. The game loads mods from top to bottom, so the lowest mod wins. Select a mod to highlight the ones it conflicts with, or hover over it for their names.
- **Conflicts** lists the winner of each entry that enabled mods edit differently, grouped by game file (RPK). Expand an entry to compare the versions. Mods that make the same change do not conflict. The reader uses the ACP override directory (field 38), follows each pack's entry records and compares the 64-bit target IDs in field 3. This avoids counting every embedded reference as an edit. It cross-checks IDs against installed RPKs for readable names. These binary layouts were inferred from local files and may change. Unverified IDs and file-only hooks are shown separately. A shared target cannot prove a property-level collision.
- The updates-behind count includes all recognized Steam releases and hotfixes, including unnumbered patches. Click **Patch history** in the footer to see them grouped by major update, with the number of enabled mods older than each release and a link to the patch notes. News titles are filtered to exclude previews and beta posts. Unannounced builds and unusual titles can be missed. Older mods can still work.
- Subscription status comes from Steam's local Workshop manifest with launcher and disk fallbacks. It can lag the online account. Steam's [Workshop details API](https://partner.steamgames.com/doc/webapi/ISteamRemoteStorage) returns titles, creator IDs and timestamps. The [news API](https://partner.steamgames.com/doc/webapi/ISteamNews) supplies announcements. Results are cached in `data/steam.json`. Sync sends numeric Workshop IDs to Steam. Local mod names and files stay on this computer.
- Uploader labels use a package author associated with the Steam creator or the numeric ID. Optionally, if the environment provides `STEAM_WEB_API_KEY`, sync also retrieves [Steam profile names](https://partner.steamgames.com/doc/webapi/ISteamUser). Local mod dates use file modification times.

## Building a portable release

On Windows x64 with 64-bit Python 3.14, run **tools/Build portable.cmd**. The first build needs network access for dependencies. It creates a private build environment, runs the test suite, builds a windowed single-file executable using PyInstaller and tests it in a temporary folder with a restricted PATH. The ZIP includes source and notices using a fixed file list. It excludes all personal playlists, cache files, mods and backups.

Distribute `dist/AOW4MM-Windows-x64.zip`. A standalone `dist/AOW4MM.exe` and checksums in `dist/SHA256SUMS.txt` are also generated. The build does not sign or publish the executable.

## Development

`app.py` starts the program. The code is organized as follows.

- `aow4mm/` holds the logic without Qt: `manager.py` (playlists, launches, binary test), `library.py` (mod scanning), `playsets.py` (Paradox launcher sync), `steam.py`, `platform_support.py` and `winepaths.py` (Linux and Proton), and `locations.py` (directory discovery and validation).
- `aow4mm/ui/` holds the Qt windows, dialogs and controls. Images are in `ui/` and translations in `locales/`.
- `tests/` holds the test suite, and `tools/` the build scripts and the virtual environment check.

 **Menu → Folders** shows the resolved paths. Run `.venv\Scripts\python.exe -m unittest -v` for all checks, including the offscreen Qt controls and simulated game launches. Run `.venv\Scripts\python.exe app.py` for the desktop app with console output.

