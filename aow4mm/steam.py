"""Public Steam Web API. Only Workshop item IDs go into the item query."""
from copy import deepcopy
import json
import os
import re
import time
from urllib.parse import urlencode
from urllib.request import urlopen
from aow4mm.i18n import tr

API = "https://api.steampowered.com/"
NEWS = "ISteamNews/GetNewsForApp/v2/?appid=1669000&count=500&maxlength=100&feeds=steam_community_announcements"
MAX_RESPONSE_BYTES = 16 * 1024 * 1024


class ResponseTooLarge(ValueError):
    pass


def get(path, form=None):
    body = urlencode(form).encode() if form else None
    with urlopen(API + path, body, timeout=15) as response:
        payload = response.read(MAX_RESPONSE_BYTES + 1)
    if len(payload) > MAX_RESPONSE_BYTES:
        raise ResponseTooLarge("Steam response exceeds 16 MiB")
    return json.loads(payload)


def released(title):
    if re.search(r"beta|dev diary|coming|preview|upcoming|announcement|tomorrow", title, re.I):
        return False
    return bool(re.search(
        r"\b(?:hotfix|minor patch)\b|\b\d+(?:\.\d+)+\s+update\b|"
        r"\bupdate\s+(?:\d+\.\d+|(?:is |are )?(?:out now|here))\b", title, re.I))


def _short_title(title):
    return re.sub(r"^Age of Wonders 4\s*[:–—-]\s*", "", title.strip(), flags=re.I)


def _version(title):
    """Split a short title into (codename, number, hotfix), or None."""
    # The version must adjoin 'update' or 'hotfix'. Dates like [26.05.23] aren't versions.
    match = re.search(r"\b(?:update|hotfix)\s+(\d+(?:\.\d+)+)\b|"
                      r"\b(\d+(?:\.\d+)+)\s+(?:update|hotfix)\b", title, re.I)
    if not match:
        return None
    hotfix = re.search(r"\bhotfix(?:\s*#\d+)?", title, re.I)
    return title[:match.start()].strip(" :-–—"), match[1] or match[2], hotfix[0] if hotfix else ""


def versioned_updates(patches):
    """Normalize e.g. 'Wolf Update 1.2' and 'Manta 1.2 Update' from Steam history."""
    updates = []
    for patch in patches:
        title = patch.get("title", "").strip()
        if not released(title) or not patch.get("date"):
            continue
        version = _version(_short_title(title))
        if version:
            updates.append(dict(label=" ".join(filter(None, version)), date=patch["date"]))
    return sorted(updates, key=lambda update: -update["date"])


def release_history(patches):
    """Group announcements by update codename, newest first.

    Paradox names each major update ("The Silver Seas and Manta Update Out
    Now!") and numbers its follow-ups ("Manta 1.2 Update"). Anything else
    joins a group without a name.
    """
    groups = []
    for patch in sorted(patches, key=lambda p: -p.get("date", 0)):
        title = _short_title(patch.get("title", ""))
        version = _version(title)
        major = re.match(r"(?:(?P<feature>.+?)\s*(?:\band\b|&|\+)\s*)?(?:the\s+)?(?P<name>\w+)\s+update\s+"
                         r"(?:is\s+|are\s+)?(?:out now|here)\b", title, re.I)
        feature = ""
        if version:
            name, number, hotfix = version
            label, kind = " ".join(filter(None, (number, hotfix))), "hotfix" if hotfix else "update"
        elif major:
            name, feature, label, kind = major["name"], major["feature"] or "", "", "major"
        else:
            # Drop a trailing date; the list has its own date column.
            label = re.sub(r"[\s\[(–—-]*\d{1,2}[./]\d{1,2}[./]\d{2,4}[\])]?$", "", title)
            name, kind = "", "hotfix" if re.search(r"hotfix|patch", title, re.I) else "update"
        if not groups or groups[-1]["name"] != name:
            groups.append(dict(name=name, feature="", releases=[]))
        groups[-1]["feature"] = groups[-1]["feature"] or feature
        groups[-1]["releases"].append(dict(label=label, kind=kind, date=patch.get("date", 0),
                                           title=patch.get("title", ""), gid=patch.get("gid")))
    return groups


def news_url(gid=None):
    """Steam page of one announcement, or the news list for older caches."""
    page = "https://store.steampowered.com/news/app/1669000"
    return f"{page}/view/{gid}" if isinstance(gid, str) and gid.isdecimal() else page


def refresh(ids, previous, cancel=None):
    if cancel:
        cancel()
    cache = deepcopy(previous)
    items = cache.setdefault("items", {})
    warnings = []
    now = int(time.time())
    # "checked" means at least one primary response (news with releases, or a
    # fully processed Workshop batch) succeeded. Profile lookups are auxiliary
    # and do not count on their own.
    successful = False
    try:
        news = get(NEWS)["appnews"]["newsitems"]
        if not isinstance(news, list):
            raise TypeError("newsitems is not a list")
        releases = {i["gid"]: dict(title=i["title"], date=int(i["date"]), gid=str(i["gid"]))
                    for i in news if released(i["title"])}
        if not releases:
            raise ValueError(tr("steam.no_releases"))
        cache["patches"] = sorted(releases.values(), key=lambda p: -p["date"])
        cache["newsTime"] = now
        successful = True
    except (OSError, ValueError, KeyError, TypeError) as exc:
        warnings.append(["steam.news_error", {"error": type(exc).__name__}])
    counted = set()
    answered = set()
    ids = list(dict.fromkeys(sid for sid in ids if sid.isdecimal()))
    for i in range(0, len(ids), 50):
        if cancel:
            cancel()
        batch = ids[i:i+50]
        batch_ids = set(batch)
        form = {f"publishedfileids[{n}]": sid for n, sid in enumerate(batch)}
        form["itemcount"] = len(batch)
        try:
            result = get("ISteamRemoteStorage/GetPublishedFileDetails/v1/", form)
            details = result["response"]["publishedfiledetails"]
            if not isinstance(details, list):
                raise TypeError("publishedfiledetails is not a list")
            for r in details:
                sid = str(r["publishedfileid"])
                if sid not in batch_ids:
                    continue
                # Any fully returned entry answers that ID, including deleted
                # or unavailable items and items for another app. Only usable
                # Age of Wonders 4 details update the cache and count.
                if r["result"] == 1 and int(r["consumer_app_id"]) == 1669000:
                    items[sid] = dict(title=r["title"], creator=str(r["creator"]),
                                      updated=int(r["time_updated"]), checked=now)
                    counted.add(sid)
                answered.add(sid)
            successful = True
        except (OSError, ValueError, KeyError, TypeError) as exc:
            warnings.append(["steam.workshop_error", {"error": type(exc).__name__}])
            break
    count = len(counted)
    if len(answered) < len(ids):
        warnings.append(["steam.partial", {"count": count, "total": len(ids)}])
    key = os.getenv("STEAM_WEB_API_KEY")
    if key:
        creators = sorted({items[sid]["creator"] for sid in ids if sid in items})
        for i in range(0, len(creators), 100):
            if cancel:
                cancel()
            params = urlencode(dict(key=key, steamids=",".join(creators[i:i+100])))
            try:
                result = get("ISteamUser/GetPlayerSummaries/v2/?" + params)
                for profile in result["response"]["players"]:
                    cache.setdefault("profiles", {})[str(profile["steamid"])] = profile["personaname"]
            except (OSError, ValueError, KeyError, TypeError):
                warnings.append(["steam.profile_error", {}])
                break
    if cancel:
        cancel()
    cache["warnings"] = warnings
    if successful:
        cache["checked"] = now
    cache["count"] = count
    return cache


def warning_messages(cache):
    # Older caches stored English strings. A sync replaces them with keyed
    # messages. Validation whitelists keyed warnings on load; this stays
    # defensive so a malformed in-memory cache can never crash the view.
    messages = []
    for item in cache.get("warnings", []):
        if isinstance(item, str):
            messages.append(item)
            continue
        try:
            messages.append(tr(item[0], **item[1]))
        except (KeyError, TypeError, IndexError, ValueError):
            continue
    return messages


def check_hooks(mod, rpk_times):
    """Compare distinct game files with the installed mod to the nearest second."""
    when = mod.get("installed") or mod.get("updated")
    hooks = mod.get("hooks", {})
    stale = [pack for pack in hooks if when and rpk_times.get(pack, 0) > when]
    unknown = [pack for pack in hooks if not when or not rpk_times.get(pack)]
    if stale:
        label = tr("hooks.outdated_one" if len(stale) == 1 else "hooks.outdated_many", count=len(stale))
        status = "stale"
    elif unknown or mod.get("partial") or mod.get("missing"):
        label, status = tr("hooks.unknown"), "unknown"
    elif not hooks:
        label, status = tr("hooks.none"), "none"
    elif mod.get("behind"):
        label, status = tr("hooks.current"), "current"
    else:
        label, status = tr("hooks.zero"), "current"
    mod.update(stale=stale, unknown_hooks=unknown, hook_label=label, hook_status=status)


def enrich(mods, cache, rpk_times=None):
    patches = cache.get("patches", [])
    result = {}
    # Keep one stable sort key per uploader even when package credits differ.
    aliases = {}
    for key, mod in mods.items():
        creator = cache.get("items", {}).get(key, {}).get("creator")
        if creator and mod.get("author"):
            aliases.setdefault(creator, mod["author"])
    for key, mod in mods.items():
        record = cache.get("items", {}).get(key, {})
        creator = record.get("creator", "")
        uploader = cache.get("profiles", {}).get(creator) or aliases.get(creator) or mod.get("author")
        stamp = record.get("updated", 0)
        installed = mod["updated"]
        source = tr("source.local") if mod.get("local") else tr("source.manifest")
        if mod.get("clone_date"):
            source = tr("source.clone")
        if stamp and stamp >= installed:
            source = tr("steam.workshop")
        date = max(stamp, installed)
        behind = sum(p["date"] > date for p in patches) if patches and date else None
        result[key] = dict(mod, name=record.get("title") or mod["name"],
                           uploader=uploader or creator or tr("common.unknown"), creator=creator, updated=date,
                           installed=installed or stamp, source=source, behind=behind,
                           pending=bool(installed and stamp > installed))
        check_hooks(result[key], rpk_times or {})
    return result

