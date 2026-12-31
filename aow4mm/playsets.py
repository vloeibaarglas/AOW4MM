"""Paradox launcher playsets. Only write after comparing under a SQLite lock."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import tempfile
import time
from uuid import uuid4
from aow4mm.i18n import tr
from aow4mm import winepaths


class Diverged(ValueError):
    """The user must pick which version to keep before saving."""


def _s_workshop_alias(folder, workshop):
    """Host path for a transient S: workshop path, or None.

    Proton's s: drive maps the game's steamapps dir only while the game
    runs, so a stored S:\\workshop\\content\\1669000\\<id> dirPath cannot
    be translated through dosdevices after exit. It is an alias for the
    same item under the known host workshop directory.
    """
    if not workshop or not isinstance(folder, str):
        return None
    parts = [part for part in folder.replace("/", "\\").split("\\") if part]
    if (len(parts) == 5 and parts[0].casefold() == "s:"
            and [part.casefold() for part in parts[1:4]]
            == ["workshop", "content", "1669000"]):
        return Path(workshop) / parts[4]
    return None


def host_path(folder, prefix=None, workshop=None):
    """Translate a stored dirPath to a host Path, or None if unknown.

    Wine drive paths go through the prefix dosdevices; S: workshop paths
    resolve through the workshop alias; anything else is taken as a host
    path unchanged (Windows, or Linux fallback rows written earlier).
    """
    if not folder:
        return None
    alias = _s_workshop_alias(folder, workshop)
    if alias is not None:
        return alias
    if prefix:
        try:
            return winepaths.from_wine(folder, prefix)
        except ValueError:
            pass
    return Path(folder)


def canonical_path(folder, prefix=None, workshop=None):
    """Case/slash/drive-insensitive comparison key for a stored path."""
    host = host_path(folder, prefix, workshop)
    if host is None:
        return ""
    return str(host).replace("\\", "/").rstrip("/").casefold()


def entries(state, name):
    if name not in state["lists"]:
        return None
    off = set(state["disabled"].get(name, ()))
    return [(key, key not in off) for key in state["lists"][name]]


def differences(left, right):
    names = dict.fromkeys([*left["lists"], *right["lists"]])
    return [name for name in names if entries(left, name) != entries(right, name)]


def matches(left, right):
    return left["current"] == right["current"] and not differences(left, right)


class Launcher:
    def __init__(self, db, prefix=None, workshop=None):
        self.prefix, self.workshop = prefix, workshop
        self.translation_fallback = False
        self.rows, self.labels, self.mod_ids, self.playset_ids = {}, {}, {}, {}
        self.dir_paths = {}
        self.members = {}
        self.state = dict(lists={}, disabled={}, current=None)
        keys = {}
        for mid, sid, folder, title, status, stamp in db.execute(
                "SELECT id,steamId,dirPath,displayName,status,timeUpdated FROM mods"):
            if sid:
                key = str(sid)
            elif folder:
                key = "local:" + winepaths.basename(folder).casefold()
            else:
                key = "launcher:" + mid
            keys[mid] = key
            if key not in self.mod_ids or status != "unsubscribed":
                self.mod_ids[key] = mid
                self.labels[key] = title or key
                host = host_path(folder, prefix, workshop)
                if host is not None:
                    self.dir_paths[key] = host
            if status != "unsubscribed":
                self.rows[key] = (title, stamp)

        for pid, name, current in db.execute(
                "SELECT id,name,isActive FROM playsets WHERE NOT isRemoved"):
            if name in self.playset_ids:
                raise ValueError(tr("sync.duplicate_name", name=name))
            self.playset_ids[name] = pid
            if current:
                if self.state["current"] is not None:
                    raise ValueError(tr("sync.single_active"))
                self.state["current"] = name
            members = self.members[name] = {}
            off = self.state["disabled"][name] = []
            for mid, enabled in db.execute(
                    "SELECT modId,enabled FROM playsets_mods WHERE playsetId=? ORDER BY position",
                    (pid,)):
                if mid not in keys or keys[mid] in members:
                    raise ValueError(tr("sync.invalid_entries", name=name))
                members[keys[mid]] = mid
                if not enabled:
                    off.append(keys[mid])
            self.state["lists"][name] = list(members)

    def register(self, db, key, mods):
        # The manager may see a new download or a local clone before the launcher does.
        mod = mods.get(key)
        if not mod or mod.get("missing") or not Path(mod["path"]).is_dir():
            raise ValueError(tr("sync.missing_mod", mod=key))
        local = key.startswith("local:")
        if not local and not key.isdecimal():
            raise ValueError(tr("sync.unknown_mod", mod=key))
        mid = str(uuid4())
        dir_path = mod["path"]
        if self.prefix:
            try:
                dir_path = winepaths.to_wine(mod["path"], self.prefix)
            except ValueError:
                self.translation_fallback = True
        db.execute("""INSERT INTO mods
                   (id, steamId, name, displayName, dirPath, status, source, timeUpdated, createdDate, isNew)
                   VALUES (?,?,?,?,?,'ready_to_play',?,?,?,0)""",
                   (mid, None if local else key, Path(mod["path"]).name if local else None,
                    mod["name"], dir_path, "local" if local else "steam",
                    mod.get("updated") or None, int(time.time())))
        self.mod_ids[key] = mid
        self.dir_paths[key] = Path(mod["path"])
        return mid

    def apply(self, db, target, mods, rename):
        now = time.time_ns() // 1_000_000
        active = target["current"]
        owner = None
        if target["lists"].keys() - self.playset_ids.keys() and not rename:
            # Keep new private playsets in the same local profile as the active one.
            columns = {row[1] for row in db.execute("PRAGMA table_info(playsets)")}
            if "pdxUserId" in columns:
                row = db.execute("SELECT pdxUserId FROM playsets WHERE isActive AND NOT isRemoved").fetchone()
                owner = row[0] if row else None
        if self.state["current"] != active:
            db.execute("UPDATE playsets SET isActive=0 WHERE isActive AND NOT isRemoved")
        for name, pid in self.playset_ids.items():
            if name not in target["lists"] and name != rename:
                db.execute("UPDATE playsets SET isRemoved=1, isActive=0, updatedOn=? WHERE id=?", (now, pid))

        for name in target["lists"]:
            old = rename if rename and name == active else name
            pid = self.playset_ids.get(old)
            items = entries(target, name)
            changed = items != entries(self.state, old)
            if pid is None:
                pid = str(uuid4())
                db.execute("""INSERT INTO playsets (id,name,isActive,loadOrder,createdOn,updatedOn)
                              VALUES (?,?,0,'custom',?,?)""", (pid, name, now, now))
                if owner:
                    db.execute("UPDATE playsets SET pdxUserId=? WHERE id=?", (owner, pid))
            elif changed or old != name:
                db.execute("UPDATE playsets SET name=?,updatedOn=? WHERE id=?", (name, now, pid))
            if name == active and self.state["current"] != active:
                db.execute("UPDATE playsets SET isActive=1 WHERE id=?", (pid,))
            if not changed:
                continue
            db.execute("UPDATE playsets SET loadOrder='custom' WHERE id=?", (pid,))
            db.execute("DELETE FROM playsets_mods WHERE playsetId=?", (pid,))
            rows = []
            for pos, (key, enabled) in enumerate(items):
                mid = self.members.get(old, {}).get(key) or self.mod_ids.get(key)
                rows.append((pid, mid or self.register(db, key, mods), enabled, pos))
            db.executemany("""INSERT INTO playsets_mods (playsetId,modId,enabled,position)
                              VALUES (?,?,?,?)""", rows)


def connect(path, mode):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=" + mode, uri=True, timeout=1)


def read(path, prefix=None, workshop=None):
    if not path.is_file():
        return None
    try:
        with closing(connect(path, "ro")) as db:
            db.execute("BEGIN")
            return Launcher(db, prefix, workshop)
    except sqlite3.Error as exc:
        raise ValueError(tr("sync.read_failed", error=exc)) from exc


def backup(path, file):
    folder = file.parent / "backups"
    folder.mkdir(exist_ok=True)
    pair = Path(tempfile.mkdtemp(dir=folder, prefix=time.strftime("playlists-%Y%m%d-%H%M%S-")))
    (pair / file.name).write_bytes(file.read_bytes())
    # Use a separate reader while the writer holds BEGIN IMMEDIATE, including WAL pages.
    with closing(connect(path, "ro")) as source, closing(sqlite3.connect(pair / path.name)) as dest:
        source.backup(dest)


@contextmanager
def transaction(path, expected, target, mods, rename, backup_file, prefix=None, workshop=None):
    """Keep the database transaction open until the JSON replacement succeeds."""
    try:
        with closing(connect(path, "rw")) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            live = Launcher(db, prefix, workshop)
            if not matches(live.state, expected):
                raise Diverged(tr("sync.diverged"))
            if backup_file:
                backup(path, backup_file)
            if not matches(live.state, target):
                live.apply(db, target, mods, rename)
                live = Launcher(db, prefix, workshop)
                if not matches(live.state, target):
                    raise ValueError(tr("sync.verify_failed"))
            yield live
    except sqlite3.Error as exc:
        raise ValueError(tr("sync.write_failed", error=exc)) from exc

