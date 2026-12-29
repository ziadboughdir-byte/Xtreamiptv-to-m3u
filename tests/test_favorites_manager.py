"""Unit tests for favorites_manager.py."""

import tempfile
import unittest
from pathlib import Path

from favorites_manager import FavoritesManager, mask_url_password


class TestFavoritesManager(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.storage = Path(self.tmpdir.name) / "favorites.json"
        self.manager = FavoritesManager(storage_file=str(self.storage), max_history=3)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_mask_url_password_query(self):
        url = "http://example.com:8080/player_api.php?username=alice&password=secret"
        masked = mask_url_password(url)
        self.assertNotIn("secret", masked)
        self.assertIn("username=alice", masked)

    def test_mask_url_password_userinfo(self):
        url = "http://alice:secret@example.com:8080/live"
        masked = mask_url_password(url)
        self.assertNotIn("secret", masked)
        self.assertIn("alice:", masked)

    def test_add_update_remove_favorite(self):
        self.manager.add_favorite("Server 1", "http://a.com/get.php?username=u&password=p", "note")
        self.assertEqual(len(self.manager.get_favorites()), 1)

        # Updating same URL shouldn't duplicate
        self.manager.add_favorite("Server 1 Updated", "http://a.com/get.php?username=u&password=p", "new")
        favs = self.manager.get_favorites()
        self.assertEqual(len(favs), 1)
        self.assertEqual(favs[0]["name"], "Server 1 Updated")
        self.assertEqual(favs[0]["notes"], "new")

        # Reload from disk
        reloaded = FavoritesManager(storage_file=str(self.storage))
        self.assertEqual(len(reloaded.get_favorites()), 1)

        self.assertTrue(self.manager.remove_favorite("http://a.com/get.php?username=u&password=p"))
        self.assertFalse(self.manager.remove_favorite("http://nonexistent.com"))
        self.assertEqual(len(self.manager.get_favorites()), 0)

    def test_history_dedup_and_limit(self):
        self.manager.add_history("http://1.com")
        self.manager.add_history("http://2.com")
        self.manager.add_history("http://3.com")
        self.manager.add_history("http://1.com")  # moves to front
        self.manager.add_history("http://4.com")  # evicts oldest (2.com)

        urls = [h["url"] for h in self.manager.get_history()]
        self.assertEqual(urls, ["http://4.com", "http://1.com", "http://3.com"])

        self.manager.clear_history()
        self.assertEqual(self.manager.get_history(), [])

    def test_export_and_import_json(self):
        export_path = Path(self.tmpdir.name) / "export.json"
        self.manager.add_favorite("Exported", "http://ex.com?username=u&password=p")
        self.manager.export_json(str(export_path))

        other = FavoritesManager(storage_file=str(Path(self.tmpdir.name) / "other.json"))
        count = other.import_json(str(export_path), merge=True)
        self.assertEqual(count, 1)
        self.assertEqual(other.get_favorites()[0]["name"], "Exported")


if __name__ == "__main__":
    unittest.main()
