import os
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import mlo_verify_fix as verify


class FakeStaticList:
    """In-memory MDBList static list that reads items back like the real API.

    Read items carry the TMDB id as plain ``id`` and ``imdb_id`` (may be None),
    as seen on https://mdblist.com/lists/<user>/<slug>/json.
    """

    def __init__(self, movies=None, shows=None):
        self.items = {"movies": list(movies or []), "shows": list(shows or [])}
        self.add_calls = []
        self.remove_calls = []

    def get_list_items(self, list_id):
        return {key: [dict(item) for item in value] for key, value in self.items.items()}

    @staticmethod
    def _matches(stored, entry):
        if entry.get("imdb") and stored.get("imdb_id") == entry["imdb"]:
            return True
        return entry.get("tmdb") is not None and stored.get("id") == entry["tmdb"]

    def remove_items(self, list_id, movies=None, shows=None):
        self.remove_calls.append((movies, shows))
        for section, entries in (("movies", movies or []), ("shows", shows or [])):
            self.items[section] = [
                stored for stored in self.items[section]
                if not any(self._matches(stored, entry) for entry in entries)
            ]

    def add_items(self, list_id, movies=None, shows=None):
        self.add_calls.append((movies, shows))
        next_id = 900000
        for section, entries in (("movies", movies or []), ("shows", shows or [])):
            for entry in entries:
                next_id += 1
                self.items[section].append({
                    "id": entry.get("tmdb", next_id),
                    "imdb_id": entry.get("imdb"),
                })


class VerifyWriteIdTests(unittest.TestCase):
    def test_verified_xfiles_cut_uses_original_imdb_id(self):
        sync = Mock()
        sync.logger = Mock()
        item = {
            "title": "The X-Files: I Want to Believe – Vrach Frankenshteyn",
            "year": 2026,
            "type": "movie",
            "tmdb_id": 1754069,
        }

        movies, shows, rows = verify._target_payload(sync, [item])

        self.assertEqual(movies, [{"imdb": "tt0443701"}])
        self.assertEqual(shows, [])
        self.assertEqual(rows[0]["imdb"], "tt0443701")
        self.assertIsNone(rows[0]["tmdb"])

    def test_tmdb_external_ids_enrich_tmdb_only_match(self):
        sync = Mock()
        sync.TMDB_API_BASE = "https://api.themoviedb.org/3"
        sync.logger = Mock()
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"imdb_id": "tt7654321"}
        sync.requests.get.return_value = response
        sync.requests.RequestException = Exception

        item = {
            "title": "Example Show",
            "year": 2026,
            "type": "show",
            "tmdb_id": 328337,
        }

        with patch.dict(os.environ, {"TMDB_API_KEY": "secret"}):
            movies, shows, rows = verify._target_payload(sync, [item])

        self.assertEqual(movies, [])
        self.assertEqual(shows, [{"imdb": "tt7654321"}])
        self.assertEqual(rows[0]["imdb"], "tt7654321")
        sync.requests.get.assert_called_once_with(
            "https://api.themoviedb.org/3/tv/328337/external_ids",
            params={"api_key": "secret"},
            timeout=15,
        )

    def test_tmdb_only_stays_tmdb_when_no_external_imdb_exists(self):
        sync = Mock()
        sync.TMDB_API_BASE = "https://api.themoviedb.org/3"
        sync.logger = Mock()
        response = Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {"imdb_id": None}
        sync.requests.get.return_value = response
        sync.requests.RequestException = Exception

        item = {
            "title": "Bluey Compilations",
            "year": 2026,
            "type": "show",
            "tmdb_id": 328337,
        }

        with patch.dict(os.environ, {"TMDB_API_KEY": "secret"}):
            movies, shows, rows = verify._target_payload(sync, [item])

        self.assertEqual(movies, [])
        self.assertEqual(shows, [{"tmdb": 328337}])
        self.assertIsNone(rows[0]["imdb"])
        self.assertEqual(rows[0]["tmdb"], 328337)


class TmdbOnlyExistingItemTests(unittest.TestCase):
    def _sync(self):
        sync = Mock()
        sync.DRY_RUN = False
        sync.logger = Mock()
        verify.install(sync)
        return sync

    def test_read_items_expose_tmdb_as_plain_id(self):
        self.assertEqual(
            verify._ids({"id": 328337, "imdb_id": None}),
            {("tmdb", "328337")},
        )

    def test_remove_payload_uses_plain_id_for_tmdb_only_items(self):
        movies, shows = verify._remove_payload({
            "movies": [{"id": 1631887, "imdb_id": None, "title": "Matchbox"}],
            "shows": [{"id": 1399, "imdb_id": "tt0944947"}],
        })
        self.assertEqual(movies, [{"tmdb": 1631887}])
        self.assertEqual(shows, [{"imdb": "tt0944947", "tmdb": 1399}])

    def test_tmdb_only_leftover_is_removed_and_new_items_are_added(self):
        # Reproduces lists stuck at one leftover item without IMDb id
        # (e.g. "Bluey Compilations"), which made every later sync abort.
        sync = self._sync()
        mdb = FakeStaticList(shows=[
            {"id": 328337, "imdb_id": None, "title": "Bluey Compilations"},
        ])
        items = [
            {"title": "Loki", "year": 2021, "type": "show", "imdb_id": "tt9140554"},
            {"title": "Scrubs", "year": 2001, "type": "show", "imdb_id": "tt0285403"},
        ]

        with patch.dict(os.environ, {"TMDB_API_KEY": ""}):
            result = sync.sync_items(mdb, 4711, items, "Top 10 Disney+ TV Shows Today")

        self.assertTrue(result)
        self.assertEqual(mdb.remove_calls, [(None, [{"tmdb": 328337}])])
        self.assertEqual(
            mdb.add_calls,
            [(None, [{"imdb": "tt9140554"}, {"imdb": "tt0285403"}])],
        )
        self.assertEqual(
            sorted(item["imdb_id"] for item in mdb.items["shows"]),
            ["tt0285403", "tt9140554"],
        )


if __name__ == "__main__":
    unittest.main()
