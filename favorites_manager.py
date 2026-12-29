"""
Favorites and URL history manager for IPTV to M3U Converter.
"""

import json
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urlparse, parse_qs, urlunparse, urlencode


def mask_url_password(url: str, mask: str = "••••••••") -> str:
    """Return a display-safe copy of an IPTV URL with its password masked."""
    try:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query, keep_blank_values=True)
        if "password" in qs:
            qs["password"] = [mask]
            new_query = urlencode(qs, doseq=True)
            parsed = parsed._replace(query=new_query)
        if parsed.password:
            netloc = parsed.netloc.replace(f":{parsed.password}@", f":{mask}@", 1)
            parsed = parsed._replace(netloc=netloc)
        return urlunparse(parsed)
    except Exception:
        return url


class FavoritesManager:
    """Persists favorite IPTV servers and recent URL history in a JSON file."""

    def __init__(self, storage_file: str = "favorites.json", max_history: int = 20):
        self.storage_file = Path(storage_file)
        self.max_history = max_history
        self.favorites: List[Dict[str, str]] = []
        self.history: List[Dict[str, str]] = []
        self.load()

    def load(self) -> None:
        """Load favorites and history from disk."""
        if not self.storage_file.exists():
            self.favorites = []
            self.history = []
            return
        try:
            data = json.loads(self.storage_file.read_text(encoding="utf-8"))
            self.favorites = data.get("favorites", []) if isinstance(data, dict) else []
            self.history = data.get("history", []) if isinstance(data, dict) else []
        except (json.JSONDecodeError, OSError):
            self.favorites = []
            self.history = []

    def save(self) -> None:
        """Persist favorites and history to disk."""
        payload = {
            "favorites": self.favorites,
            "history": self.history,
        }
        self.storage_file.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def add_favorite(self, name: str, url: str, notes: str = "") -> Dict[str, str]:
        """Add or update a favorite server entry by URL."""
        name = name.strip()
        url = url.strip()
        if not name or not url:
            raise ValueError("Favorite name and URL are required.")

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        for fav in self.favorites:
            if fav.get("url") == url:
                fav["name"] = name
                fav["notes"] = notes.strip()
                fav["updated_at"] = timestamp
                self.save()
                return fav

        entry = {
            "name": name,
            "url": url,
            "notes": notes.strip(),
            "added_at": timestamp,
        }
        self.favorites.append(entry)
        self.save()
        return entry

    def remove_favorite(self, url: str) -> bool:
        """Remove a favorite by URL. Returns True if removed."""
        before = len(self.favorites)
        self.favorites = [f for f in self.favorites if f.get("url") != url]
        removed = len(self.favorites) < before
        if removed:
            self.save()
        return removed

    def get_favorites(self) -> List[Dict[str, str]]:
        """Return a copy of all saved favorites."""
        return list(self.favorites)

    def find_favorite(self, url: str) -> Optional[Dict[str, str]]:
        """Find a favorite matching the given URL."""
        for fav in self.favorites:
            if fav.get("url") == url:
                return fav
        return None

    def add_history(self, url: str) -> None:
        """Record a URL in recent history (deduplicated, newest first)."""
        url = url.strip()
        if not url:
            return
        self.history = [h for h in self.history if h.get("url") != url]
        self.history.insert(
            0,
            {
                "url": url,
                "used_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            },
        )
        self.history = self.history[: self.max_history]
        self.save()

    def get_history(self) -> List[Dict[str, str]]:
        """Return a copy of recent history entries."""
        return list(self.history)

    def clear_history(self) -> None:
        """Clear all history entries."""
        self.history = []
        self.save()

    def export_json(self, filepath: str) -> str:
        """Export favorites and history to a specified JSON file."""
        path = Path(filepath)
        payload = {
            "favorites": self.favorites,
            "history": self.history,
        }
        path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def import_json(self, filepath: str, merge: bool = True) -> int:
        """Import favorites and history from a JSON file. Returns count of imported favorites."""
        path = Path(filepath)
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Invalid favorites JSON format.")

        imported_favs = data.get("favorites", [])
        if not isinstance(imported_favs, list):
            raise ValueError("Invalid 'favorites' field in JSON.")

        if not merge:
            self.favorites = []

        count = 0
        for item in imported_favs:
            if isinstance(item, dict) and item.get("name") and item.get("url"):
                self.add_favorite(item["name"], item["url"], item.get("notes", ""))
                count += 1

        imported_history = data.get("history", [])
        if isinstance(imported_history, list) and not merge:
            self.history = imported_history[: self.max_history]
            self.save()

        return count
