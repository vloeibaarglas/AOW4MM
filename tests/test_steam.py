"""Steam sync robustness: bounded reads and honest checked/partial state."""
import io
import os
import unittest
from unittest.mock import patch

from aow4mm import steam


NEWS_OK = {"appnews": {"newsitems": [
    {"gid": "1", "title": "Manta 1.2 Update", "date": 100},
]}}


def detail(sid, result=1, app=1669000, title="Mod", creator="42", updated=90):
    return {"publishedfileid": sid, "result": result, "consumer_app_id": app,
            "title": title, "creator": creator, "time_updated": updated}


def workshop(*details):
    return {"response": {"publishedfiledetails": list(details)}}


class SteamSyncTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("STEAM_WEB_API_KEY", None)
        self.enterContext(patch.object(steam.time, "time", return_value=1000))

    def refresh(self, ids, previous, handler):
        with patch("aow4mm.steam.get", side_effect=handler):
            return steam.refresh(ids, previous)

    def test_response_read_is_bounded(self):
        self.assertEqual(steam.MAX_RESPONSE_BYTES, 16 * 1024 * 1024)
        response = io.BytesIO(b'{"ok": true}   ')
        with patch.object(steam, "MAX_RESPONSE_BYTES", 15), \
                patch("aow4mm.steam.urlopen", return_value=response) as urlopen:
            self.assertEqual(steam.get("example"), {"ok": True})
        urlopen.assert_called_once_with(steam.API + "example", None, timeout=15)

        oversized = io.BytesIO(b"x" * 16)
        with patch.object(steam, "MAX_RESPONSE_BYTES", 15), \
                patch("aow4mm.steam.urlopen", return_value=oversized):
            with self.assertRaises(steam.ResponseTooLarge):
                steam.get("example")

    def test_oversized_response_is_a_sync_failure(self):
        def handler(path, form=None):
            raise steam.ResponseTooLarge("too large")

        cache = self.refresh(["1"], {"checked": 123, "items": {}}, handler)
        self.assertEqual(cache["checked"], 123)
        self.assertEqual([w[0] for w in cache["warnings"]],
                         ["steam.news_error", "steam.workshop_error", "steam.partial"])
        self.assertEqual(cache["warnings"][0][1], {"error": "ResponseTooLarge"})

    def test_all_requests_fail_keeps_checked_timestamp(self):
        previous = {"checked": 123, "count": 7,
                    "patches": [{"title": "Old", "date": 50}],
                    "items": {"1": {"title": "Cached", "creator": "42",
                                     "updated": 80, "checked": 100}}}
        cache = self.refresh(["1"], previous, OSError("offline"))
        self.assertEqual(cache["checked"], 123)
        self.assertEqual(cache["count"], 0)
        self.assertEqual(cache["patches"], previous["patches"])
        self.assertEqual(cache["items"], previous["items"])
        self.assertEqual([w[0] for w in cache["warnings"]],
                         ["steam.news_error", "steam.workshop_error", "steam.partial"])

    def test_no_ids_and_news_failure_keeps_checked_timestamp(self):
        cache = self.refresh([], {"checked": 123}, OSError("offline"))
        self.assertEqual(cache["checked"], 123)
        self.assertEqual([w[0] for w in cache["warnings"]], ["steam.news_error"])

    def test_synced_cache_survives_a_restart(self):
        from aow4mm.manager import validate_steam
        cache = self.refresh([], {}, lambda path, form=None: NEWS_OK)
        self.assertEqual(cache["patches"], [dict(title="Manta 1.2 Update", date=100, gid="1")])
        self.assertEqual(validate_steam(cache), (cache, False))

    def test_release_history(self):
        titles = ["Age of Wonders 4: Manta 1.1 Hotfix - 06/11/2026", "The Silver Seas and Manta Update Out Now!",
                  "Mystic Update 1.1 Hotfix #2", "Empires & Ashes Expansion + Golem Update OUT NOW!",
                  "Archon Prophecy and Griffon Update are OUT NOW!", "The Watcher Update is Here!",
                  "PC Hotfix [26.05.23]", "Age of Wonders 4 - PC Hotfix #2 - 11/05/2023"]
        groups = steam.release_history([dict(title=t, date=100 - i) for i, t in enumerate(titles)])
        self.assertEqual([(g["name"], g["feature"], [(r["label"], r["kind"]) for r in g["releases"]]) for g in groups], [
            ("Manta", "The Silver Seas", [("1.1 Hotfix", "hotfix"), ("", "major")]),
            ("Mystic", "", [("1.1 Hotfix #2", "hotfix")]),
            ("Golem", "Empires & Ashes Expansion", [("", "major")]),
            ("Griffon", "Archon Prophecy", [("", "major")]),
            ("Watcher", "", [("", "major")]),
            ("", "", [("PC Hotfix", "hotfix"), ("PC Hotfix #2", "hotfix")])])

    def test_deleted_and_wrong_app_items_are_not_partial(self):
        def handler(path, form=None):
            if path == steam.NEWS:
                return NEWS_OK
            return workshop(
                detail("1", result=9),                 # deleted / unavailable
                detail("2", app=1234),                 # another game's item
                detail("3", title="Kept"),
            )

        cache = self.refresh(["1", "2", "3"], {"checked": 123}, handler)
        self.assertEqual(cache["warnings"], [])
        self.assertEqual(cache["checked"], 1000)
        self.assertEqual(cache["count"], 1)
        self.assertEqual(list(cache["items"]), ["3"])

    def test_omitted_item_is_genuinely_partial(self):
        def handler(path, form=None):
            return NEWS_OK if path == steam.NEWS else workshop(detail("1"))

        cache = self.refresh(["1", "2"], {}, handler)
        self.assertEqual(cache["warnings"],
                         [["steam.partial", {"count": 1, "total": 2}]])
        self.assertEqual(cache["checked"], 1000)

    def test_later_batch_failure_is_partial_but_checked(self):
        ids = [str(i) for i in range(1, 52)]

        def handler(path, form=None):
            if path == steam.NEWS:
                raise OSError("news offline")
            if form["itemcount"] == 1:
                raise OSError("workshop offline")
            return workshop(*[detail(form[f"publishedfileids[{i}]"])
                              for i in range(form["itemcount"])])

        cache = self.refresh(ids, {"checked": 123}, handler)
        self.assertEqual(cache["checked"], 1000)
        self.assertEqual(cache["count"], 50)
        self.assertEqual([w[0] for w in cache["warnings"]],
                         ["steam.news_error", "steam.workshop_error", "steam.partial"])
        self.assertEqual(cache["warnings"][-1][1], {"count": 50, "total": 51})

    def test_news_success_alone_updates_checked(self):
        def handler(path, form=None):
            if path == steam.NEWS:
                return NEWS_OK
            raise OSError("workshop offline")

        cache = self.refresh(["1"], {"checked": 123}, handler)
        self.assertEqual(cache["checked"], 1000)
        self.assertEqual(cache["newsTime"], 1000)
        self.assertEqual([w[0] for w in cache["warnings"]],
                         ["steam.workshop_error", "steam.partial"])

    def test_profile_success_alone_does_not_update_checked(self):
        os.environ["STEAM_WEB_API_KEY"] = "test-key"

        def handler(path, form=None):
            if path.startswith("ISteamUser/"):
                return {"response": {"players": [
                    {"steamid": "42", "personaname": "Creator"}]}}
            raise OSError("offline")

        previous = {"checked": 123,
                    "items": {"1": {"title": "Cached", "creator": "42",
                                     "updated": 80, "checked": 100}}}
        cache = self.refresh(["1"], previous, handler)
        self.assertEqual(cache["checked"], 123)
        self.assertEqual(cache["profiles"], {"42": "Creator"})

    def test_successful_sync_format_is_unchanged(self):
        os.environ["STEAM_WEB_API_KEY"] = "test-key"

        def handler(path, form=None):
            if path == steam.NEWS:
                return NEWS_OK
            if path.startswith("ISteamUser/"):
                return {"response": {"players": [
                    {"steamid": "42", "personaname": "Creator"}]}}
            return workshop(detail("1", title="Mod One"))

        cache = self.refresh(["1"], {"checked": 123}, handler)
        self.assertEqual(cache, {
            "checked": 1000,
            "items": {"1": {"title": "Mod One", "creator": "42",
                             "updated": 90, "checked": 1000}},
            "patches": [{"title": "Manta 1.2 Update", "date": 100, "gid": "1"}],
            "newsTime": 1000,
            "profiles": {"42": "Creator"},
            "warnings": [],
            "count": 1,
        })


if __name__ == "__main__":
    unittest.main()
