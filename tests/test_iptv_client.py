"""Unit tests for iptv_client.py."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from iptv_client import (
    IPTVClient,
    extract_m3u_categories,
    filter_m3u_content,
    normalize_xtream_url,
    parse_m3u_entries,
)


SAMPLE_M3U = "\n".join([
    "#EXTM3U",
    '#EXTINF:-1 tvg-logo="" group-title="Sports",BeIN Sports 1 HD',
    "http://example.com:8080/live/test/test/1.ts",
    '#EXTINF:-1 tvg-logo="" group-title="News",France 24',
    "http://example.com:8080/live/test/test/2.ts",
    '#EXTINF:-1 tvg-logo="" group-title="Sports",Canal+ Sport',
    "http://example.com:8080/live/test/test/3.ts",
])


class TestHelpers(unittest.TestCase):
    def test_normalize_xtream_url(self):
        self.assertEqual(
            normalize_xtream_url("http://host:8080/get.php?username=u&password=p&type=m3u_plus"),
            "http://host:8080/player_api.php?username=u&password=p",
        )
        self.assertEqual(
            normalize_xtream_url("http://host:8080/live/u/p/1234.ts"),
            "http://host:8080/player_api.php?username=u&password=p",
        )
        self.assertIsNone(normalize_xtream_url("not-a-url"))
        self.assertIsNone(normalize_xtream_url("m3u"))

    def test_parse_and_extract_categories(self):
        entries = parse_m3u_entries(SAMPLE_M3U)
        self.assertEqual(len(entries), 3)
        self.assertEqual(extract_m3u_categories(SAMPLE_M3U), ["News", "Sports"])

    def test_filter_m3u_plain_and_category(self):
        filtered, count = filter_m3u_content(SAMPLE_M3U, query="sport", category="Sports")
        self.assertEqual(count, 2)
        self.assertIn("BeIN Sports 1 HD", filtered)
        self.assertNotIn("France 24", filtered)

    def test_filter_m3u_regex(self):
        filtered, count = filter_m3u_content(SAMPLE_M3U, query=r"France\s+\d+", use_regex=True)
        self.assertEqual(count, 1)
        self.assertIn("France 24", filtered)


class TestIPTVClient(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.client = IPTVClient(
            "http://example.com:8080/player_api.php?username=test&password=test",
            use_cache=False,
        )

    def test_parse_url_basic(self):
        host, port, username, password = self.client.parse_url()
        self.assertEqual((host, port, username, password), ("example.com", 8080, "test", "test"))

    def test_parse_url_no_port(self):
        client = IPTVClient("http://example.com/player_api.php?username=test&password=test")
        self.assertEqual(client.parse_url(), ("example.com", 80, "test", "test"))

    def test_parse_url_https(self):
        client = IPTVClient("https://example.com/player_api.php?username=test&password=test")
        self.assertEqual(client.parse_url(), ("example.com", 443, "test", "test"))

    def test_construct_base_url(self):
        self.client.parse_url()
        self.assertEqual(self.client.construct_base_url(), "http://example.com:8080")

    def test_get_epg_url(self):
        self.assertEqual(
            self.client.get_epg_url(),
            "http://example.com:8080/xmltv.php?username=test&password=test",
        )

    def test_save_m3u(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            dest = str(Path(tmpdir) / "out.m3u")
            saved = self.client.save_m3u(SAMPLE_M3U, dest)
            self.assertEqual(saved, dest)
            self.assertEqual(Path(dest).read_text(encoding="utf-8"), SAMPLE_M3U)

    async def test_generate_m3u(self):
        async def fake_fetch(_session, _url, method="POST", data=None, headers=None):
            action = (data or {}).get("action")
            if action == "get_live_categories":
                return '[{"category_id": "1", "category_name": "Sports"}]'
            if action == "get_live_streams":
                return '[{"stream_id": 10, "name": "Sport TV", "category_id": "1", "stream_icon": "logo.png"}]'
            return "[]"

        with patch.object(self.client, "fetch", side_effect=fake_fetch):
            m3u = await self.client.generate_m3u()
            self.assertIn("#EXTM3U", m3u)
            self.assertIn('group-title="Sports",Sport TV', m3u)
            self.assertIn("/live/test/test/10.ts", m3u)

    async def test_generate_series_m3u_with_progress(self):
        async def fake_fetch(_session, url, method="POST", data=None, headers=None):
            action = (data or {}).get("action")
            if action == "get_series_categories":
                return '[{"category_id": "5", "category_name": "Drama"}]'
            if action == "get_series":
                return '[{"series_id": 99, "name": "Demo Show", "category_id": "5", "cover": "c.jpg"}]'
            if "get_series_info" in url:
                return '{"episodes": {"1": [{"id": 501, "episode_num": 1, "title": "Pilot", "container_extension": "mkv"}]}}'
            return "{}"

        progress_events = []
        with patch.object(self.client, "fetch", side_effect=fake_fetch):
            m3u = await self.client.generate_series_m3u(
                progress_callback=lambda c, t: progress_events.append((c, t))
            )
            self.assertIn('group-title="Drama",Pilot', m3u)
            self.assertIn("/series/test/test/501.mkv", m3u)
            self.assertEqual(progress_events, [(1, 1)])

    async def test_test_channels_reports_progress(self):
        progress_events = []
        with patch.object(
            self.client, "_test_single_channel", new=AsyncMock(side_effect=[True, False, True])
        ):
            results = await self.client.test_channels(
                SAMPLE_M3U,
                progress_callback=lambda c, t: progress_events.append((c, t)),
            )
        self.assertEqual(results["total"], 3)
        self.assertEqual(results["working"], 2)
        self.assertEqual(results["failed"], 1)
        self.assertEqual(len(progress_events), 3)
        self.assertEqual(progress_events[-1], (3, 3))


if __name__ == "__main__":
    unittest.main()
