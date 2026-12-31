"""Playlist state and reversible direct game launches."""
from pathlib import Path
from base64 import b64encode, b64decode
from itertools import combinations
from hashlib import sha256
from datetime import date
from collections import Counter, defaultdict
from copy import deepcopy
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import time

from aow4mm.i18n import Message, tr
from aow4mm.library import Library, clone_local, manifest, resolve_packages
from aow4mm import steam
from aow4mm import locations
from aow4mm import platform_support
from aow4mm import playsets
from aow4mm import ui_support
from aow4mm import winepaths

ROOT = Path(__file__).resolve().parent.parent  # bundled read-only application resources
HOME = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else ROOT
DEFAULTS = dict(dark=False, hide=False, threshold=1, cutoff=None, version="latest",
                launch_backend="proton", **platform_support.LAUNCH_DEFAULTS)


def preferences(saved):
    # Older settings stored 1 + no date even when only theme or visibility was changed.
    if "version" not in saved and (saved.get("cutoff") or saved.get("threshold", 1) != 1):
        saved = dict(saved, version=None)
    prefs = DEFAULTS | saved
    if prefs.get("launch_backend") not in platform_support.BACKENDS:
        prefs["launch_backend"] = "proton"
    return prefs


def launch_options(prefs):
    return {key: prefs[key] for key in platform_support.LAUNCH_DEFAULTS}


def matches_update_filter(mod, prefs, latest=None):
    """Return None when the date or release count is unknown so it stays uncolored."""
    stamp = mod.get("updated")
    version = prefs.get("version")
    if version:
        release = latest if version == "latest" else version
        return stamp > release["date"] if stamp and release else None
    if prefs["cutoff"]:
        return date.fromtimestamp(stamp) > date.fromisoformat(prefs["cutoff"]) if stamp else None
    behind = mod.get("behind")
    return behind <= prefs["threshold"] if behind is not None else None


def same_edit(mods, pack, uid, first, second):
    """True if both mods hold identical content for the entry."""
    one = mods[first].get("prints", {}).get((pack, uid))
    return one is not None and one == mods[second].get("prints", {}).get((pack, uid))


def conflicts(mods, enabled):
    files = defaultdict(list)
    resources = defaultdict(lambda: defaultdict(list))
    for key in enabled:
        for pack, ids in mods.get(key, {}).get("hooks", {}).items():
            files[pack].append(key)
            for uid in ids:
                resources[pack][uid].append(key)
    groups = [(pack, keys, {uid: owners for uid, owners in resources[pack].items()
                            if len(owners) > 1 and not all(same_edit(mods, pack, uid, owners[0], other)
                                                           for other in owners[1:])})
              for pack, keys in files.items() if len(keys) > 1]
    return sorted(groups, key=lambda group: (-len(group[2]), -len(group[1]), group[0]))


def overrides(groups, mods=None):
    """Count shared entries per mod pair as (beats, loses_to).

    The game loads mods from top to bottom and the last one to edit an entry
    wins. conflicts() lists the owners of each entry in load order.
    """
    beats, loses_to = defaultdict(Counter), defaultdict(Counter)
    for pack, _, shared in groups:
        for uid, owners in shared.items():
            for loser, winner in combinations(owners, 2):
                if mods and same_edit(mods, pack, uid, loser, winner):
                    continue
                beats[winner][loser] += 1
                loses_to[loser][winner] += 1
    return dict(beats), dict(loses_to)


def content_changes(mods, enabled, key):
    """Per game file, each entry the mod edits as (id, above, below, same).

    above and below are the other enabled mods editing the same entry
    differently. Those below win over this mod. same lists mods holding
    identical content. A mod that is not enabled has no place in the
    launch order yet, so all others count as above.
    """
    place = enabled.index(key) if key in enabled else len(enabled)
    owners = defaultdict(lambda: ([], [], []))
    for i, other in enumerate(enabled):
        if other != key:
            for file, ids in mods.get(other, {}).get("hooks", {}).items():
                for uid in ids:
                    same = key in mods and same_edit(mods, file, uid, key, other)
                    owners[file, uid][2 if same else i > place].append(other)
    return {file: [(uid, *owners.get((file, uid), ([], [], []))) for uid in ids]
            for file, ids in mods.get(key, {}).get("hooks", {}).items()}


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(f.name, path)
        finally:
            f.close()
            Path(f.name).unlink(missing_ok=True)


STATE_FILES = {"playlists.json", "settings.json", "steam.json", "clones.json", "game_entries.json"}


def save(path, obj):
    data = json.dumps(obj, indent=2, allow_nan=False).encode()
    atomic(path, data)
    if path.name in STATE_FILES:
        # Keep the last known-good copy where load_state can recover it.
        try:
            backup = path.parent / "backups" / path.name
            if not backup.exists() or backup.read_bytes() != data:
                backup.parent.mkdir(exist_ok=True)
                atomic(backup, data)
        except OSError:
            pass


def load(path, default):
    return json.loads(path.read_text("utf-8-sig")) if path.exists() else default


def _str_list(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


# Timestamps are Unix seconds; 2100-01-01 UTC is a generous plausibility cap
# that still rejects corrupt magnitudes (and every non-finite value).
MAX_TIMESTAMP = 4102444800
MAX_COUNT = 10_000_000


def _timestamp(value):
    return _number(value) and 0 <= value <= MAX_TIMESTAMP and (
        isinstance(value, int) or math.isfinite(value))


def _count(value):
    return _number(value) and 0 <= value <= MAX_COUNT and (
        isinstance(value, int) or (math.isfinite(value) and value.is_integer()))


def _prune_nonfinite(value):
    """Drop non-finite floats anywhere in validated state (unknown or extra
    fields included) so repaired state always saves as strict JSON."""
    if isinstance(value, float):
        return (value, False) if math.isfinite(value) else (None, True)
    if isinstance(value, dict):
        out, changed = {}, False
        for key, item in value.items():
            kept, dropped = _prune_nonfinite(item)
            changed |= dropped
            if not (isinstance(item, float) and not math.isfinite(item)):
                out[key] = kept
        return out, changed
    if isinstance(value, list):
        out, changed = [], False
        for item in value:
            kept, dropped = _prune_nonfinite(item)
            changed |= dropped
            if not (isinstance(item, float) and not math.isfinite(item)):
                out.append(kept)
        return out, changed
    return value, False


def validate_settings(saved):
    """Return (settings, repaired), or None if the top level is unusable.

    Individually invalid known keys are dropped so defaults fill them in;
    unknown keys are preserved for forward compatibility.
    """
    if not isinstance(saved, dict):
        return None
    out, repaired = dict(saved), False
    checks = {
        "dark": lambda v: isinstance(v, bool),
        "hide": lambda v: isinstance(v, bool),
        "threshold": lambda v: isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 999,
        "cutoff": lambda v: v is None or _valid_date(v),
        "version": lambda v: v is None or v == "latest" or (
            isinstance(v, dict) and isinstance(v.get("label"), str) and _timestamp(v.get("date"))),
        "language": lambda v: v is None or isinstance(v, str),
        **platform_support.LAUNCH_CHECKS,
    }
    for key, check in checks.items():
        if key in out and not check(out[key]):
            del out[key]
            repaired = True
    return out, repaired


def _valid_date(value):
    if not isinstance(value, str):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def validate_steam(cache):
    if not isinstance(cache, dict):
        return None
    out, repaired = dict(cache), False
    if "items" in out:
        items = out["items"]
        if not isinstance(items, dict):
            del out["items"]
            repaired = True
        else:
            kept = {key: record for key, record in items.items() if isinstance(record, dict)
                    and all(isinstance(record.get(field, ""), str) for field in ("title", "creator"))
                    and all(_timestamp(record.get(field, 0)) for field in ("updated", "checked"))}
            repaired |= len(kept) != len(items)
            out["items"] = kept
    if "profiles" in out:
        profiles = out["profiles"]
        kept = ({key: name for key, name in profiles.items() if isinstance(name, str)}
                if isinstance(profiles, dict) else {})
        repaired |= kept != profiles
        out["profiles"] = kept
    if "patches" in out:
        patches = out["patches"]
        kept = ([patch for patch in patches if isinstance(patch, dict)
                 and isinstance(patch.get("title"), str) and _timestamp(patch.get("date"))]
                if isinstance(patches, list) else [])
        repaired |= kept != patches
        out["patches"] = kept
    if "warnings" in out:
        warnings = out["warnings"]
        kept = ([item for item in map(_valid_warning, warnings) if item is not None]
                if isinstance(warnings, list) else [])
        repaired |= kept != warnings
        out["warnings"] = kept
    for key in ("checked", "newsTime"):
        if key in out and not _timestamp(out[key]):
            del out[key]
            repaired = True
    if "count" in out and not _count(out["count"]):
        del out["count"]
        repaired = True
    return out, repaired


# The only keyed warnings steam.refresh can store, with their format args.
# Anything else would crash warning_messages on an unknown key or a
# missing/mistyped placeholder, so it is dropped during validation.
_STEAM_WARNING_ARGS = {
    "steam.news_error": ("error",),
    "steam.workshop_error": ("error",),
    "steam.partial": ("count", "total"),
    "steam.profile_error": (),
}


def _valid_warning(item):
    """Return the normalized warning, or None if it cannot be displayed."""
    if isinstance(item, str):
        return item  # legacy plain-English warning
    if not (isinstance(item, list) and len(item) == 2 and isinstance(item[0], str)
            and isinstance(item[1], dict)):
        return None
    key, args = item
    fields = _STEAM_WARNING_ARGS.get(key)
    if fields is None or any(field not in args for field in fields):
        return None
    if "error" in fields and not isinstance(args["error"], str):
        return None
    if fields == ("count", "total") and not (
            _count(args["count"]) and _count(args["total"])
            and args["count"] <= args["total"]):
        return None
    # Extra args are stripped: they cannot be displayed and might not
    # survive strict-JSON saving.
    return [key, {field: args[field] for field in fields}]


def validate_clones(records):
    if not isinstance(records, dict):
        return None
    kept = {key: info for key, info in records.items() if isinstance(info, dict)
            and isinstance(info.get("source"), str) and isinstance(info.get("path"), str)
            and _timestamp(info.get("modified")) and _timestamp(info.get("updated"))}
    return kept, len(kept) != len(records)


def validate_tracking(records):
    if not isinstance(records, dict):
        return None
    kept = {key: info for key, info in records.items() if isinstance(info, dict)
            and _timestamp(info.get("updated")) and _timestamp(info.get("since"))
            and isinstance(info.get("entries"), dict)
            and all(isinstance(ids, dict) and all(v is None or isinstance(v, str) for v in ids.values())
                    for ids in info["entries"].values())}
    return kept, len(kept) != len(records)


def track(records, mods, base, now):
    """Compare game entries with those recorded for each mod version.

    records keeps, per mod, the digest of every game entry it edits as of the
    first scan of that mod version. Sets mod["changed"] to the entries that
    differ now. Returns True if records needs saving. An entry missing from a
    readable game file is recorded as None; unreadable files are left alone.
    """
    dirty = False
    for key, mod in mods.items():
        mod["changed"] = {}
        if mod.get("missing") or not mod.get("hooks"):
            continue
        record = records.get(key)
        if not record or record["updated"] != mod["updated"]:
            record = records[key] = dict(updated=mod["updated"], since=now, entries={})
            dirty = True
        mod["tracked"] = record["since"]
        for pack, ids in mod["hooks"].items():
            if pack not in base or not ids:
                continue
            known = record["entries"].setdefault(pack, {})
            for uid in ids:
                current = base[pack].get(uid)
                if uid not in known:
                    known[uid] = current
                    dirty = True
                elif known[uid] != current:
                    mod["changed"].setdefault(pack, []).append(uid)
    return dirty


def _valid_test(test):
    if not isinstance(test, dict):
        return False
    if not (_str_list(test.get("pool")) and isinstance(test.get("second"), bool)
            and isinstance(test.get("launched"), bool) and isinstance(test.get("history"), list)):
        return False
    for record in test["history"]:
        if not (isinstance(record, dict) and _str_list(record.get("ids"))
                and isinstance(record.get("passed"), bool)):
            return False
        if any(field in record and not _str_list(record[field]) for field in ("candidates", "kept")):
            return False
    if any(field in test and not _str_list(test[field]) for field in ("manual", "actual", "kept")):
        return False
    if any(field in test and not isinstance(test[field], bool) for field in ("cumulative", "paused")):
        return False
    return "result" not in test or isinstance(test["result"], str)


def validate_playlists(state):
    """Lists are the irreplaceable part: unusable lists reject the file,
    while a bad current/disabled/test is repaired around valid lists."""
    if not isinstance(state, dict):
        return None
    lists = state.get("lists")
    if not isinstance(lists, dict) or not lists or not all(_str_list(ids) for ids in lists.values()):
        return None
    out, repaired = dict(state), False
    # Duplicate IDs would make enabled() launch a mod twice; keep the
    # first occurrence of each, preserving order.
    deduped = {name: list(dict.fromkeys(ids)) for name, ids in lists.items()}
    repaired |= deduped != lists
    out["lists"] = lists = deduped
    disabled = out.get("disabled", {})
    if not isinstance(disabled, dict):
        disabled, repaired = {}, True
    else:
        kept = {name: list(dict.fromkeys(ids)) for name, ids in disabled.items()
                if _str_list(ids)}
        repaired |= kept != disabled
        disabled = kept
    out["disabled"] = disabled
    if out.get("current") not in lists:
        out["current"] = next(iter(lists))
        repaired = True
    test = out.get("test")
    if test is not None and not _valid_test(test):
        test, repaired = None, True
    out["test"] = test
    return out, repaired


def _preserve(path):
    """Rename an unusable state file aside; never delete user data."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    aside = path.with_name(f"{path.stem}.corrupt-{stamp}{path.suffix}")
    counter = 1
    while aside.exists():
        counter += 1
        aside = path.with_name(f"{path.stem}.corrupt-{stamp}-{counter}{path.suffix}")
    try:
        path.replace(aside)
        return aside
    except OSError:
        return None


def _read_state(path, validate):
    raw = path.read_bytes()
    result = validate(json.loads(raw.decode("utf-8-sig")))
    if result is None:
        raise ValueError(f"invalid {path.name}")
    value, repaired = result
    value, pruned = _prune_nonfinite(value)
    return raw, (value, repaired or pruned)


def _save_recovered(path, value, warnings):
    """Persist a recovered state file; a read-only data directory must
    degrade to in-memory state with a warning, never crash startup."""
    try:
        save(path, value)
    except OSError:
        warnings.append(
            f"{path.name} could not be saved (read-only data directory?); "
            "continuing with the recovered state in memory only.")


def load_state(path, default, validate, warnings):
    """Load a state file, recovering instead of crashing on bad data.

    Valid files load exactly as before. Schema problems that can be
    repaired safely are repaired in place; anything else is preserved
    aside and replaced from data/backups, or by the default when no
    valid backup exists. Recoveries append a warning for the UI.
    """
    if not path.exists():
        return deepcopy(default)
    try:
        raw, (value, repaired) = _read_state(path, validate)
    except (OSError, ValueError, RecursionError):
        aside = _preserve(path)
        kept = f" The original was kept as {aside.name}." if aside else ""
        backup = path.parent / "backups" / path.name
        if backup.exists():
            try:
                _, (value, _) = _read_state(backup, validate)
            except (OSError, ValueError, RecursionError):
                pass
            else:
                _save_recovered(path, value, warnings)
                warnings.append(f"{path.name} was unreadable and was restored from its backup.{kept}")
                return value
        warnings.append(f"{path.name} was unreadable and was reset to defaults.{kept}")
        if default is not None:
            _save_recovered(path, deepcopy(default), warnings)
        return deepcopy(default)
    if repaired:
        aside = _preserve(path)
        _save_recovered(path, value, warnings)
        kept = f" The original was kept as {aside.name}." if aside else ""
        warnings.append(f"{path.name} contained invalid entries, which were repaired.{kept}")
    else:
        try:
            backup = path.parent / "backups" / path.name
            if not backup.exists() or backup.read_bytes() != raw:
                backup.parent.mkdir(exist_ok=True)
                atomic(backup, raw)
        except OSError:
            pass
    return value


class RefreshCancelled(Exception):
    """A refresh worker stopped at a cooperative cancellation checkpoint."""


class EnableRequired(Exception):
    """An edit needs consent. No playlist changes have been applied yet."""
    def __init__(self, keys):
        self.keys = tuple(keys)
        super().__init__(tr("dependencies.enable"))


def dependencies(mods, roots):
    """Include nested requirements once, even when packages form a cycle."""
    seen, ordered, problems = set(), [], []

    def visit(key):
        if key in seen:
            return
        seen.add(key)
        mod = mods.get(key, {})
        for issue in mod.get("issues", []):
            problems.append(tr("dependencies.requires", mod=mod['name'], issue=issue))
        for base in mod.get("deps", []):
            visit(base)
        ordered.append(key)

    for key in roots:
        visit(key)
    if problems:
        raise ValueError(tr("dependencies.unresolved", problems="\n".join(problems)))
    return ordered


def dependents(mods, removed, active):
    blocked = set(removed)
    remaining = set(active) - blocked
    while True:
        affected = {key for key in remaining if blocked.intersection(mods.get(key, {}).get("deps", []))}
        if not affected:
            return blocked - set(removed)
        blocked.update(affected)
        remaining.difference_update(affected)


def include_required(mods, order, roots):
    """Preserve existing positions. Insert absent packages before their consumers."""
    needed = set(dependencies(mods, roots))
    absent = needed.difference(order)
    plan = []

    def insert_before(key):
        for dep in mods.get(key, {}).get("deps", []):
            if dep in absent:
                absent.remove(dep)
                insert_before(dep)
                plan.append(dep)

    for key in order:
        if key in needed:
            insert_before(key)
        plan.append(key)
    return plan, needed


def trial_order(mods, order, candidates):
    plan, needed = include_required(mods, order, candidates)
    return [key for key in plan if key in needed]


def subset(test):
    """Candidates under test, excluding mods kept from earlier trials."""
    pool = test["pool"]
    split = (len(pool) + 1) // 2
    return pool[split:] if test["second"] else pool[:split]


def trial_parts(test):
    """Return the working group and candidates for the current launch."""
    if not test:
        return [], []
    if test.get("manual"):
        return [], test["manual"]
    if test.get("result"):
        return [], []
    return test.get("kept", []), subset(test)


def test_statuses(test):
    """A failed group implicates its additions, not the working group."""
    statuses = {}
    if test:
        for record in test["history"]:
            if record["passed"]:
                statuses.update(dict.fromkeys(record["ids"], "Worked"))
            else:
                for key in record["ids"]:
                    # Also flag previously untested requirements in the failed run.
                    statuses.setdefault(key, "Failed")
                statuses.update(dict.fromkeys(record.get("candidates", record["ids"]), "Failed"))
    return statuses


def answer(test, passed):
    if not test["launched"] or test.get("paused"):
        raise ValueError(tr("test.launch_first"))
    kept, trial = trial_parts(test)
    if not trial:
        raise ValueError(tr("test.none"))
    # Restored prerequisites are part of the run, not the next split.
    actual = test.pop("actual", kept + trial)
    record = dict(ids=actual, candidates=trial, kept=kept, passed=passed)
    test["history"].append(record)
    test["launched"] = False
    if test.pop("manual", None):
        record["manual"] = True
        return
    if not passed:
        test.update(pool=trial, second=False)
        if len(trial) == 1:
            test["result"] = "suspect"
    elif test.get("cumulative"):
        # A later candidate loaded as a requirement is already in the working set.
        loaded = set(actual)
        test["kept"] = kept + trial
        test["pool"] = [key for key in test["pool"] if key not in loaded]
        if not test["pool"]:
            had_failure = any(not h["passed"] and not h.get("manual") for h in test["history"])
            test["result"] = "inconclusive" if had_failure else "passed"
    elif test["second"] or len(test["pool"]) == 1:
        test["result"] = "inconclusive"
    else:
        test["second"] = True


def game_running(install=None, proc_root="/proc"):
    """Windows: tasklist. Linux with an install record: /proc scan, which
    also sees Steam-launched instances."""
    if locations.IS_LINUX:
        # Generic /proc scan when no install record is known (explicit
        # paths); never fall through to Windows tasklist on Linux.
        return bool(platform_support.game_processes(install, proc_root))
    result = subprocess.run(["tasklist.exe", "/FI", "IMAGENAME eq AOW4.exe", "/FO", "CSV", "/NH"],
                            capture_output=True, check=True, timeout=10,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    return b'"aow4.exe"' in result.stdout.lower()


def validate_journal(record):
    """True only for a journal restore() can safely act on.

    Anything else (empty/truncated file, wrong types, bad base64 or
    hash) is corruption: preserved aside, never used to touch
    content_load.json.
    """
    if not isinstance(record, dict):
        return False
    if not isinstance(record.get("target"), str) or not record["target"]:
        return False
    digest = record.get("hash")
    if not (isinstance(digest, str) and len(digest) == 64
            and all(c in "0123456789abcdef" for c in digest.casefold())):
        return False
    original = record.get("original")
    if original is not None:
        if not isinstance(original, str):
            return False
        try:
            b64decode(original, validate=True)
        except ValueError:
            return False
    if "backend" in record and not isinstance(record["backend"], str):
        return False
    if "phase" in record and record["phase"] not in ("idle", "starting", "running"):
        return False
    if "started" in record and not isinstance(record["started"], bool):
        return False
    if "trial" in record and not isinstance(record["trial"], bool):
        return False
    if "trial_ids" in record and not _str_list(record["trial_ids"]):
        return False
    if "launched_at" in record and record["launched_at"] is not None \
            and not _number(record["launched_at"]):
        return False
    for field in ("snapshot", "observed"):
        pairs = record.get(field, [])
        if not isinstance(pairs, list) or not all(
                isinstance(pair, (list, tuple)) and len(pair) == 2
                and all(isinstance(n, int) and not isinstance(n, bool) for n in pair)
                for pair in pairs):
            return False
    return True


class GameSession:
    """One reversible game launch.

    Windows (and any launch without a Linux install record) keeps the
    original semantics: spawn AOW4.exe directly, busy while the child or
    tasklist says the game runs, restore when both clear.

    Linux with an install record runs a state machine instead, because
    the spawned child is a wrapper (proton/umu/steam shim), not the
    game: starting -> running -> exited, restore exactly once on the
    exited edge. "Never started" (startup grace expired, game PID never
    observed) restores without a binary-test verdict; "started then
    exited", however fast, is a trial outcome. The journal carries
    backend/phase/started/observed PIDs so a manager restart can resume
    or settle the session by rescanning.
    """

    def __init__(self, doc, game, data, prefix=None, workshop=None,
                 install=None, backend="proton", linux=None,
                 startup_timeout=180, exit_debounce=3, exit_grace=10,
                 clock=time.time, proc_root="/proc", scan=None,
                 steam_check=None, popen=None, which=None, options=None):
        self.target = doc / "content_load.json"
        self.exe = game / "AOW4.exe"
        self.journal = data / "session.json"
        self.prefix = prefix
        self.workshop = workshop
        self.install = install
        self.backend = backend if backend in platform_support.BACKENDS else "proton"
        self.linux = bool(install) and locations.IS_LINUX if linux is None else linux
        self.startup_timeout = startup_timeout
        self.exit_debounce = exit_debounce
        self.exit_grace = exit_grace
        self.clock = clock
        self.proc_root = proc_root
        self._scan = scan
        self._steam_check = steam_check
        self._popen = popen
        self._which = which
        self.options = options or {}
        self.wrapped = False  # this launch runs inside Gamescope
        self.proc = None
        self.message = ""
        self.translation_fallback = False
        # Linux session state; outcome is None until the session settles:
        # "exited" (verdict), "never_started" (no verdict), "manual".
        self.phase = "idle"
        self.started = False
        self.outcome = None
        self.snapshot = set()
        self.observed = set()
        self.launcher_seen = False
        self.absent_ticks = 0
        self.absent_since = None
        self.launched_at = None
        self.record = None
        self._recovered = False
        self._journal_corrupt = False

    def serialize_path(self, path):
        """Host mod path as the game must see it in content_load.json.

        With a Proton prefix this is a Wine drive path (C: for in-prefix
        local mods, Z: for Workshop mods; never S:). Without a prefix
        (Windows, or Linux discovery found none) the host path is written
        unchanged; on Linux that sets translation_fallback so the user
        can be warned instead of the launch crashing.
        """
        if self.prefix:
            try:
                return winepaths.to_wine(path, self.prefix)
            except ValueError:
                self.translation_fallback = True
                return str(path)
        if locations.IS_LINUX:
            self.translation_fallback = True
        return str(path)

    def existing_enabled_paths(self):
        """Host paths of the enabledMods entries currently on disk.

        Entries may be Wine paths, transient S: workshop aliases, or
        plain host paths; all are translated back for comparison.
        """
        try:
            config = json.loads(self.target.read_bytes())
        except (OSError, ValueError):
            return []
        entries = config.get("enabledMods") if isinstance(config, dict) else None
        paths = []
        for entry in entries or []:
            value = entry.get("path") if isinstance(entry, dict) else None
            host = playsets.host_path(value, self.prefix, self.workshop)
            if host is not None:
                paths.append(host)
        return paths

    def enabled_paths_match(self, paths):
        """Canonical (drive/slash/case-insensitive) compare with disk."""
        existing = [playsets.canonical_path(str(p), self.prefix, self.workshop)
                    for p in self.existing_enabled_paths()]
        wanted = [playsets.canonical_path(str(p), self.prefix, self.workshop)
                  for p in paths]
        return existing == wanted

    def _load_journal(self):
        """Validated journal record, or None.

        A corrupt journal is preserved aside and reported; the
        original content_load.json is left exactly as it is and no
        restore or verdict is derived from unusable data.
        """
        if self._journal_corrupt or not self.journal.exists():
            return None
        try:
            record = json.loads(self.journal.read_bytes().decode("utf-8-sig"))
        except (OSError, ValueError, RecursionError):
            record = None
        if validate_journal(record):
            return record
        aside = _preserve(self.journal)
        if aside is None:
            # Read-only data dir: leave the file, but do not retry or
            # act on it for the rest of this run.
            self._journal_corrupt = True
        self.message = Message("session.journal_corrupt")
        return None

    def check_target(self):
        record = self._load_journal()
        if record and Path(record["target"]) != self.target:
            previous = Path(record["target"]).parent
            raise locations.FolderError(tr("session.recover", path=previous))
        return record

    def restore(self):
        record = self.check_target()
        if record is None:
            return
        current = self.target.read_bytes() if self.target.exists() else None
        original = b64decode(record["original"]) if record["original"] is not None else None
        if current != original:
            if current is not None and sha256(current).hexdigest() == record["hash"]:
                if original is None:
                    self.target.unlink()
                else:
                    atomic(self.target, original)
                self.message = Message("session.restored")
            else:
                self.message = Message("session.external_change")
        try:
            self.journal.unlink(missing_ok=True)
        except OSError:
            self._journal_corrupt = True
        self.proc = None
        self.phase = "idle"
        self.record = None

    # --- Linux session state machine ---

    def scan(self):
        if self._scan is not None:
            return self._scan()
        return platform_support.scan_processes(self.install, self.proc_root)

    def _persist(self):
        if self.record is not None:
            self.record.update(
                backend=self.backend, phase=self.phase, started=self.started,
                snapshot=sorted(map(list, self.snapshot)),
                observed=sorted(map(list, self.observed)),
                launched_at=self.launched_at)
            save(self.journal, self.record)

    def _adopt(self, record):
        """Resume journaled Linux state after a manager restart."""
        self.record = record
        self.backend = record.get("backend", self.backend)
        self.phase = record.get("phase", "starting")
        self.started = bool(record.get("started"))
        self.snapshot = {tuple(pair) for pair in record.get("snapshot", [])}
        self.observed = {tuple(pair) for pair in record.get("observed", [])}
        self.launched_at = record.get("launched_at")
        self._recovered = True

    def _finish(self, outcome):
        """Restore exactly once and record how the session settled."""
        self.outcome = outcome
        if outcome == "never_started":
            self.message = Message("launch.never_started")
        self.restore()
        if outcome == "never_started":
            # restore() may set its own message; the launch failure is
            # the one the user must see.
            self.message = Message("launch.never_started")
        return False

    def _busy_linux(self):
        record = self._load_journal()
        found = self.scan()
        game = {(p.pid, p.starttime) for p in found["game"]}
        launcher = {(p.pid, p.starttime) for p in found["launcher"]}
        if record is None:
            # No session of ours; a Steam-launched game still counts busy.
            return bool(game or launcher)
        if self.record is None:
            self._adopt(record)
        if self.phase == "idle":
            self.phase = "running" if self.started else "starting"
        new = game - self.snapshot
        if self.phase == "starting":
            if new:
                self.phase = "running"
                self.started = True
                self.observed |= new
                self.absent_ticks = 0
                self.absent_since = None
                self._recovered = False
                self._persist()
                return True
            if launcher:
                self.launcher_seen = True
                # The user may sit in the Paradox launcher; the startup
                # grace runs from when it closes, not from spawn.
                self.launched_at = self.clock()
            elapsed = self.clock() - (self.launched_at or self.clock())
            launcher_gone = (self.backend == "applaunch" and self.launcher_seen
                             and not launcher
                             and (self.proc is None or self.proc.poll() is not None))
            # Gamescope lives exactly as long as the game it wraps.
            wrapper_gone = (self.wrapped and self.proc is not None
                            and self.proc.poll() is not None)
            if (self._recovered or elapsed > self.startup_timeout or launcher_gone
                    or wrapper_gone):
                # Recovered with no game and never seen running: the
                # trial never ran. Same verdict rule as a timeout.
                return self._finish("never_started")
            return True
        # running
        alive = game & self.observed
        # A reused PID (same pid, new starttime) is not the observed
        # game and must not resurrect the trial; genuinely new PIDs
        # (respawned child) do count.
        known_pids = {pid for pid, _ in self.observed | self.snapshot}
        fresh = {identity for identity in new - self.observed
                 if identity[0] not in known_pids}
        if fresh:
            self.observed |= fresh
            alive |= fresh
            self._persist()
        if alive:
            self._recovered = False
            self.absent_ticks = 0
            self.absent_since = None
            return True
        if self._recovered and self.proc is None:
            return self._finish("exited")
        self.absent_ticks += 1
        if self.absent_since is None:
            self.absent_since = self.clock()
        child_done = self.proc is None or self.proc.poll() is not None
        grace_done = self.clock() - self.absent_since >= self.exit_grace
        if self.absent_ticks >= self.exit_debounce and (child_done or grace_done):
            return self._finish("exited")
        return True

    def busy(self):
        if self.linux:
            return self._busy_linux()
        if self.proc and self.proc.poll() is None:
            return True
        if self.journal.exists():
            if self.check_target() is None:
                return False
            if game_running(self.install, self.proc_root):
                return True
            self.restore()
        return False

    def restore_now(self):
        """Manual escape hatch: the user confirms the game has exited."""
        if not self.journal.exists():
            return False
        if self.linux and self.record is None:
            record = self._load_journal()
            if record is not None:
                self._adopt(record)
        outcome = "manual" if (self.started or not self.linux) else "never_started"
        return not self._finish(outcome) if self.linux else self._restore_now_legacy()

    def _restore_now_legacy(self):
        self.outcome = "manual"
        self.started = True
        self.restore()
        return True

    def _launch_command(self, continue_game):
        if not self.linux:
            args = [str(self.exe)]
            if continue_game:
                args.append("--continuelastsave")
            return args, self.exe.parent, None
        if self.backend in ("proton", "umu"):
            running = (self._steam_check() if self._steam_check is not None
                       else platform_support.steam_running(self.proc_root))
            if not running:
                raise ValueError(tr("launch.steam_not_running"))
        try:
            return platform_support.launch_command(
                self.install, self.backend, continue_game, which=self._which,
                options=self.options)
        except platform_support.LaunchUnavailable as exc:
            raise ValueError(tr(exc.key, **exc.params)) from exc

    def launch(self, paths, continue_game=False, trial=False, trial_ids=None):
        prelaunch = set()
        if self.linux:
            if self.journal.exists():
                if self.busy():
                    raise ValueError(tr("launch.already_running"))
            else:
                found = self.scan()
                if found["game"] or found["launcher"]:
                    raise ValueError(tr("launch.already_running"))
                prelaunch = {(p.pid, p.starttime) for p in found["game"]}
        elif self.busy() or game_running(self.install, self.proc_root):
            raise ValueError(tr("launch.already_running"))
        if not self.exe.is_file():
            raise ValueError(tr("launch.game_missing", path=self.exe))
        if not locations.valid_documents(self.target.parent):
            raise ValueError(tr("launch.invalid_documents"))
        # Validate the backend before touching content_load.json, so a
        # missing Proton build or stopped Steam client changes nothing.
        args, cwd, env = self._launch_command(continue_game)
        original = self.target.read_bytes() if self.target.exists() else None
        config = json.loads(original) if original is not None else {}
        if not isinstance(config, dict):
            raise ValueError(tr("launch.invalid_config"))
        config.setdefault("disabledDLC", [])
        config.setdefault("enabledUGC", [])
        config["enabledMods"] = [{"path": self.serialize_path(path)} for path in paths]
        payload = json.dumps(config, ensure_ascii=False, separators=(",", ":")).encode()
        if original is not None:
            backups = self.journal.parent / "backups"
            backups.mkdir(exist_ok=True)
            backup = backups / f"content_load-{sha256(original).hexdigest()[:16]}.json"
            if not backup.exists():
                atomic(backup, original)
        self.wrapped = platform_support.is_gamescope(args)
        self.outcome = None
        self.started = False
        self.phase = "starting" if self.linux else "idle"
        self.observed = set()
        self.launcher_seen = False
        self.absent_ticks = 0
        self.absent_since = None
        self._recovered = False
        self.launched_at = self.clock()
        self.snapshot = prelaunch
        self.record = dict(
            original=b64encode(original).decode() if original is not None else None,
            target=str(self.target), hash=sha256(payload).hexdigest(),
            backend=self.backend if self.linux else "direct",
            phase=self.phase, started=False,
            snapshot=sorted(map(list, self.snapshot)), observed=[],
            launched_at=self.launched_at,
            trial=bool(trial), trial_ids=list(trial_ids or []))
        save(self.journal, self.record)
        self.message = ""
        try:
            atomic(self.target, payload)
            popen = self._popen or subprocess.Popen
            if env is None:
                self.proc = popen(args, cwd=cwd)
            else:
                self.proc = popen(args, cwd=cwd, env=env)
            if self.translation_fallback:
                self.message = Message("session.path_fallback")
            elif self.linux and self.backend == "applaunch":
                self.message = Message("launch.applaunch_note")
        except Exception:
            self.restore()
            raise


class Manager:
    def __init__(self, data=None, doc=None, game=None, workshop=None, prefix=None,
                 install=None):
        if data is None:
            data = ui_support.prepare_data_dir(
                HOME, getattr(sys, "frozen", False))
        try:
            data.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass  # read-only data dir: load_state degrades in memory
        self.file = data / "playlists.json"
        self.settings_file = data / "settings.json"
        self.clone_file = data / "clones.json"
        self.tracked = None
        self.load_warnings = []
        self.prefs = preferences(load_state(self.settings_file, {}, validate_settings, self.load_warnings))
        self.cachefile = data / "steam.json"
        self.cache = load_state(self.cachefile, {}, validate_steam, self.load_warnings)
        if doc is None and game is None and workshop is None:
            (doc, game, workshop), discovered = locations.configured_install(data)
            if install is None:
                install = discovered
            if prefix is None:
                prefix = install.prefix
        elif None in (doc, game, workshop):
            raise ValueError(tr("folders.all_required"))
        if prefix is None:
            prefix = locations.derive_prefix(doc)
        self.prefix = prefix
        self.paths = doc, game, workshop
        # The install record drives Linux launch/process detection; on
        # Windows the session keeps direct-exe semantics.
        self.install = install if locations.IS_LINUX else None
        self.session = GameSession(doc, game, data, prefix, workshop,
                                   install=self.install,
                                   backend=self.prefs["launch_backend"],
                                   options=launch_options(self.prefs))
        self.session.check_target()
        if self.session.message:
            self.load_warnings.append(str(self.session.message))
        try:
            self.lib = Library(*self.paths, prefix=self.prefix)
        except OSError as exc:
            raise locations.FolderError(tr("folders.scan_error", error=exc)) from exc
        self._refresh_lock = threading.Lock()
        self._refresh_active = False
        self._refresh_cancel = threading.Event()
        self.rev = time.time_ns() // 1000000
        self.state = load_state(self.file, None, validate_playlists, self.load_warnings)
        self.linked = self.lib.launcher_path.is_file()
        self.backed_up = False
        if self.state is None:
            if self.lib.launcher and self.lib.launcher.state["lists"]:
                self.state = deepcopy(self.lib.launcher.state)
                self.state["current"] = self.state["current"] or next(iter(self.state["lists"]))
                self.state["test"] = None
            else:
                name = tr("playlist.default")
                self.state = dict(lists={name: []}, current=name, test=None, disabled={})
            _save_recovered(self.file, self.state, self.load_warnings)
        self.state.setdefault("disabled", {})
        self.saved = deepcopy(self.state)
        try:
            self.digest = sha256(self.file.read_bytes()).digest()
        except OSError:
            self.digest = sha256(json.dumps(self.state, sort_keys=True).encode()).digest()

    # Refresh gate: while a worker scans, syncs or clones, playlist edits,
    # launches and folder changes are refused instead of racing shared state.
    # The worker installs its result on the UI thread via end_refresh().
    def refresh_active(self):
        with self._refresh_lock:
            return self._refresh_active

    def begin_refresh(self):
        with self._refresh_lock:
            if self._refresh_active:
                return False
            self._refresh_active = True
            self._refresh_cancel.clear()
            return True

    def end_refresh(self):
        with self._refresh_lock:
            self._refresh_active = False
            self._refresh_cancel.clear()

    def request_refresh_cancel(self):
        if not self.refresh_active():
            return False
        self._refresh_cancel.set()
        return True

    def refresh_cancelled(self):
        return self._refresh_cancel.is_set()

    def check_refresh_cancel(self):
        if self._refresh_cancel.is_set():
            raise RefreshCancelled(tr("app.refresh_cancelled"))

    def _require_idle(self):
        if self.refresh_active():
            raise ValueError(tr("app.wait_refresh"))

    def change_folders(self, manual):
        self._require_idle()
        if self.session.busy() or self.state["test"]:
            raise ValueError(tr("folders.busy"))
        install = locations.discover_install(manual)
        paths = locations.resolve(
            (install.documents, install.game, install.workshop), manual)
        errors = locations.problems(paths, manual)
        if errors:
            raise ValueError("\n".join(errors))
        if "prefix" in manual or paths[0] == install.documents:
            prefix = install.prefix
        else:
            prefix = locations.derive_prefix(paths[0])
        # Finish scanning before changing either the live session or saved preferences.
        library = Library(*paths, prefix=prefix)
        record = None
        if locations.IS_LINUX:
            record = platform_support.Install(
                documents=paths[0], game=paths[1], workshop=paths[2],
                prefix=prefix,
                compatdata=prefix.parent if prefix else None,
                steam_root=install.steam_root, proton=install.proton,
                library=install.library)
        session = GameSession(paths[0], paths[1], self.file.parent, prefix, paths[2],
                              install=record, backend=self.prefs["launch_backend"],
                              options=launch_options(self.prefs))
        save(self.file.parent / "folders.json", manual)
        self.paths, self.lib, self.session, self.prefix = paths, library, session, prefix
        self.install = record
        self.linked = library.launcher_path.is_file()
        self.backed_up = False

    def check_playlists(self):
        self._require_idle()
        launcher = playsets.read(self.lib.launcher_path, self.prefix, self.paths[2])
        if launcher is None:
            if self.linked:
                raise ValueError(tr("sync.database_disappeared"))
            return None
        self.linked = True
        self.lib.launcher = launcher
        self.lib.labels = launcher.labels
        if not playsets.matches(self.state, launcher.state):
            return launcher.state
        return None

    def reconcile(self, remote, choices, active):
        """Each differing name takes its entire ordered list from the chosen side."""
        self._require_idle()
        merged = deepcopy(self.saved)
        for name in playsets.differences(self.saved, remote):
            if choices.get(name) not in ("manager", "launcher"):
                raise ValueError(tr("sync.choose_sources"))
            if choices[name] == "launcher":
                if name in remote["lists"]:
                    for field in ("lists", "disabled"):
                        merged[field][name] = remote[field][name].copy()
                else:
                    merged["lists"].pop(name)
                    merged["disabled"].pop(name, None)
        if active not in merged["lists"]:
            raise ValueError(tr("sync.keep_active"))
        merged["current"] = active
        if active != self.saved["current"] or playsets.entries(merged, active) != playsets.entries(self.saved, active):
            merged["test"] = None
        self.state = merged
        self.commit(expected=remote)

    def settings(self, **changes):
        self._require_idle()
        if "cutoff" in changes or "threshold" in changes:
            changes.setdefault("version", None)
        prefs = self.prefs | changes
        if prefs["version"]:
            prefs["cutoff"] = None
        if not 0 <= prefs["threshold"] <= 999:
            raise ValueError(tr("updates.invalid_limit"))
        if prefs["cutoff"]:
            date.fromisoformat(prefs["cutoff"])
        if prefs.get("launch_backend") not in platform_support.BACKENDS:
            raise ValueError(tr("launch.backend_unknown",
                                backend=prefs.get("launch_backend")))
        if not all(check(prefs[key]) for key, check in platform_support.LAUNCH_CHECKS.items()):
            raise ValueError(tr("options.invalid"))
        save(self.settings_file, prefs)
        self.prefs = prefs
        self.session.backend = prefs["launch_backend"]
        self.session.options = launch_options(prefs)

    def enabled(self):
        name = self.state["current"]
        off = set(self.state["disabled"].get(name, []))
        return [key for key in self.state["lists"][name] if key not in off]

    def clone_workshop(self, key, acp_name=None, cancel=None):
        """Run on the refresh worker. The caller installs the rescanned library.

        Cancellation is honored until the copy is published; after that the
        rescan and clone record finish so the copy is never left untracked.
        """
        cancel = cancel or self.check_refresh_cancel
        cancel()
        mod = self.lib.mods.get(key)
        if not key.isdecimal() or not mod or mod.get("local") or mod.get("missing"):
            raise ValueError(tr("clone.download_required"))
        doc, game, workshop = self.paths
        source = Path(mod["path"])
        if source != workshop / key or not locations.valid_documents(doc):
            raise ValueError(tr("clone.check_paths"))
        records = load_state(self.clone_file, {}, validate_clones, self.load_warnings)
        target = clone_local(source, locations.mods_dir(doc), acp_name, cancel=cancel)
        library = Library(doc, game, workshop, prefix=self.prefix)
        local_key = "local:" + target.name.casefold()
        if local_key not in library.mods:
            raise ValueError(tr("clone.rescan_failed", path=target))
        # Preserve the source release date rather than Steam's download time.
        # Local edits subsequently use the most recent file modification.
        records[local_key] = dict(source=key, path=str(target), modified=library.mods[local_key]["updated"],
                                  updated=mod["updated"] or self.cache.get("items", {}).get(key, {}).get("updated", 0))
        save(self.clone_file, records)
        return library, target

    def resolve_clones(self):
        records = load_state(self.clone_file, {}, validate_clones, self.load_warnings)
        for key, info in records.items():
            local = self.lib.mods.get(key)
            if local and local.get("local") and Path(local["path"]) == Path(info["path"]):
                local["clone_of"] = info["source"]
                if "file_date" not in local:
                    local["file_date"] = local["updated"]
                if local["file_date"] == info["modified"] and info["updated"]:
                    local["updated"] = info["updated"]
                    local["clone_date"] = True
        if records:
            resolve_packages(self.lib.mods, self.enabled())

    def open_folder(self, key):
        folder = self.lib.mods.get(key, {}).get("path")
        if not folder or not Path(folder).is_dir():
            raise ValueError(tr("mod.folder_missing"))
        target = str(Path(folder).resolve())
        if os.name == "nt":
            os.startfile(target, "open")
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target])
        else:
            # xdg-open is the XDG equivalent of QDesktopServices for a
            # folder; manager stays Qt-free so it remains unit-testable.
            subprocess.Popen(["xdg-open", target])

    def status(self):
        busy = self.session.busy()
        test = self.state.get("test")
        if (not busy and self.session.outcome == "never_started"
                and test and test.get("launched")):
            # The trial never ran: clear the pending verdict so the UI
            # offers a retry instead of pass/fail.
            test["launched"] = False
            test.pop("actual", None)
            save(self.file, self.state)
            self.saved = deepcopy(self.state)
            self.digest = sha256(self.file.read_bytes()).digest()
            self.rev += 1
        return dict(busy=busy, message=str(self.session.message), rev=self.rev,
                    backend=self.session.backend, outcome=self.session.outcome)

    def waiting_updates(self):
        """Enabled mods with a newer Workshop version, by Steam's current records."""
        stamps, _, waiting = manifest(self.paths[2].parent.parent / "appworkshop_1669000.acf")
        latest = self.cache.get("items", {})
        return [key for key in self.enabled() if key in waiting
                or 0 < stamps.get(key, 0) < latest.get(key, {}).get("updated", 0)]

    def track_game(self):
        """Once per scan, look for game changes to the entries mods edit."""
        if self.tracked is self.lib:
            return
        self.tracked = self.lib
        path = self.file.parent / "game_entries.json"
        records = load_state(path, {}, validate_tracking, self.load_warnings)
        if track(records, self.lib.mods, self.lib.base, int(time.time())):
            try:
                save(path, records)
            except OSError as error:
                self.load_warnings.append(str(error))

    def view(self):
        self.resolve_clones()
        self.track_game()
        missing = {key: self.lib.labels.get(key, key) for ids in self.state["lists"].values()
                   for key in ids if key not in self.lib.mods}
        return dict(**self.state, **self.status(), mods=steam.enrich(self.lib.mods, self.cache),
                    enabled=self.enabled(),
                    missing=missing,
                    names=self.lib.names, imports=list(self.lib.launcher.state["lists"]) if self.lib.launcher else [],
                    linked=self.linked, paths=list(map(str, self.paths)),
                    warnings=self.load_warnings + list(map(str, self.lib.warnings)) + steam.warning_messages(self.cache),
                    patches=self.cache.get("patches", []), checked=self.cache.get("checked"),
                    count=self.cache.get("count", 0), newsTime=self.cache.get("newsTime"))

    def check_clone_duplicates(self, ids):
        """Refuse an enabled set containing both a clone and its original.

        The edit path catches pairs as they are enabled, but a pair can also
        arrive pre-enabled (imported or launcher-synced playlists, older
        state), so launching re-checks the exact set being launched.
        """
        self.resolve_clones()
        enabled = set(ids)
        if any(self.lib.mods.get(key, {}).get("clone_of") in enabled for key in ids):
            raise ValueError(tr("clone.duplicate"))

    def launch(self, ids, continue_game=False, trial=False):
        self.check_clone_duplicates(ids)
        paths = []
        for key in ids:
            mod = self.lib.mods.get(key)
            if not mod or mod.get("missing") or not locations.has_acp(Path(mod["path"])):
                raise ValueError(tr("launch.missing_mod", mod=key))
            paths.append(mod["path"])
        self.session.launch(paths, continue_game, trial=trial,
                            trial_ids=list(ids) if trial else None)

    def edit(self, ids, off, approved):
        """Plan a complete change before persisting any part of it."""
        current = self.state["current"]
        previous = self.state["lists"][current]
        old_active = set(self.enabled())
        active = [key for key in ids if key not in off]
        adding = [key for key in active if key not in old_active]
        removing = (old_active - set(active)) | (set(previous) - set(ids))
        cascade = dependents(self.lib.mods, removing, active)
        off = off | cascade
        if adding:
            ids, off = self.enable_required(ids, off, adding, approved)
        # Any resulting enabled pair is refused, not only newly added copies,
        # so a pre-existing pair cannot slip through an unrelated edit.
        self.check_clone_duplicates([key for key in ids if key not in off])
        self.state["lists"][current] = ids
        self.state["disabled"][current] = [key for key in ids if key in off]
        return [key for key in ids if key in cascade]

    def enable_required(self, ids, off, roots, approved):
        plan, needed = include_required(self.lib.mods, ids, roots)
        extra = tuple(key for key in plan if key in needed and (key not in ids or key in off))
        if extra and approved != extra:
            raise EnableRequired(extra)
        return plan, off - needed

    def act(self, req):
        self._require_idle()
        if req.get("rev") != self.rev or sha256(self.file.read_bytes()).digest() != self.digest:
            raise ValueError(tr("playlist.changed_externally"))
        self.resolve_clones()
        op = req["op"]
        state = self.state
        lists, current, test = state["lists"], state["current"], state["test"]
        selected = lists[current]
        disabled = state["disabled"]
        off = set(disabled.get(current, []))
        approved = req.get("approved")
        cascade = []
        name = str(req.get("name", "")).strip()
        launch_options = {"continue_game": True} if req.get("continue_game") else {}
        if test and op not in ("stop", "scan", "sync"):
            allowed = (("resume", "launch", "restore_now") if test.get("paused")
                       else ("pause", "trial", "pass", "fail", "manual", "restore_now"))
            if op not in allowed:
                raise ValueError(tr("test.resume_first") if test.get("paused") else
                                 tr("test.pause_first"))
        if op in ("new", "copy", "rename", "import"):
            if not name or len(name) > 100 or name in lists or name in ("__proto__", "constructor"):
                raise ValueError(tr("playlist.invalid_name"))
            if op == "import":
                source = self.lib.launcher.state
                lists[name] = source["lists"][req["source"]].copy()
                disabled[name] = source["disabled"][req["source"]].copy()
            else:
                lists[name] = [] if op == "new" else selected.copy()
                disabled[name] = [] if op == "new" else disabled.get(current, []).copy()
            if op == "rename":
                del lists[current]
                disabled.pop(current, None)
            state["current"] = name
        elif op == "delete" and len(lists) > 1:
            del lists[current]
            disabled.pop(current, None)
            state["current"] = next(iter(lists))
        elif op == "select" and name in lists:
            state["current"] = name
        elif op == "order":
            ids = req["ids"]
            if (not isinstance(ids, list) or len(set(ids)) != len(ids)
                    or set(ids) - self.lib.mods.keys() - set(selected)):
                raise ValueError(tr("playlist.invalid_list"))
            cascade = self.edit(ids,off,approved)
        elif op == "toggle" and req["key"] in selected:
            off.symmetric_difference_update([req["key"]])
            cascade = self.edit(selected,off,approved)
        elif op == "sync":
            self.cache = steam.refresh(self.lib.mods, self.cache, cancel=self.check_refresh_cancel)
            save(self.cachefile, self.cache)
        elif op == "scan":
            self.lib = Library(*self.paths, prefix=self.prefix,
                               cancel=self.check_refresh_cancel)
        elif op == "launch" and test:
            # A paused test owns the playlist. Restore dependencies only for this run.
            self.launch(trial_order(self.lib.mods, selected, self.enabled()), **launch_options)
        elif op == "launch":
            plan, enabled_off = self.enable_required(selected, off, self.enabled(), approved)
            if plan != selected or enabled_off != off:
                lists[current] = plan
                disabled[current] = [key for key in plan if key in enabled_off]
                self.commit()
            self.launch(self.enabled(), **launch_options)
        elif op == "restore_now":
            if not self.session.restore_now():
                raise ValueError(tr("session.none"))
            if self.session.outcome == "never_started" and test:
                test["launched"] = False
                test.pop("actual", None)
        elif op in ("pause", "resume", "stop") and test:
            if self.session.busy():
                raise ValueError(tr("test.exit_first"))
            if op == "stop":
                state["test"] = None
            else:
                test["paused"] = op == "pause"
        elif op in ("start", "trial", "pass", "fail", "manual"):
            if self.session.busy():
                raise ValueError(tr("test.exit_to_continue"))
            review = False
            if op == "start":
                enabled = self.enabled()
                if not enabled:
                    raise ValueError(tr("test.enable_first"))
                dependencies(self.lib.mods, enabled)
                test = dict(pool=enabled, second=False, launched=False, history=[],
                            cumulative=req.get("cumulative", False), kept=[])
                state["test"] = test
            elif op == "manual":
                if test and test["launched"]:
                    raise ValueError(tr("test.report_first"))
                chosen = set(req["ids"])
                if not chosen or not chosen.issubset(selected):
                    raise ValueError(tr("test.select_first"))
                ids = [key for key in selected if key in chosen]
                dependencies(self.lib.mods, ids)
                if not test:
                    test = dict(pool=[], second=False, launched=False, history=[])
                    state["test"] = test
                test["manual"] = ids
            elif not trial_parts(test)[1]:
                raise ValueError(tr("test.none"))
            if op in ("pass", "fail"):
                if self.session.outcome == "never_started":
                    test["launched"] = False
                    test.pop("actual", None)
                    self.commit()
                    raise ValueError(tr("launch.never_started"))
                review = req.get("review", False) or "manual" in test
                answer(test, op == "pass")
            # Persist the next subset first, so a failed launch can be retried.
            self.commit()
            kept, candidates = trial_parts(test)
            if candidates and not review:
                actual = trial_order(self.lib.mods, selected, kept + candidates)
                test["actual"] = actual
                test["launched"] = True
                self.commit()
                try:
                    self.launch(actual, trial=True, **launch_options)
                except Exception:
                    test["launched"] = False
                    test.pop("actual", None)
                    self.commit()
                    raise
        else:
            raise ValueError(tr("app.unavailable"))
        self.commit(rename=current if op == "rename" else None)
        return cascade

    def commit(self, *, expected=None, rename=None):
        replaced = False
        try:
            original = self.file.read_bytes()
            if sha256(original).digest() != self.digest:
                raise ValueError(tr("playlist.changed_on_disk"))
            changed = not playsets.matches(self.saved, self.state)
            path = self.lib.launcher_path
            if (changed or expected is not None) and (self.linked or path.is_file()):
                with playsets.transaction(path, expected if expected is not None else self.saved,
                                          self.state, self.lib.mods, rename,
                                          self.file if expected is not None or not self.backed_up else None,
                                          prefix=self.prefix, workshop=self.paths[2]) as live:
                    if self.state != self.saved:
                        save(self.file, self.state)
                        replaced = True
                self.linked = self.backed_up = True
                self.lib.launcher = live
                self.lib.labels = live.labels
            elif self.state != self.saved:
                save(self.file, self.state)
        except Exception:
            self.state = deepcopy(self.saved)
            if replaced:  # SQLite commit failed after the JSON was replaced.
                atomic(self.file, original)
            raise
        self.digest = sha256(self.file.read_bytes()).digest()
        self.saved = deepcopy(self.state)
        self.rev += 1

