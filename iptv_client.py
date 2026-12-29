import asyncio
import datetime
import json
import platform
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import aiohttp

from cache import ServerCache
from config_manager import CONFIG
from logger import get_logger

if platform.system() == "Windows":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

logger = get_logger("iptv_client")

DEFAULT_USER_AGENT = "Dalvik/2.1.0 (Linux; U; Android 14; 22101320G Build/UKQ1.231003.002)"
RADIO_KEYWORDS = ("radio", "radiostation", "station", "fm", "am", "radiostations")
GROUP_TITLE_RE = re.compile(r'group-title="([^"]*)"')


def normalize_xtream_url(url_str: str) -> Optional[str]:
    """Clean and convert an IPTV URL (including get.php or direct stream URLs) to player_api.php format."""
    if not url_str or url_str.strip().lower() in ("m3u", ""):
        return None
    url = url_str.strip()
    if not url.startswith(("http://", "https://")):
        return None

    parsed = urlparse(url)
    if not parsed.netloc:
        return None

    username: Optional[str] = None
    password: Optional[str] = None
    host_port = f"{parsed.scheme}://{parsed.netloc}"

    if "get.php" in url or "player_api.php" in url:
        query = parse_qs(parsed.query)
        username = query.get("username", [None])[0]
        password = query.get("password", [None])[0]
    else:
        path_parts = [p for p in parsed.path.split("/") if p]
        if len(path_parts) >= 3:
            username = path_parts[-3]
            password = path_parts[-2]
        else:
            query = parse_qs(parsed.query)
            username = parsed.username or query.get("username", [None])[0]
            password = parsed.password or query.get("password", [None])[0]

    if not (username and password):
        return None
    return f"{host_port}/player_api.php?username={username}&password={password}"


def parse_m3u_entries(m3u_content: str) -> List[Tuple[str, str]]:
    """Parse M3U content into a list of (extinf_line, url_line) tuples."""
    lines = m3u_content.splitlines()
    entries: List[Tuple[str, str]] = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("#EXTINF:") and i + 1 < len(lines):
            entries.append((lines[i], lines[i + 1].strip()))
            i += 2
            continue
        i += 1
    return entries


def extract_m3u_categories(m3u_content: str) -> List[str]:
    """Return sorted unique group-title category names present in M3U content."""
    categories = set()
    for extinf, _ in parse_m3u_entries(m3u_content):
        match = GROUP_TITLE_RE.search(extinf)
        if match and match.group(1):
            categories.add(match.group(1))
    return sorted(categories, key=str.lower)


def filter_m3u_content(
    m3u_content: str,
    query: str = "",
    category: str = "",
    use_regex: bool = False,
) -> Tuple[str, int]:
    """
    Filter M3U entries by name (plain substring or regex) and optional group-title category.

    Returns:
        (filtered_m3u_text, matched_entry_count)
    """
    entries = parse_m3u_entries(m3u_content)
    query = query.strip()
    category = category.strip()

    compiled_re: Optional[re.Pattern] = None
    if query and use_regex:
        compiled_re = re.compile(query, re.IGNORECASE)

    filtered_lines = ["#EXTM3U"]
    count = 0
    for extinf, stream_url in entries:
        if category and category != "All Categories":
            match = GROUP_TITLE_RE.search(extinf)
            entry_cat = match.group(1) if match else ""
            if entry_cat != category:
                continue

        channel_name = extinf.split(",", 1)[1].strip() if "," in extinf else ""
        if query:
            if compiled_re is not None:
                if not compiled_re.search(channel_name):
                    continue
            elif query.lower() not in channel_name.lower():
                continue

        filtered_lines.append(extinf)
        filtered_lines.append(stream_url)
        count += 1

    return "\n".join(filtered_lines), count


class IPTVClient:
    """Async client for interacting with Xtream Codes IPTV servers."""

    # Global cache shared across instances
    _global_cache = ServerCache(
        max_age_seconds=CONFIG.get("cache", "max_age_seconds", 300),
        max_items=CONFIG.get("cache", "max_items", 100),
    )

    def __init__(self, url: str, use_cache: bool = True):
        self.url = url
        self.host: Optional[str] = None
        self.port: Optional[int] = None
        self.username: Optional[str] = None
        self.password: Optional[str] = None
        self.scheme: str = "http"
        self.use_cache = use_cache
        self.cache_key: Optional[str] = None

    def _get_user_agent(self) -> str:
        return str(CONFIG.get("network", "user_agent", DEFAULT_USER_AGENT))

    def _get_request_timeout(self) -> int:
        return int(CONFIG.get("network", "request_timeout", 15))

    def _get_display_password(self) -> str:
        show_password = CONFIG.get("ui", "show_password", False)
        if show_password and self.password:
            return self.password
        return str(CONFIG.get("security", "password_mask", "••••••••"))

    def parse_url(self) -> Tuple[Optional[str], Optional[int], Optional[str], Optional[str]]:
        """Parse URL to extract host, port, username, and password."""
        if not self.url.startswith(("http://", "https://")):
            raise ValueError("Invalid URL format. Must start with 'http://' or 'https://'.")

        parsed = urlparse(self.url)
        self.scheme = parsed.scheme
        self.host = parsed.hostname
        if not self.host:
            raise ValueError("Invalid host in URL.")

        self.port = parsed.port
        if not self.port:
            self.port = 443 if self.scheme == "https" else 80

        self.username = parsed.username
        self.password = parsed.password

        if not self.username or not self.password:
            qs = parse_qs(parsed.query)
            self.username = self.username or qs.get("username", [None])[0]
            self.password = self.password or qs.get("password", [None])[0]

        if not self.username or not self.password:
            raise ValueError("Username and password must be provided in URL or query params.")

        return self.host, self.port, self.username, self.password

    def construct_base_url(self) -> str:
        """Construct base URL for requests."""
        default_port = 443 if self.scheme == "https" else 80
        port_str = f":{self.port}" if self.port != default_port else ""
        return f"{self.scheme}://{self.host}{port_str}"

    def get_epg_url(self) -> str:
        """Return the standard Xtream Codes XMLTV EPG URL."""
        self.parse_url()
        base_url = self.construct_base_url()
        return f"{base_url}/xmltv.php?username={self.username}&password={self.password}"

    def _build_api_headers(self, base_url: str, form_encoded: bool = False) -> Dict[str, str]:
        headers = {"Referer": base_url, "Host": self.host or ""}
        if form_encoded:
            headers["Content-Type"] = "application/x-www-form-urlencoded; charset=utf-8"
        return headers

    async def fetch(
        self,
        session: aiohttp.ClientSession,
        url: str,
        method: str = "GET",
        data: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
    ) -> str:
        """Perform an async HTTP request with configurable User-Agent and timeout."""
        default_headers = {
            "Accept": "*/*",
            "User-Agent": self._get_user_agent(),
            "Accept-Language": "en-US,en;q=0.5",
        }
        if headers:
            default_headers.update(headers)

        timeout = aiohttp.ClientTimeout(total=self._get_request_timeout())
        try:
            async with session.request(
                method, url, data=data, headers=default_headers, timeout=timeout
            ) as resp:
                resp.raise_for_status()
                return await resp.text()
        except aiohttp.ClientError as e:
            logger.error("HTTP %s failed for %s: %s", method, urlparse(url).netloc, e)
            raise Exception(f"HTTP request failed: {e}")

    async def _fetch_api_json(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        action: str,
        extra_params: Optional[Dict[str, Any]] = None,
        method: str = "POST",
    ) -> Any:
        """Fetch JSON payload from player_api.php for a given action."""
        params: Dict[str, Any] = {
            "username": self.username,
            "password": self.password,
            "action": action,
        }
        if extra_params:
            params.update(extra_params)

        api_url = f"{base_url}/player_api.php"
        if method.upper() == "GET":
            query = "&".join(f"{k}={v}" for k, v in params.items())
            resp_text = await self.fetch(
                session,
                f"{api_url}?{query}",
                method="GET",
                headers=self._build_api_headers(base_url),
            )
        else:
            resp_text = await self.fetch(
                session,
                api_url,
                method="POST",
                data=params,
                headers=self._build_api_headers(base_url, form_encoded=True),
            )
        return json.loads(resp_text) if resp_text else []

    async def _fetch_category_map(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        action: str,
    ) -> Dict[str, str]:
        """Fetch Xtream categories and map category_id -> category_name."""
        categories = await self._fetch_api_json(session, base_url, action)
        if not isinstance(categories, list):
            return {}
        return {
            str(c["category_id"]): str(c["category_name"])
            for c in categories
            if isinstance(c, dict) and "category_id" in c and "category_name" in c
        }

    def _build_m3u(
        self,
        items: List[Dict[str, Any]],
        cat_map: Dict[str, str],
        url_builder: Callable[[Dict[str, Any], str], Optional[str]],
        name_filter: Optional[Callable[[str], bool]] = None,
        icon_key: str = "stream_icon",
    ) -> str:
        """Build an M3U playlist string from Xtream API stream objects."""
        m3u_lines = ["#EXTM3U"]
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            if not name:
                continue
            if name_filter and not name_filter(name):
                continue

            stream_url = url_builder(item, name)
            if not stream_url:
                continue

            cat_id = str(item.get("category_id", ""))
            cat_name = cat_map.get(cat_id, "Unknown")
            icon = str(item.get(icon_key, "") or "")

            m3u_lines.append(f'#EXTINF:-1 tvg-logo="{icon}" group-title="{cat_name}",{name}')
            m3u_lines.append(stream_url)

        return "\n".join(m3u_lines)

    async def _safe_count_action(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        action: str,
    ) -> int:
        """Fetch list count for a player_api action, returning 0 on error."""
        try:
            data = await self._fetch_api_json(session, base_url, action, method="GET")
            return len(data) if isinstance(data, list) else 0
        except Exception as e:
            logger.warning("Could not count %s for %s: %s", action, self.host, e)
            return 0

    async def get_server_info(self) -> Dict[str, Any]:
        """Fetch and parse server/user info, with fallback for get.php only servers."""
        self.parse_url()
        self.cache_key = f"server_info_{self.host}_{self.username}"
        cache_enabled = self.use_cache and CONFIG.get("cache", "enabled", True)

        if cache_enabled:
            cached = self._global_cache.get(self.cache_key)
            if cached:
                logger.info("Cache hit for %s", self.cache_key)
                return cached

        base_url = self.construct_base_url()
        api_url = f"{base_url}/player_api.php?username={self.username}&password={self.password}"
        headers = self._build_api_headers(base_url)

        async with aiohttp.ClientSession() as session:
            try:
                resp_text = await self.fetch(session, api_url, headers=headers)
                try:
                    info = json.loads(resp_text)
                    if "user_info" in info or "server_info" in info:
                        user_info = info.get("user_info", {})
                        max_connections = user_info.get("max_connections", "Unlimited") or "Unlimited"
                        active_connections = user_info.get("active_cons", 0)
                        trial = "Yes" if user_info.get("is_trial") == "1" else "No"
                        expire = user_info.get("exp_date", "Unlimited")
                        if expire and expire != "Unlimited":
                            try:
                                expire = datetime.datetime.fromtimestamp(int(expire)).strftime(
                                    "%Y-%m-%d %H:%M:%S"
                                )
                            except ValueError:
                                expire = "Invalid"
                        status = user_info.get("status", "Unknown")

                        total_channels, total_radios, total_vod, total_series = await asyncio.gather(
                            self._safe_count_action(session, base_url, "get_live_streams"),
                            self._safe_count_action(session, base_url, "get_radio_streams"),
                            self._safe_count_action(session, base_url, "get_vod_streams"),
                            self._safe_count_action(session, base_url, "get_series"),
                        )

                        result = {
                            "host": base_url,
                            "username": self.username,
                            "password": self._get_display_password(),
                            "m3u_url": f"{base_url}/get.php?username={self.username}&password={self.password}&type=m3u_plus",
                            "epg_url": f"{base_url}/xmltv.php?username={self.username}&password={self.password}",
                            "max_connections": max_connections,
                            "active_connections": active_connections,
                            "trial": trial,
                            "status": status,
                            "expire": expire,
                            "total_channels": total_channels,
                            "total_radios": total_radios,
                            "total_vod": total_vod,
                            "total_series": total_series,
                            "source": "player_api",
                        }

                        if cache_enabled:
                            self._global_cache.set(self.cache_key, result)

                        logger.info("Fetched server info for %s (%s live)", self.host, total_channels)
                        return result
                    raise ValueError("Invalid player_api response")
                except json.JSONDecodeError as e:
                    raise Exception(f"Failed to parse player_api: {e}")
            except Exception as api_error:
                if "404" in str(api_error) or "Not Found" in str(api_error):
                    logger.warning("player_api.php unavailable for %s, falling back to get.php", self.host)
                    m3u_url = f"{base_url}/get.php?username={self.username}&password={self.password}&type=m3u"
                    try:
                        m3u_content = await self.fetch(session, m3u_url, headers=headers)
                        total_channels = sum(
                            1 for line in m3u_content.splitlines() if line.startswith("#EXTINF:")
                        )
                        result = {
                            "host": base_url,
                            "username": self.username,
                            "password": self._get_display_password(),
                            "m3u_url": m3u_url,
                            "epg_url": f"{base_url}/xmltv.php?username={self.username}&password={self.password}",
                            "total_channels": total_channels,
                            "total_radios": 0,
                            "total_vod": 0,
                            "total_series": 0,
                            "expire": "Unknown (get.php only)",
                            "status": "Active (M3U available)",
                            "source": "get.php fallback",
                            "note": "Limited info; server lacks player_api.php",
                        }
                        if cache_enabled:
                            self._global_cache.set(self.cache_key, result)
                        return result
                    except Exception as m3u_error:
                        raise Exception(
                            f"Player API unavailable, and M3U fetch failed: {m3u_error}. "
                            "Server may not support this format."
                        )
                raise api_error

    async def generate_m3u(self) -> str:
        """Generate M3U playlist content for live TV."""
        self.parse_url()
        base_url = self.construct_base_url()

        async with aiohttp.ClientSession() as session:
            cat_map = await self._fetch_category_map(session, base_url, "get_live_categories")
            streams = await self._fetch_api_json(session, base_url, "get_live_streams")
            return self._build_m3u(
                streams if isinstance(streams, list) else [],
                cat_map,
                lambda item, _name: (
                    f"{base_url}/live/{self.username}/{self.password}/{item['stream_id']}.ts"
                    if item.get("stream_id")
                    else None
                ),
            )

    async def generate_radio_m3u(self) -> str:
        """Generate M3U playlist content for radios, with live-stream keyword fallback."""
        self.parse_url()
        base_url = self.construct_base_url()

        async with aiohttp.ClientSession() as session:
            try:
                cat_map = await self._fetch_category_map(session, base_url, "get_radio_categories")
                radios = await self._fetch_api_json(session, base_url, "get_radio_streams")
                if radios and isinstance(radios, list):
                    return self._build_m3u(
                        radios,
                        cat_map,
                        lambda item, _name: (
                            f"{base_url}/radio/{self.username}/{self.password}/{item['id']}.ts"
                            if item.get("id")
                            else None
                        ),
                    )
            except Exception as e:
                logger.warning("Dedicated radio endpoint failed for %s: %s; using fallback", self.host, e)

            cat_map = await self._fetch_category_map(session, base_url, "get_live_categories")
            streams = await self._fetch_api_json(session, base_url, "get_live_streams")
            return self._build_m3u(
                streams if isinstance(streams, list) else [],
                cat_map,
                lambda item, _name: (
                    f"{base_url}/live/{self.username}/{self.password}/{item['stream_id']}.ts"
                    if item.get("stream_id")
                    else None
                ),
                name_filter=lambda name: any(kw in name.lower() for kw in RADIO_KEYWORDS),
            )

    async def generate_vod_m3u(self) -> str:
        """Generate M3U playlist content for VOD (movies)."""
        self.parse_url()
        base_url = self.construct_base_url()

        async with aiohttp.ClientSession() as session:
            cat_map = await self._fetch_category_map(session, base_url, "get_vod_categories")
            vods = await self._fetch_api_json(session, base_url, "get_vod_streams")
            return self._build_m3u(
                vods if isinstance(vods, list) else [],
                cat_map,
                lambda item, _name: (
                    f"{base_url}/movie/{self.username}/{self.password}/{item['stream_id']}."
                    f"{item.get('container_extension') or 'mp4'}"
                    if item.get("stream_id")
                    else None
                ),
            )

    async def generate_series_m3u(
        self,
        max_series: Optional[int] = 50,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> str:
        """
        Generate M3U playlist content for TV series episodes.

        Args:
            max_series: Optional cap on number of series to expand into episodes (prevents overload).
            progress_callback: Optional callback invoked as (completed, total).
        """
        self.parse_url()
        base_url = self.construct_base_url()
        max_concurrent = max(1, int(CONFIG.get("testing", "max_concurrent_tests", 10)))

        async with aiohttp.ClientSession() as session:
            cat_map = await self._fetch_category_map(session, base_url, "get_series_categories")
            series_list = await self._fetch_api_json(session, base_url, "get_series")
            if not isinstance(series_list, list) or not series_list:
                return "#EXTM3U"

            selected = series_list[:max_series] if max_series else series_list
            total = len(selected)
            completed = 0
            semaphore = asyncio.Semaphore(max_concurrent)

            async def fetch_series_episodes(series_item: Dict[str, Any]) -> List[str]:
                nonlocal completed
                series_id = series_item.get("series_id")
                series_name = str(series_item.get("name", "Unknown Series")).strip()
                cat_name = cat_map.get(str(series_item.get("category_id", "")), "Series")
                cover = str(series_item.get("cover", "") or "")
                lines: List[str] = []

                if series_id:
                    async with semaphore:
                        try:
                            info = await self._fetch_api_json(
                                session,
                                base_url,
                                "get_series_info",
                                extra_params={"series_id": series_id},
                                method="GET",
                            )
                            episodes_by_season = info.get("episodes", {}) if isinstance(info, dict) else {}
                            if isinstance(episodes_by_season, dict):
                                for season, ep_list in episodes_by_season.items():
                                    if not isinstance(ep_list, list):
                                        continue
                                    for ep in ep_list:
                                        if not isinstance(ep, dict):
                                            continue
                                        ep_id = ep.get("id")
                                        if not ep_id:
                                            continue
                                        ext = ep.get("container_extension") or "mp4"
                                        ep_num = ep.get("episode_num", "")
                                        ep_title = str(ep.get("title") or f"{series_name} S{season}E{ep_num}").strip()
                                        lines.append(
                                            f'#EXTINF:-1 tvg-logo="{cover}" group-title="{cat_name}",{ep_title}'
                                        )
                                        lines.append(
                                            f"{base_url}/series/{self.username}/{self.password}/{ep_id}.{ext}"
                                        )
                        except Exception as e:
                            logger.warning("Failed to fetch episodes for series %s: %s", series_id, e)

                completed += 1
                if progress_callback:
                    progress_callback(completed, total)
                return lines

            episode_blocks = await asyncio.gather(
                *(fetch_series_episodes(s) for s in selected if isinstance(s, dict))
            )

            m3u_lines = ["#EXTM3U"]
            for block in episode_blocks:
                m3u_lines.extend(block)
            return "\n".join(m3u_lines)

    def save_m3u(self, content: str, filename: Optional[str] = None) -> str:
        """Save M3U content to file."""
        self.parse_url()
        if not content:
            raise ValueError("No content to save.")

        if not filename:
            userpass = f"_{self.username}_{self.password}" if self.username and self.password else ""
            filename = f"{self.host}{userpass}.m3u".replace(":", "_").replace("/", "_").replace("?", "_")

        with open(filename, "w", encoding="utf-8") as f:
            f.write(content)

        logger.info("Saved M3U playlist to %s", filename)
        return filename

    async def test_channels(
        self,
        m3u_content: str,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> Dict[str, Any]:
        """Test accessibility of channels in M3U content with optional progress reporting."""
        self.parse_url()

        max_concurrent = max(1, int(CONFIG.get("testing", "max_concurrent_tests", 10)))
        timeout_seconds = int(CONFIG.get("testing", "timeout_seconds", 5))

        stream_urls = [
            url for _, url in parse_m3u_entries(m3u_content) if url.startswith(("http://", "https://"))
        ]

        total = len(stream_urls)
        if total == 0:
            if progress_callback:
                progress_callback(0, 0)
            return {"total": 0, "working": 0, "failed": 0, "working_urls": set()}

        working_urls = set()
        working = 0
        completed = 0
        headers = {"User-Agent": self._get_user_agent()}
        semaphore = asyncio.Semaphore(max_concurrent)

        async with aiohttp.ClientSession() as session:
            async def limited_test(url: str) -> Tuple[str, bool]:
                nonlocal completed
                async with semaphore:
                    ok = await self._test_single_channel(session, url, headers, timeout_seconds)
                completed += 1
                if progress_callback:
                    progress_callback(completed, total)
                return url, ok

            results = await asyncio.gather(
                *(limited_test(url) for url in stream_urls), return_exceptions=True
            )
            for result in results:
                if isinstance(result, Exception):
                    continue
                url, ok = result
                if ok:
                    working += 1
                    working_urls.add(url)

        failed = total - working
        logger.info("Tested %d channels: %d working, %d failed", total, working, failed)
        return {
            "total": total,
            "working": working,
            "failed": failed,
            "working_urls": working_urls,
        }

    async def _test_single_channel(
        self,
        session: aiohttp.ClientSession,
        url: str,
        headers: Dict[str, str],
        timeout_seconds: Optional[int] = None,
    ) -> bool:
        """Test a single channel URL via HEAD request."""
        if timeout_seconds is None:
            timeout_seconds = int(CONFIG.get("testing", "timeout_seconds", 5))
        try:
            async with session.head(
                url, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout_seconds)
            ) as resp:
                return 200 <= resp.status < 300
        except Exception:
            return False
