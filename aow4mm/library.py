"""Read AoW4 package metadata, override records and Paradox playsets."""
from collections import defaultdict
from pathlib import Path
import os
import shutil
import tempfile
import json
import re
import struct
from hashlib import blake2b

from aow4mm.i18n import Message, tr
from aow4mm.locations import local_mods_dirs, suffix_paths
from aow4mm import playsets


ENTRY_ID = re.compile(r"\[#([0-9A-Fa-f]{16})\]")


def u32(data, pos):
    return struct.unpack_from("<I", data, pos)[0]


class _WorkBudget:
    """Bound total ACP parse work for one package() call.

    Directory entries can alias the same record many times, and nested
    aliased directories multiply that work quadratically (a crafted 32 KB
    ACP took ~15 s). Deduplication by offset (below) removes the repeated
    parsing; this budget is the backstop for overlapping-but-distinct
    offsets. Exceeding it raises ValueError, which package() already
    degrades to a partial parse. The limit is far above legitimate files:
    each hooked item costs only a handful of units.
    """

    LIMIT = 500_000

    def __init__(self):
        self.remaining = self.LIMIT
        self.field_cache = {}
        self.object_cache = {}
        self.string_cache = {}

    def charge(self, units=1):
        self.remaining -= units
        if self.remaining < 0:
            raise ValueError(tr("acp.invalid_directory"))


def fields(data, pos, budget=None):
    """Triumph object directory. Small offsets precede 32-bit entries."""
    if budget is not None and pos in budget.field_cache:
        budget.charge()
        return budget.field_cache[pos]
    n = data[pos]
    start = pos
    pos += 1
    large = 0
    if n & 128:
        large = u32(data, pos)
        pos += 4
        n &= 127
    mid = pos + 2 * n
    end = mid + 8 * large
    if end > len(data) or large > 100_000:
        raise ValueError(tr("acp.invalid_directory"))
    if budget is not None:
        budget.charge(1 + n + large)
    offsets = dict(struct.iter_unpack("<BB", data[pos:mid]))
    offsets.update(struct.iter_unpack("<II", data[mid:end]))
    result = {k: end + delta for k, delta in offsets.items()}
    if budget is not None:
        budget.field_cache[start] = result
    return result


def string(data, pos, budget=None):
    if budget is not None and pos in budget.string_cache:
        budget.charge()
        return budget.string_cache[pos]
    length = u32(data, pos)
    if length > 65536 or pos + 4 + length > len(data):
        raise ValueError(tr("acp.invalid_string"))
    if budget is not None:
        budget.charge(1 + length // 1024)
    raw = data[pos + 4:pos + 4 + length]
    try:
        result = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        result = raw.decode("cp1252", "replace").strip()
    if budget is not None:
        budget.string_cache[pos] = result
    return result


def objects(data, pos, code, budget=None):
    """Records in an array directory, each distinct offset parsed once.

    Aliased entries pointing at an already-seen record are skipped: they
    would yield identical fields, so results are unchanged.
    """
    key = (pos, code)
    if budget is not None and key in budget.object_cache:
        budget.charge()
        yield from budget.object_cache[key]
        return
    records = []
    seen = set()
    for _, start in sorted(fields(data, pos + 3, budget).items()):
        if budget is not None:
            budget.charge()
        if start in seen:
            continue
        seen.add(start)
        if data[start:start+4] != code:
            raise ValueError(tr("acp.unrecognized_record"))
        record = fields(data, start + 17, budget)
        records.append(record)
        yield record
    if budget is not None:
        budget.object_cache[key] = records


def package_names(data, root, budget=None):
    """Field 33 is a counted array of length-prefixed internal package names."""
    if 33 not in root:
        return []
    pos = root[33]
    end = min((p for p in root.values() if p > pos), default=len(data))
    count = u32(data, pos)
    pos += 4
    if count > 4096 or pos + count * 4 > end:
        raise ValueError(tr("acp.invalid_count"))
    result = []
    for _ in range(count):
        name = string(data, pos, budget)
        pos += 4 + u32(data, pos)
        if not name or pos > end:
            raise ValueError(tr("acp.invalid_requirement"))
        result.append(name)
    return result


def package(data, copies=None):
    """Only field 38 describes hooked packs. Field 26 also lists new packs.
    Entry field 3 identifies the target. Embedded references in field 1 can
    point into unrelated packs, so never treat them as additional edits.

    copies, if given, receives the mod's version of each entry by (pack, id).
    Entries stored without one are None.
    """
    info = {}
    hooks = {}
    budget = _WorkBudget()
    try:
        if data[:4] != b"CPR\0":
            raise ValueError(tr("acp.unknown_header"))
        root = fields(data, 36, budget)
        for k, key in [(20, "package"), (21, "title"), (23, "author")]:
            if k in root:
                info[key] = string(data, root[k], budget)
        try:
            info["requires"] = package_names(data, root, budget)
        except (ValueError, struct.error):
            info["partial"] = True
        if 38 in root:
            seen_arrays = set()
            seen_targets = set()
            for pack in objects(data, root[38], b"\x04\x12@\0", budget):
                name = string(data, pack[1], budget).upper()
                if not name.endswith(".RPK"):
                    raise ValueError(tr("acp.invalid_rpk"))
                entries = hooks.setdefault(name, set())
                # The same item array under the same pack name unions the
                # same IDs; processing it again cannot change the result.
                if 2 in pack and (name, pack[2]) not in seen_arrays:
                    seen_arrays.add((name, pack[2]))
                    for item in objects(data, pack[2], b"\x06\x12@\0", budget):
                        if (name, item[3]) in seen_targets:
                            continue
                        seen_targets.add((name, item[3]))
                        target = string(data, item[3], budget)
                        m = re.match(r"\[#([0-9A-Fa-f]{16})\]", target)
                        if m:
                            entries.add(m[1].upper())
                            if copies is not None:
                                size = item[2] - item[1] if 1 in item and 2 in item else 0
                                budget.charge(max(size, 0) // 4096)
                                copies[name, m[1].upper()] = data[item[1]:item[2]] if size > 0 else None
                        else:
                            info["partial"] = True
        elif b"\x04\x12@\0\x80" in data:
            raise ValueError(tr("acp.pack_location"))
    except (IndexError, KeyError, ValueError, struct.error):
        info["partial"] = True
        # Conservatively fall back to filenames only for unfamiliar formats.
        for m in re.finditer(rb"[\w &+'.()-]{1,180}\.rpk\b", data, re.I):
            hooks.setdefault(m[0].decode().strip().upper(), set())
    return info, hooks


def digest(data):
    return blake2b(data, digest_size=8).hexdigest()


def pack_entries(data):
    """All entries of an RPK as {id: (name, content)}. ValueError if unknown."""
    try:
        if data[:4] != b"RPK\0":
            raise ValueError(tr("acp.unknown_header"))
        start = fields(data, 176)[13]
        directory = data.index(b"\x02\x32\0\x33", start, start + 64)
        body = fields(data, fields(data, directory)[0x33])
        if 0x15 not in body:
            return {}
        starts = sorted(set(fields(data, body[0x15] + 3).values()))
        result = {}
        for pos, end in zip(starts, starts[1:] + [body.get(0x18, len(data))]):
            record = fields(data, pos + 4)
            match = ENTRY_ID.match(string(data, record[0x14])) if 0x14 in record else None
            if match:
                result[match[1].upper()] = (string(data, record[0x15]) if 0x15 in record else "", data[pos:end])
        return result
    except (IndexError, KeyError, struct.error) as error:
        raise ValueError(str(error)) from error


def base_entries(data, wanted):
    """Match text IDs and their little-endian binary copy in the RPK."""
    found = {}
    for m in re.finditer(rb"\[#([A-Fa-f0-9]{16})\]", data):
        key = m[1].decode().upper()
        if key not in wanted or m.start() < 4:
            continue
        size = u32(data, m.start() - 4)
        if not 19 <= size <= 256:
            continue
        i = m.start() + size
        marker = int(key, 16).to_bytes(8, "little")
        try:
            if data[i:i+8] == marker:
                name = string(data, i+8)
            else:
                name = string(data, i)
                j = i + 4 + u32(data, i)
                if data[j:j+8] != marker:
                    continue
            if name and name.isprintable():
                found[key] = name
        except (ValueError, struct.error):
            continue
    return found


def manifest(path):
    """Installed dates, subscriptions and waiting updates from Steam's ACF.

    An update is waiting when Steam knows a newer manifest than the installed one.
    """
    try:
        data = path.read_text("utf-8-sig", errors="replace")
    except OSError:
        return {}, None, set()
    installed, sep, details = data.partition('"WorkshopItemDetails"')
    stamps, subs, versions, waiting = {}, set(), {}, set()
    for section, subscribed in ((installed, False), (details, True)):
        for sid, body in re.findall(r'"(\d+)"\s*\{([^{}]*)\}', section):
            values = dict(re.findall(r'"(\w+)"\s*"(\d+)"', body))
            if "timeupdated" in values:
                stamps.setdefault(sid, int(values["timeupdated"]))
            version = versions.setdefault(sid, int(values.get("manifest", 0)))
            if version and int(values.get("latest_manifest", 0)) not in (0, version):
                waiting.add(sid)
            if subscribed and int(values.get("subscribedby", 0)):
                subs.add(sid)
    return stamps, subs if sep and subs else None, waiting


def clone_local(source, mods, acp_name=None, cancel=None):
    """Copy a complete Workshop directory. Publish only after a successful copy."""
    def guard(path):
        if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
            raise ValueError(tr("clone.linked_file", name=path.name))

    def check_entries(directory, entries):
        if cancel:
            cancel()
        for name in entries:
            guard(Path(directory) / name)
        return ()

    guard(source)
    acps = [p for p in suffix_paths(source, ".acp") if p.is_file()]
    if acp_name is not None:
        acps = [p for p in acps if p.name == acp_name]
    if len(acps) != 1:
        raise ValueError(tr("clone.choose_acp"))
    stem = acps[0].stem
    if (not stem or stem in (".", "..") or stem.endswith((" ", ".")) or
            (hasattr(os.path, "isreserved") and os.path.isreserved(stem))):
        raise ValueError(tr("clone.invalid_name"))
    if mods.resolve().is_relative_to(source.resolve()):
        raise ValueError(tr("clone.nested"))
    target = mods / stem
    if os.path.lexists(target):
        raise FileExistsError(tr("clone.folder_exists", path=target))
    mods.mkdir(exist_ok=True)
    if cancel:
        cancel()
    with tempfile.TemporaryDirectory(prefix=".aow4mm-copy-", dir=mods) as temp:
        staged = Path(temp) / "files"
        shutil.copytree(source, staged, ignore=check_entries, copy_function=shutil.copy2)
        if not (staged / acps[0].name).is_file():
            raise ValueError(tr("clone.files_changed"))
        if os.path.lexists(target):
            raise FileExistsError(tr("clone.collision", path=target))
        staged.rename(target)
    return target


def resolve_packages(mods, enabled=()):
    """Resolve field 33 against field 20, independent of Workshop display titles."""
    enabled = set(enabled)
    providers = defaultdict(set)
    for key, mod in mods.items():
        for name in mod.get("packages", []):
            providers[name.casefold()].add(key)
    for key, mod in mods.items():
        deps, issues = [], []
        for name in mod.get("requires", []):
            matches = providers[name.casefold()]
            if key in matches:
                continue
            # A Workshop package and its tracked local copy share an internal
            # identifier. Use the enabled copy, otherwise keep the original.
            if len(matches) > 1:
                originals = {mods[k].get("clone_of", k) for k in matches}
                if len(originals) == 1 and originals <= matches:
                    matches = (matches & enabled) or originals
            if len(matches) == 1:
                dep = next(iter(matches))
                if dep not in deps:
                    deps.append(dep)
            else:
                issues.append(Message("dependencies.multiple" if matches else "dependencies.missing", name=name))
        mod["deps"], mod["issues"] = deps, issues


class Library:
    def __init__(self, doc, game, workshop, prefix=None, cancel=None):
        self.doc, self.game, self.workshop = doc, game, workshop
        self.prefix = prefix
        self.mods, self.thumbs, self.names, self.warnings = {}, {}, {}, []
        # Game files that mods edit: paths, and a digest of every entry.
        self.packs, self.base = {}, {}
        self.launcher_path = doc / "launcher-v2.sqlite"
        self.launcher = None
        try:
            self.launcher = playsets.read(self.launcher_path, prefix, workshop)
        except ValueError as error:
            self.warnings.append(Message("library.sync_error", error=str(error)))
        rows = self.launcher.rows if self.launcher else {}
        self.labels = self.launcher.labels if self.launcher else {}
        stamps, subscriptions, waiting = manifest(workshop.parent.parent / "appworkshop_1669000.acf")
        if subscriptions is None:
            self.warnings.append(Message("library.subscriptions_unavailable"))
        local_dirs = local_mods_dirs(doc)
        if len(local_dirs) > 1:
            self.warnings.append(Message("library.mods_dirs_both", path=doc))
        elif not doc.is_dir():
            self.warnings.append(Message("library.missing_directory", path=doc))
        # The game creates no mods folder, so having none is normal.
        bases = [(workshop, False)] + [(base, True) for base in local_dirs]
        for base, local in bases:
            if not base.is_dir():
                self.warnings.append(Message("library.missing_directory", path=base))
                continue
            for folder in sorted(base.iterdir(), key=lambda p: (p.name.casefold(), p.name)):
                if cancel:
                    cancel()
                if not folder.is_dir() or (not local and not folder.name.isdecimal()):
                    continue
                key = "local:" + folder.name.casefold() if local else folder.name
                if local and key in self.mods:
                    # "Foo" and "foo" are distinct folders on a case-sensitive
                    # filesystem but share one casefolded key. Keep the first
                    # in sorted order and warn instead of silently overwriting.
                    self.warnings.append(Message("library.local_case_collision",
                                                 kept=self.mods[key]["path"], skipped=str(folder)))
                    continue
                try:
                    self.read(folder, key, local, rows.get(key, ("", 0)), stamps.get(key, 0),
                              not local and (key in subscriptions if subscriptions is not None
                                             else key in rows or not rows))
                except OSError as error:
                    self.warnings.append(Message("library.read_error", folder=folder.name, error=str(error)))
        missing = subscriptions if subscriptions is not None else {k for k in rows if k.isdecimal()}
        for key in missing - self.mods.keys():
            self.mods[key] = dict(name=rows.get(key, (key,))[0] or key, sub=True, missing=True,
                                  hooks={}, updated=stamps.get(key, 0))
        for key in waiting & self.mods.keys():
            self.mods[key]["newer"] = True
        resolve_packages(self.mods)
        wanted = defaultdict(set)
        for mod in self.mods.values():
            for pack, ids in mod["hooks"].items():
                wanted[pack].update(ids)
        for path in suffix_paths(game / "Content", ".rpk", recursive=True):
            if cancel:
                cancel()
            name = path.name.upper()
            if name in wanted:
                self.names.setdefault(name, {})
                try:
                    data = path.read_bytes()
                    self.packs.setdefault(name, []).append(path)
                    try:
                        entries = pack_entries(data)
                    except ValueError:
                        self.names[name].update(base_entries(data, wanted[name]))
                        continue
                    self.base.setdefault(name, {}).update({uid: digest(content) for uid, (_, content) in entries.items()})
                    self.names[name].update({uid: entries[uid][0] for uid in wanted[name]
                                             if uid in entries and entries[uid][0]})
                except OSError as error:
                    self.warnings.append(str(error))
        if not self.names and wanted:
            self.warnings.append(Message("library.unverified"))

    def read(self, folder, key, local, record, stamp, sub):
        acps = suffix_paths(folder, ".acp")
        if not acps and local:
            return
        try:
            meta = json.loads((folder / ".metadata/metadata.json").read_text("utf-8-sig"))
            if not isinstance(meta, dict):
                meta = {}
        except (OSError, ValueError):
            meta = {}
        info, hooks = {}, defaultdict(set)
        packages, requires, copies = [], [], {}
        for acp in acps:
            details, overrides = package(acp.read_bytes(), copies)
            if details.get("package"):
                packages.append(details["package"])
            requires.extend(details.get("requires", []))
            if info.get("partial"):
                details["partial"] = True
            info.update(details)
            for file, ids in overrides.items():
                hooks[file].update(ids)
        name = record[0] or meta.get("name") or info.get("title") or folder.name
        updated = stamp or record[1] or 0
        if local:
            updated = int(max((p.stat().st_mtime for p in folder.rglob("*") if p.is_file()
                               and not p.suffix.startswith(".~")), default=0))
        for root in [folder / ".metadata", folder]:
            try:
                candidates = sorted(root.iterdir(), key=lambda p: (p.name.casefold(), p.name))
            except OSError:
                candidates = []
            for thumb in candidates:
                if not thumb.name.casefold().startswith("thumbnail."):
                    continue
                if (thumb.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp") and
                        thumb.resolve().is_relative_to(folder.resolve()) and thumb.is_file()):
                    self.thumbs[key] = thumb
                    break
            if key in self.thumbs:
                break
        self.mods[key] = dict(name=str(name), author=info.get("author", ""), sub=sub, local=local,
                              packages=packages, requires=list(dict.fromkeys(requires)),
                              path=str(folder), missing=not acps, updated=updated, thumb=key in self.thumbs,
                              partial=info.get("partial", False), description=str(meta.get("short_description") or ""),
                              hooks={k: sorted(v) for k, v in sorted(hooks.items())},
                              prints={entry: digest(content) for entry, content in copies.items() if content})

