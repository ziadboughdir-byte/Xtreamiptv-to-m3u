"""
Structured logging configuration for IPTV to M3U Converter.
"""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional


DEFAULT_LOG_FORMAT = "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
DEFAULT_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"
_CONFIGURED = False


def setup_logging(
    level: int = logging.INFO,
    log_file: Optional[str] = "app.log",
    max_bytes: int = 1_000_000,
    backup_count: int = 3,
) -> None:
    """Configure root logger with console and optional rotating file handler."""
    global _CONFIGURED
    if _CONFIGURED:
        return

    root_logger = logging.getLogger("iptv_converter")
    root_logger.setLevel(level)
    formatter = logging.Formatter(DEFAULT_LOG_FORMAT, datefmt=DEFAULT_DATE_FORMAT)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(level)
    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)

    if log_file:
        try:
            log_path = Path(log_file)
            file_handler = RotatingFileHandler(
                log_path,
                maxBytes=max_bytes,
                backupCount=backup_count,
                encoding="utf-8",
            )
            file_handler.setLevel(level)
            file_handler.setFormatter(formatter)
            root_logger.addHandler(file_handler)
        except OSError:
            # Fall back to console-only logging if file isn't writable
            pass

    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """Return a namespaced logger for the application."""
    setup_logging()
    return logging.getLogger(f"iptv_converter.{name}")
