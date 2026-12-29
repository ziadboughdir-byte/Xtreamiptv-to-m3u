import asyncio
import re
import sys
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from config_manager import CONFIG
from favorites_manager import FavoritesManager, mask_url_password
from iptv_client import (
    DEFAULT_USER_AGENT,
    IPTVClient,
    extract_m3u_categories,
    filter_m3u_content,
    normalize_xtream_url,
)
from logger import get_logger

logger = get_logger("ui")


class Worker(QThread):
    finished = pyqtSignal(object)
    error = pyqtSignal(str)
    progress = pyqtSignal(int, int)  # (completed, total)

    def __init__(self, func: Callable, *args, pass_progress: bool = False, **kwargs):
        super().__init__()
        self.func = func
        self.args = args
        self.kwargs = kwargs
        self.pass_progress = pass_progress

    def _emit_progress(self, completed: int, total: int) -> None:
        self.progress.emit(completed, total)

    def run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            kwargs = dict(self.kwargs)
            if self.pass_progress:
                kwargs["progress_callback"] = self._emit_progress
            result = loop.run_until_complete(self.func(*self.args, **kwargs))
            self.finished.emit(result)
        except Exception as e:
            logger.exception("Background worker error: %s", e)
            self.error.emit(str(e))
        finally:
            loop.close()


class MultiInfoTab(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(20, 20, 20, 20)

        url_label = QLabel("🔗 Multiple URLs (one per line):")
        url_label.setFont(QFont("", 12, QFont.Weight.Bold))
        layout.addWidget(url_label)

        self.multi_urls = QTextEdit()
        self.multi_urls.setPlaceholderText(
            "Paste multiple IPTV URLs here, one per line (get.php and direct stream URLs will be normalized)..."
        )
        self.multi_urls.setMaximumHeight(120)
        layout.addWidget(self.multi_urls)

        btn_layout = QHBoxLayout()
        self.multi_fetch_btn = QPushButton("🔍 Fetch All Server Infos")
        self.multi_fetch_btn.clicked.connect(self.fetch_multi_info)
        btn_layout.addWidget(self.multi_fetch_btn)

        self.clear_btn = QPushButton("🗑️ Clear")
        self.clear_btn.clicked.connect(self.clear_all)
        btn_layout.addWidget(self.clear_btn)
        layout.addLayout(btn_layout)

        # Batch M3U generation row
        batch_layout = QHBoxLayout()
        batch_label = QLabel("Batch M3U Type:")
        batch_layout.addWidget(batch_label)
        self.batch_type_combo = QComboBox()
        self.batch_type_combo.addItems(["Live TV", "Radio", "VOD (Movies)", "Series"])
        batch_layout.addWidget(self.batch_type_combo)

        self.batch_gen_btn = QPushButton("📦 Batch Generate & Save M3Us")
        self.batch_gen_btn.clicked.connect(self.batch_generate_m3u)
        batch_layout.addWidget(self.batch_gen_btn)
        layout.addLayout(batch_layout)

        self.multi_progress = QProgressBar()
        self.multi_progress.setVisible(False)
        layout.addWidget(self.multi_progress)

        results_label = QLabel("📊 Results:")
        results_label.setFont(QFont("", 12, QFont.Weight.Bold))
        layout.addWidget(results_label)

        self.multi_results = QTextEdit()
        self.multi_results.setReadOnly(True)
        layout.addWidget(self.multi_results)

        self.worker: Optional[Worker] = None

    def clear_all(self):
        self.multi_urls.clear()
        self.multi_results.clear()

    def clean_url(self, url_str: str) -> Optional[str]:
        """Clean and convert URL to player_api.php format, handling direct stream URLs."""
        return normalize_xtream_url(url_str)

    def _collect_valid_urls(self):
        urls_text = self.multi_urls.toPlainText().strip()
        if not urls_text:
            self.multi_results.setText("Please enter URLs.")
            return [], []

        cleaned_urls = []
        skipped = []
        for raw in (line.strip() for line in urls_text.splitlines() if line.strip()):
            clean = self.clean_url(raw)
            if clean:
                cleaned_urls.append(clean)
            else:
                skipped.append(raw)
        return cleaned_urls, skipped

    def _set_busy(self, busy: bool):
        self.multi_fetch_btn.setEnabled(not busy)
        self.batch_gen_btn.setEnabled(not busy)
        self.multi_progress.setVisible(busy)

    def _update_progress(self, completed: int, total: int):
        if total > 0:
            self.multi_progress.setRange(0, total)
            self.multi_progress.setValue(completed)
            self.multi_progress.setFormat(f"%p% ({completed}/{total})")
        else:
            self.multi_progress.setRange(0, 0)

    def fetch_multi_info(self):
        cleaned_urls, skipped = self._collect_valid_urls()
        if not cleaned_urls:
            msg = "No valid URLs found after cleaning."
            if skipped:
                msg += "\nSkipped:\n" + "\n".join(f"- {s}" for s in skipped)
            self.multi_results.setText(msg)
            return

        self._set_busy(True)
        self.multi_progress.setRange(0, len(cleaned_urls))
        self.multi_progress.setValue(0)
        self.worker = Worker(self._fetch_multi_async, cleaned_urls, pass_progress=True)
        self.worker.progress.connect(self._update_progress)
        self.worker.finished.connect(self._on_multi_finished)
        self.worker.error.connect(self._on_multi_error)
        self.worker.start()

    async def _fetch_multi_async(self, urls, progress_callback=None):
        results = {}
        total = len(urls)
        for idx, url in enumerate(urls, start=1):
            try:
                client = IPTVClient(url)
                info = await client.get_server_info()
                results[mask_url_password(url)] = info
            except Exception as e:
                results[mask_url_password(url)] = {"error": str(e)}
            if progress_callback:
                progress_callback(idx, total)
        return results

    def _on_multi_finished(self, results):
        self._set_busy(False)
        output_parts = []
        for url, info in results.items():
            output_parts.append(f"--- {url} ---")
            if "error" in info:
                output_parts.append(f"Error: {info['error']}")
            else:
                for k, v in info.items():
                    if k != "password" or CONFIG.get("ui", "show_password", False):
                        output_parts.append(f"{k}: {v}")
            output_parts.append("")
        self.multi_results.setText("\n".join(output_parts).strip())

    def batch_generate_m3u(self):
        cleaned_urls, _ = self._collect_valid_urls()
        if not cleaned_urls:
            self.multi_results.setText("No valid URLs found for batch generation.")
            return

        output_dir = QFileDialog.getExistingDirectory(self, "Select Output Directory for M3U Files")
        if not output_dir:
            return

        playlist_type = self.batch_type_combo.currentText()
        self._set_busy(True)
        self.multi_progress.setRange(0, len(cleaned_urls))
        self.multi_progress.setValue(0)
        self.worker = Worker(
            self._batch_generate_async,
            cleaned_urls,
            output_dir,
            playlist_type,
            pass_progress=True,
        )
        self.worker.progress.connect(self._update_progress)
        self.worker.finished.connect(self._on_batch_finished)
        self.worker.error.connect(self._on_multi_error)
        self.worker.start()

    async def _batch_generate_async(self, urls, output_dir: str, playlist_type: str, progress_callback=None):
        report = []
        total = len(urls)
        out_path = Path(output_dir)
        slug = playlist_type.lower().split()[0]

        for idx, url in enumerate(urls, start=1):
            masked = mask_url_password(url)
            try:
                client = IPTVClient(url)
                client.parse_url()
                if playlist_type == "Live TV":
                    content = await client.generate_m3u()
                elif playlist_type == "Radio":
                    content = await client.generate_radio_m3u()
                elif playlist_type == "VOD (Movies)":
                    content = await client.generate_vod_m3u()
                else:
                    content = await client.generate_series_m3u()

                safe_name = f"{client.host}_{client.username}_{slug}.m3u".replace(":", "_").replace("/", "_")
                dest = str(out_path / safe_name)
                client.save_m3u(content, dest)
                count = sum(1 for line in content.splitlines() if line.startswith("#EXTINF:"))
                report.append(f"OK   | {masked} -> {safe_name} ({count} entries)")
            except Exception as e:
                report.append(f"FAIL | {masked} -> {e}")
            if progress_callback:
                progress_callback(idx, total)
        return report

    def _on_batch_finished(self, report):
        self._set_busy(False)
        self.multi_results.setText("Batch generation complete:\n\n" + "\n".join(report))

    def _on_multi_error(self, err):
        self._set_busy(False)
        self.multi_results.setText(f"Error: {err}")


class FavoritesTab(QWidget):
    load_url_requested = pyqtSignal(str)
    favorites_changed = pyqtSignal()

    def __init__(self, favorites_manager: FavoritesManager):
        super().__init__()
        self.manager = favorites_manager

        layout = QVBoxLayout(self)
        layout.setSpacing(10)
        layout.setContentsMargins(20, 20, 20, 20)

        fav_label = QLabel("⭐ Favorite Servers:")
        fav_label.setFont(QFont("", 12, QFont.Weight.Bold))
        layout.addWidget(fav_label)

        self.fav_list = QListWidget()
        self.fav_list.itemDoubleClicked.connect(self._on_fav_double_clicked)
        layout.addWidget(self.fav_list)

        fav_btns = QHBoxLayout()
        load_btn = QPushButton("📂 Load Selected")
        load_btn.clicked.connect(self.load_selected_favorite)
        fav_btns.addWidget(load_btn)

        add_btn = QPushButton("➕ Add Favorite")
        add_btn.clicked.connect(self.add_favorite_dialog)
        fav_btns.addWidget(add_btn)

        del_btn = QPushButton("🗑️ Remove")
        del_btn.clicked.connect(self.remove_selected_favorite)
        fav_btns.addWidget(del_btn)
        layout.addLayout(fav_btns)

        io_btns = QHBoxLayout()
        export_btn = QPushButton("📤 Export JSON")
        export_btn.clicked.connect(self.export_favorites)
        io_btns.addWidget(export_btn)

        import_btn = QPushButton("📥 Import JSON")
        import_btn.clicked.connect(self.import_favorites)
        io_btns.addWidget(import_btn)
        layout.addLayout(io_btns)

        hist_label = QLabel("🕒 Recent History:")
        hist_label.setFont(QFont("", 12, QFont.Weight.Bold))
        layout.addWidget(hist_label)

        self.hist_list = QListWidget()
        self.hist_list.itemDoubleClicked.connect(self._on_hist_double_clicked)
        layout.addWidget(self.hist_list)

        hist_btns = QHBoxLayout()
        load_hist_btn = QPushButton("📂 Load History Item")
        load_hist_btn.clicked.connect(self.load_selected_history)
        hist_btns.addWidget(load_hist_btn)

        clear_hist_btn = QPushButton("🧹 Clear History")
        clear_hist_btn.clicked.connect(self.clear_history)
        hist_btns.addWidget(clear_hist_btn)
        layout.addLayout(hist_btns)

        self.refresh()

    def refresh(self):
        self.fav_list.clear()
        for fav in self.manager.get_favorites():
            masked = mask_url_password(fav.get("url", ""), CONFIG.get("security", "password_mask", "••••••••"))
            notes = f" — {fav['notes']}" if fav.get("notes") else ""
            item = QListWidgetItem(f"{fav.get('name', 'Unnamed')} ({masked}){notes}")
            item.setData(Qt.ItemDataRole.UserRole, fav.get("url", ""))
            self.fav_list.addItem(item)

        self.hist_list.clear()
        for entry in self.manager.get_history():
            masked = mask_url_password(entry.get("url", ""), CONFIG.get("security", "password_mask", "••••••••"))
            item = QListWidgetItem(f"[{entry.get('used_at', '')}] {masked}")
            item.setData(Qt.ItemDataRole.UserRole, entry.get("url", ""))
            self.hist_list.addItem(item)

    def _on_fav_double_clicked(self, item: QListWidgetItem):
        url = item.data(Qt.ItemDataRole.UserRole)
        if url:
            self.load_url_requested.emit(url)

    def _on_hist_double_clicked(self, item: QListWidgetItem):
        url = item.data(Qt.ItemDataRole.UserRole)
        if url:
            self.load_url_requested.emit(url)

    def load_selected_favorite(self):
        item = self.fav_list.currentItem()
        if item:
            self.load_url_requested.emit(item.data(Qt.ItemDataRole.UserRole))

    def load_selected_history(self):
        item = self.hist_list.currentItem()
        if item:
            self.load_url_requested.emit(item.data(Qt.ItemDataRole.UserRole))

    def add_favorite_dialog(self):
        name, ok = QInputDialog.getText(self, "Add Favorite", "Server Name:")
        if not ok or not name.strip():
            return
        url, ok = QInputDialog.getText(self, "Add Favorite", "IPTV URL:")
        if not ok or not url.strip():
            return
        notes, _ = QInputDialog.getText(self, "Add Favorite", "Notes (optional):")
        self.manager.add_favorite(name, url, notes)
        self.refresh()
        self.favorites_changed.emit()

    def remove_selected_favorite(self):
        item = self.fav_list.currentItem()
        if not item:
            return
        url = item.data(Qt.ItemDataRole.UserRole)
        self.manager.remove_favorite(url)
        self.refresh()
        self.favorites_changed.emit()

    def clear_history(self):
        self.manager.clear_history()
        self.refresh()

    def export_favorites(self):
        filename, _ = QFileDialog.getSaveFileName(
            self, "Export Favorites", "favorites_export.json", "JSON Files (*.json)"
        )
        if filename:
            try:
                self.manager.export_json(filename)
                QMessageBox.information(self, "Export", f"Exported favorites to:\n{filename}")
            except Exception as e:
                QMessageBox.warning(self, "Export Failed", str(e))

    def import_favorites(self):
        filename, _ = QFileDialog.getOpenFileName(
            self, "Import Favorites", "", "JSON Files (*.json)"
        )
        if filename:
            try:
                count = self.manager.import_json(filename, merge=True)
                self.refresh()
                self.favorites_changed.emit()
                QMessageBox.information(self, "Import", f"Imported {count} favorite(s).")
            except Exception as e:
                QMessageBox.warning(self, "Import Failed", str(e))


class SettingsTab(QWidget):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        layout.setContentsMargins(20, 20, 20, 20)

        # Cache group
        cache_group = QGroupBox("Cache")
        cache_form = QFormLayout(cache_group)
        self.cache_enabled = QCheckBox("Enable server info cache")
        cache_form.addRow(self.cache_enabled)
        self.cache_ttl = QSpinBox()
        self.cache_ttl.setRange(10, 86400)
        cache_form.addRow("Max Age (seconds):", self.cache_ttl)
        self.cache_items = QSpinBox()
        self.cache_items.setRange(10, 5000)
        cache_form.addRow("Max Items:", self.cache_items)
        layout.addWidget(cache_group)

        # Testing & Network group
        net_group = QGroupBox("Testing & Network")
        net_form = QFormLayout(net_group)
        self.max_concurrent = QSpinBox()
        self.max_concurrent.setRange(1, 100)
        net_form.addRow("Max Concurrent Tests:", self.max_concurrent)
        self.test_timeout = QSpinBox()
        self.test_timeout.setRange(1, 60)
        net_form.addRow("Channel Test Timeout (s):", self.test_timeout)
        self.request_timeout = QSpinBox()
        self.request_timeout.setRange(5, 120)
        net_form.addRow("API Request Timeout (s):", self.request_timeout)
        self.user_agent = QLineEdit()
        net_form.addRow("User-Agent:", self.user_agent)
        layout.addWidget(net_group)

        # UI & Security group
        sec_group = QGroupBox("UI & Security")
        sec_form = QFormLayout(sec_group)
        self.show_password = QCheckBox("Show raw passwords in server info")
        sec_form.addRow(self.show_password)
        self.password_mask = QLineEdit()
        sec_form.addRow("Password Mask:", self.password_mask)
        self.win_width = QSpinBox()
        self.win_width.setRange(640, 3840)
        sec_form.addRow("Window Width:", self.win_width)
        self.win_height = QSpinBox()
        self.win_height.setRange(480, 2160)
        sec_form.addRow("Window Height:", self.win_height)
        layout.addWidget(sec_group)

        btns = QHBoxLayout()
        save_btn = QPushButton("💾 Save Settings")
        save_btn.clicked.connect(self.save_settings)
        btns.addWidget(save_btn)

        clear_cache_btn = QPushButton("🧹 Clear Cache")
        clear_cache_btn.clicked.connect(self.clear_cache)
        btns.addWidget(clear_cache_btn)

        reset_btn = QPushButton("↩️ Reset Defaults")
        reset_btn.clicked.connect(self.reset_defaults)
        btns.addWidget(reset_btn)
        layout.addLayout(btns)

        self.status_label = QLabel("")
        layout.addWidget(self.status_label)
        layout.addStretch()

        self.load_values()

    def load_values(self):
        self.cache_enabled.setChecked(bool(CONFIG.get("cache", "enabled", True)))
        self.cache_ttl.setValue(int(CONFIG.get("cache", "max_age_seconds", 300)))
        self.cache_items.setValue(int(CONFIG.get("cache", "max_items", 100)))
        self.max_concurrent.setValue(int(CONFIG.get("testing", "max_concurrent_tests", 10)))
        self.test_timeout.setValue(int(CONFIG.get("testing", "timeout_seconds", 5)))
        self.request_timeout.setValue(int(CONFIG.get("network", "request_timeout", 15)))
        self.user_agent.setText(str(CONFIG.get("network", "user_agent", DEFAULT_USER_AGENT)))
        self.show_password.setChecked(bool(CONFIG.get("ui", "show_password", False)))
        self.password_mask.setText(str(CONFIG.get("security", "password_mask", "••••••••")))
        self.win_width.setValue(int(CONFIG.get("ui", "window_width", 1000)))
        self.win_height.setValue(int(CONFIG.get("ui", "window_height", 700)))

    def save_settings(self):
        CONFIG.set("cache", "enabled", self.cache_enabled.isChecked())
        CONFIG.set("cache", "max_age_seconds", self.cache_ttl.value())
        CONFIG.set("cache", "max_items", self.cache_items.value())
        CONFIG.set("testing", "max_concurrent_tests", self.max_concurrent.value())
        CONFIG.set("testing", "timeout_seconds", self.test_timeout.value())
        CONFIG.set("network", "request_timeout", self.request_timeout.value())
        CONFIG.set("network", "user_agent", self.user_agent.text().strip() or DEFAULT_USER_AGENT)
        CONFIG.set("ui", "show_password", self.show_password.isChecked())
        CONFIG.set("security", "password_mask", self.password_mask.text() or "••••••••")
        CONFIG.set("ui", "window_width", self.win_width.value())
        CONFIG.set("ui", "window_height", self.win_height.value())

        # Apply live cache limits
        IPTVClient._global_cache.max_age_seconds = self.cache_ttl.value()
        IPTVClient._global_cache.max_items = self.cache_items.value()

        self.status_label.setText("✅ Settings saved to config.ini.")
        logger.info("Settings updated via UI")

    def clear_cache(self):
        IPTVClient._global_cache.clear()
        self.status_label.setText("🧹 Server cache cleared.")

    def reset_defaults(self):
        CONFIG.reset_to_defaults()
        self.load_values()
        self.status_label.setText("↩️ Settings reset to defaults.")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("IPTV to M3U Converter")

        window_width = CONFIG.get("ui", "window_width", 1000)
        window_height = CONFIG.get("ui", "window_height", 760)
        self.setGeometry(100, 100, window_width, window_height)

        self.favorites_manager = FavoritesManager()

        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)

        self.tabs = QTabWidget()
        main_layout.addWidget(self.tabs)

        # Single URL Tab
        self.single_tab = QWidget()
        self.tabs.addTab(self.single_tab, "Single URL")
        single_layout = QVBoxLayout(self.single_tab)
        single_layout.setSpacing(8)
        single_layout.setContentsMargins(20, 16, 20, 16)

        title_label = QLabel("📺 IPTV to M3U Converter")
        title_font = QFont()
        title_font.setPointSize(18)
        title_font.setBold(True)
        title_label.setFont(title_font)
        title_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        single_layout.addWidget(title_label)

        # URL input + Favorite star button + Quick selector
        url_layout = QHBoxLayout()
        url_label = QLabel("🔗 URL:")
        url_label.setFont(QFont("", 12, QFont.Weight.Bold))
        url_layout.addWidget(url_label)
        self.url_input = QLineEdit()
        self.url_input.setPlaceholderText(
            "Enter IPTV URL (e.g., http://host:port/get.php?username=...&password=...)"
        )
        url_layout.addWidget(self.url_input)
        self.fav_save_btn = QPushButton("⭐ Save")
        self.fav_save_btn.setToolTip("Save current URL as a favorite")
        self.fav_save_btn.clicked.connect(self.save_current_favorite)
        url_layout.addWidget(self.fav_save_btn)
        single_layout.addLayout(url_layout)

        # Fetch + EPG copy row
        fetch_layout = QHBoxLayout()
        self.fetch_btn = QPushButton("🔍 Fetch Server Info")
        self.fetch_btn.clicked.connect(self.fetch_info)
        fetch_layout.addWidget(self.fetch_btn)

        self.copy_epg_btn = QPushButton("📅 Copy EPG URL")
        self.copy_epg_btn.setEnabled(False)
        self.copy_epg_btn.clicked.connect(self.copy_epg_url)
        fetch_layout.addWidget(self.copy_epg_btn)
        single_layout.addLayout(fetch_layout)

        info_label = QLabel("📊 Server Info:")
        info_label.setFont(QFont("", 12, QFont.Weight.Bold))
        single_layout.addWidget(info_label)
        self.info_text = QTextEdit()
        self.info_text.setReadOnly(True)
        self.info_text.setMaximumHeight(140)
        single_layout.addWidget(self.info_text)

        # Generate M3U buttons
        gen_layout = QHBoxLayout()
        self.generate_btn = QPushButton("📺 Live TV M3U")
        self.generate_btn.clicked.connect(self.generate_m3u)
        gen_layout.addWidget(self.generate_btn)

        self.radio_btn = QPushButton("📻 Radio M3U")
        self.radio_btn.clicked.connect(self.generate_radio)
        gen_layout.addWidget(self.radio_btn)

        self.vod_btn = QPushButton("🎥 VOD M3U")
        self.vod_btn.clicked.connect(self.generate_vod)
        gen_layout.addWidget(self.vod_btn)

        self.series_btn = QPushButton("🎬 Series M3U")
        self.series_btn.clicked.connect(self.generate_series)
        gen_layout.addWidget(self.series_btn)
        single_layout.addLayout(gen_layout)

        m3u_label = QLabel("📄 M3U Preview:")
        m3u_label.setFont(QFont("", 12, QFont.Weight.Bold))
        single_layout.addWidget(m3u_label)

        # Advanced search/filter row
        search_layout = QHBoxLayout()
        search_layout.addWidget(QLabel("🔍 Search:"))
        self.m3u_search = QLineEdit()
        self.m3u_search.setPlaceholderText("Search channels by name (supports regex)...")
        self.m3u_search.textChanged.connect(self.filter_m3u)
        search_layout.addWidget(self.m3u_search)

        self.regex_checkbox = QCheckBox("Regex")
        self.regex_checkbox.stateChanged.connect(self.filter_m3u)
        search_layout.addWidget(self.regex_checkbox)

        self.category_combo = QComboBox()
        self.category_combo.addItem("All Categories")
        self.category_combo.currentTextChanged.connect(self.filter_m3u)
        self.category_combo.setMinimumWidth(160)
        search_layout.addWidget(self.category_combo)

        self.match_count_label = QLabel("0 entries")
        search_layout.addWidget(self.match_count_label)
        single_layout.addLayout(search_layout)

        self.m3u_text = QTextEdit()
        self.m3u_text.setReadOnly(True)
        self.m3u_text.setMaximumHeight(260)
        single_layout.addWidget(self.m3u_text)

        actions_layout = QHBoxLayout()
        self.save_btn = QPushButton("💾 Save M3U")
        self.save_btn.clicked.connect(self.save_m3u)
        actions_layout.addWidget(self.save_btn)

        self.test_btn = QPushButton("✅ Test Channels")
        self.test_btn.clicked.connect(self.test_channels)
        self.test_btn.setEnabled(False)
        actions_layout.addWidget(self.test_btn)

        self.remove_btn = QPushButton("🗑️ Remove Failed")
        self.remove_btn.clicked.connect(self.remove_failed)
        self.remove_btn.setEnabled(False)
        actions_layout.addWidget(self.remove_btn)
        single_layout.addLayout(actions_layout)

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        single_layout.addWidget(self.progress_bar)

        self.test_results = QLabel("No test performed yet.")
        self.test_results.setStyleSheet(
            "background-color: #3c3c3c; border: 1px solid #555; border-radius: 5px; padding: 8px;"
        )
        self.test_results.setAlignment(Qt.AlignmentFlag.AlignCenter)
        single_layout.addWidget(self.test_results)

        # Multi Info Tab
        self.multi_tab = MultiInfoTab()
        self.tabs.addTab(self.multi_tab, "Multi Server Info")

        # Favorites & History Tab
        self.favorites_tab = FavoritesTab(self.favorites_manager)
        self.favorites_tab.load_url_requested.connect(self._load_url_from_favorites)
        self.tabs.addTab(self.favorites_tab, "Favorites")

        # Settings Tab
        self.settings_tab = SettingsTab()
        self.tabs.addTab(self.settings_tab, "Settings")

        # About Tab
        self.about_tab = QWidget()
        self.tabs.addTab(self.about_tab, "About")
        about_layout = QVBoxLayout(self.about_tab)
        about_layout.setSpacing(20)
        about_layout.setContentsMargins(20, 20, 20, 20)

        dev_label = QLabel("👨‍💻 Developer: ZiadBoughdir")
        dev_label.setFont(QFont("", 14, QFont.Weight.Bold))
        dev_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        about_layout.addWidget(dev_label)

        github_label = QLabel(
            '<a href="https://github.com/ziadboughdir-byte" style="color: #007acc;">🔗 GitHub Repository</a>'
        )
        github_label.setOpenExternalLinks(True)
        github_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        github_label.setFont(QFont("", 12))
        about_layout.addWidget(github_label)

        version = CONFIG.get("app", "version", "1.2.0")
        version_label = QLabel(f"📦 Version: {version}")
        version_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        version_label.setFont(QFont("", 12))
        about_layout.addWidget(version_label)
        about_layout.addStretch()

        self.m3u_content = ""
        self.current_epg_url = ""
        self.working_urls = set()
        self.client: Optional[IPTVClient] = None
        self.worker: Optional[Worker] = None

    def _load_url_from_favorites(self, url: str):
        self.url_input.setText(url)
        self.tabs.setCurrentWidget(self.single_tab)

    def _set_gen_buttons_enabled(self, enabled: bool):
        self.generate_btn.setEnabled(enabled)
        self.radio_btn.setEnabled(enabled)
        self.vod_btn.setEnabled(enabled)
        self.series_btn.setEnabled(enabled)

    def _record_history(self, url: str):
        self.favorites_manager.add_history(url)
        self.favorites_tab.refresh()

    def _update_progress(self, completed: int, total: int):
        if total > 0:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(completed)
            self.progress_bar.setFormat(f"%p% ({completed}/{total})")
        else:
            self.progress_bar.setRange(0, 0)

    def save_current_favorite(self):
        url = self.url_input.text().strip()
        if not url:
            QMessageBox.information(self, "Favorite", "Enter a URL first.")
            return
        name, ok = QInputDialog.getText(self, "Save Favorite", "Server Name:")
        if not ok or not name.strip():
            return
        notes, _ = QInputDialog.getText(self, "Save Favorite", "Notes (optional):")
        self.favorites_manager.add_favorite(name, url, notes)
        self.favorites_tab.refresh()
        self.test_results.setText(f"Saved favorite: {name}")

    def copy_epg_url(self):
        if self.current_epg_url:
            QApplication.clipboard().setText(self.current_epg_url)
            self.test_results.setText("EPG XMLTV URL copied to clipboard.")

    def fetch_info(self):
        url = self.url_input.text().strip()
        if not url:
            self.info_text.setText("Please enter a URL.")
            return

        self._record_history(url)
        self.fetch_btn.setEnabled(False)
        self.worker = Worker(self._fetch_info_async, url, use_cache=True)
        self.worker.finished.connect(self._on_fetch_finished)
        self.worker.error.connect(self._on_error)
        self.worker.start()

    async def _fetch_info_async(self, url, use_cache=True):
        self.client = IPTVClient(url, use_cache=use_cache)
        return await self.client.get_server_info()

    def _on_fetch_finished(self, result):
        self.fetch_btn.setEnabled(True)
        if isinstance(result, dict):
            self.current_epg_url = result.get("epg_url", "")
            self.copy_epg_btn.setEnabled(bool(self.current_epg_url))
            show_pw = CONFIG.get("ui", "show_password", False)
            display_info = {k: v for k, v in result.items() if k != "password" or show_pw}
            self.info_text.setText("\n".join(f"{k}: {v}" for k, v in display_info.items()))
        else:
            self.info_text.setText("No info retrieved.")

    def _start_generation(self, mode: str):
        url = self.url_input.text().strip()
        if not url:
            self.m3u_text.setText("Please enter a URL.")
            return

        self._record_history(url)
        self._set_gen_buttons_enabled(False)
        if mode == "series":
            self.progress_bar.setVisible(True)
            self.progress_bar.setRange(0, 0)
        self.worker = Worker(
            self._generate_mode_async,
            url,
            mode,
            pass_progress=(mode == "series"),
        )
        self.worker.progress.connect(self._update_progress)
        self.worker.finished.connect(self._on_generate_finished)
        self.worker.error.connect(self._on_error)
        self.worker.start()

    async def _generate_mode_async(self, url: str, mode: str, progress_callback=None):
        self.client = IPTVClient(url, use_cache=True)
        if mode == "live":
            return await self.client.generate_m3u()
        if mode == "radio":
            return await self.client.generate_radio_m3u()
        if mode == "vod":
            return await self.client.generate_vod_m3u()
        if mode == "series":
            return await self.client.generate_series_m3u(progress_callback=progress_callback)
        raise ValueError(f"Unknown mode: {mode}")

    def generate_m3u(self):
        self._start_generation("live")

    def generate_radio(self):
        self._start_generation("radio")

    def generate_vod(self):
        self._start_generation("vod")

    def generate_series(self):
        self._start_generation("series")

    def _populate_categories(self, content: str):
        current = self.category_combo.currentText()
        self.category_combo.blockSignals(True)
        self.category_combo.clear()
        self.category_combo.addItem("All Categories")
        for cat in extract_m3u_categories(content):
            self.category_combo.addItem(cat)
        idx = self.category_combo.findText(current)
        self.category_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.category_combo.blockSignals(False)

    def _on_generate_finished(self, content):
        self._set_gen_buttons_enabled(True)
        self.progress_bar.setVisible(False)
        if content:
            self.m3u_content = content
            self._populate_categories(content)
            self.filter_m3u()
            self.m3u_text.setReadOnly(False)
            self.test_btn.setEnabled(True)
        else:
            self.m3u_text.setText("No M3U content generated.")
            self.m3u_text.setReadOnly(True)
            self.m3u_content = ""
            self.match_count_label.setText("0 entries")

    def test_channels(self):
        if not self.m3u_content:
            self.test_results.setText("Generate M3U first.")
            return

        self.test_btn.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p%")
        self.worker = Worker(self._test_async, self.m3u_content, pass_progress=True)
        self.worker.finished.connect(self._on_test_finished)
        self.worker.error.connect(self._on_error)
        self.worker.progress.connect(self._update_progress)
        self.worker.start()

    async def _test_async(self, m3u_content, progress_callback=None):
        if not self.client:
            url = self.url_input.text().strip()
            self.client = IPTVClient(url, use_cache=True)
        return await self.client.test_channels(m3u_content, progress_callback=progress_callback)

    def _on_test_finished(self, results):
        self.test_btn.setEnabled(True)
        self.remove_btn.setEnabled(True)
        self.progress_bar.setVisible(False)
        if isinstance(results, dict):
            total = results.get("total", 0)
            working = results.get("working", 0)
            failed = results.get("failed", 0)
            self.working_urls = results.get("working_urls", set())
            self.test_results.setText(f"Total: {total}, Working: {working}, Failed: {failed}")
        else:
            self.test_results.setText("Test failed.")
            self.working_urls = set()

    def filter_m3u(self):
        if not self.m3u_content:
            return
        query = self.m3u_search.text()
        category = self.category_combo.currentText()
        use_regex = self.regex_checkbox.isChecked()
        try:
            filtered, count = filter_m3u_content(
                self.m3u_content,
                query=query,
                category="" if category == "All Categories" else category,
                use_regex=use_regex,
            )
            self.m3u_text.setText(filtered)
            self.match_count_label.setText(f"{count} entries")
        except re.error as e:
            self.match_count_label.setText("Invalid regex")
            logger.warning("Invalid search regex '%s': %s", query, e)

    def remove_failed(self):
        if not self.m3u_content or not self.working_urls:
            self.test_results.setText("Test channels first.")
            return

        lines = self.m3u_content.splitlines()
        new_lines = ["#EXTM3U"]
        i = 0
        while i < len(lines):
            if lines[i].strip().startswith("#EXTINF:") and i + 1 < len(lines):
                url = lines[i + 1].strip()
                if url in self.working_urls:
                    new_lines.append(lines[i])
                    new_lines.append(lines[i + 1])
                i += 2
                continue
            i += 1

        self.m3u_content = "\n".join(new_lines)
        self._populate_categories(self.m3u_content)
        self.filter_m3u()
        self.remove_btn.setEnabled(False)
        self.test_results.setText(f"Removed failed channels. New total: {len(self.working_urls)}")

    def save_m3u(self):
        edited_content = self.m3u_text.toPlainText().strip()
        if not edited_content:
            self.m3u_text.setText("No M3U content to save. Generate first.")
            return

        filename, _ = QFileDialog.getSaveFileName(
            self, "Save M3U", "playlist.m3u", "M3U Files (*.m3u)"
        )
        if filename:
            try:
                if not self.client:
                    url = self.url_input.text().strip()
                    self.client = IPTVClient(url)
                saved_filename = self.client.save_m3u(edited_content, filename)
                self.m3u_text.append(f"\nSaved to: {saved_filename}")
            except Exception as e:
                self.m3u_text.setText(f"Error saving: {e}")

    def _on_error(self, err):
        self.fetch_btn.setEnabled(True)
        self._set_gen_buttons_enabled(True)
        self.test_btn.setEnabled(bool(self.m3u_content))
        self.remove_btn.setEnabled(False)
        self.progress_bar.setVisible(False)
        self.info_text.setText(f"Error: {err}")
        self.working_urls = set()


def main():
    app = QApplication(sys.argv)
    app.setStyleSheet("""
        QMainWindow {
            background-color: #2b2b2b;
            color: #ffffff;
        }
        QWidget {
            background-color: #2b2b2b;
            color: #ffffff;
            font-family: 'Segoe UI', Arial;
        }
        QGroupBox {
            border: 1px solid #555;
            border-radius: 5px;
            margin-top: 10px;
            padding-top: 10px;
            font-weight: bold;
        }
        QGroupBox::title {
            subcontrol-origin: margin;
            left: 10px;
            padding: 0 4px;
        }
        QLineEdit, QComboBox, QSpinBox, QListWidget {
            background-color: #3c3c3c;
            border: 1px solid #555;
            border-radius: 5px;
            padding: 6px;
            color: #ffffff;
            font-size: 13px;
        }
        QLineEdit:focus {
            border: 1px solid #007acc;
        }
        QPushButton {
            background-color: #007acc;
            border: none;
            border-radius: 5px;
            padding: 8px 16px;
            color: #ffffff;
            font-size: 13px;
            font-weight: bold;
        }
        QPushButton:hover {
            background-color: #005a9e;
        }
        QPushButton:pressed {
            background-color: #004080;
        }
        QPushButton:disabled {
            background-color: #555;
            color: #888;
        }
        QTextEdit {
            background-color: #3c3c3c;
            border: 1px solid #555;
            border-radius: 5px;
            padding: 8px;
            color: #ffffff;
            font-size: 12px;
        }
        QLabel {
            color: #ffffff;
            font-size: 12px;
            padding: 2px;
        }
        QProgressBar {
            border: 1px solid #555;
            border-radius: 5px;
            text-align: center;
            background-color: #3c3c3c;
            color: #ffffff;
        }
        QProgressBar::chunk {
            background-color: #007acc;
            border-radius: 4px;
        }
        QTabWidget::pane {
            border: 1px solid #555;
            background-color: #2b2b2b;
        }
        QTabBar::tab {
            background-color: #3c3c3c;
            color: #ffffff;
            border: 1px solid #555;
            padding: 8px 16px;
            margin-right: 2px;
            border-radius: 4px 4px 0 0;
        }
        QTabBar::tab:selected {
            background-color: #007acc;
            color: #ffffff;
        }
        QTabBar::tab:hover {
            background-color: #005a9e;
        }
    """)

    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
