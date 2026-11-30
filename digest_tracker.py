#!/usr/bin/env python3
"""
Digest tracking utilities for IMP Awards email digest workflow.

Stores identifiers for posters that have already been processed or emailed
so subsequent runs only target new additions.
"""

from __future__ import annotations

import json
import os
import yaml
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Set

CONFIG_FILE = 'config.yaml'

def load_config():
    """Load unified configuration from config.yaml"""
    default_config = {
        'files': {
            'digest_state': 'digest_state.json'
        },
        'digest': {
            'history_limit': 5000
        }
    }
    
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, 'r') as f:
                user_config = yaml.safe_load(f) or {}
                # Merge with defaults
                for key, value in user_config.items():
                    if isinstance(value, dict) and key in default_config:
                        default_config[key].update(value)
                    else:
                        default_config[key] = value
        except Exception as e:
            print(f"Warning: Could not load {CONFIG_FILE}: {e}, using defaults")
    
    return default_config

CONFIG = load_config()


class DigestTracker:
    """Persists state about which poster IDs have been handled."""

    def __init__(self, state_file: str = None, history_limit: int = None) -> None:
        if state_file is None:
            state_file = CONFIG['files']['digest_state']
        if history_limit is None:
            history_limit = CONFIG['digest']['history_limit']
        self.state_file = state_file
        self.history_limit = history_limit
        self.state = {
            "sent_ids": [],       # type: List[str]
            "ignored_ids": [],    # type: List[str]
            # Posters skipped for a reason that may fix itself (no large size
            # yet, a network error). Retried each run until retry_days pass.
            # Maps poster URL -> ISO timestamp of the first failed attempt.
            "pending": {},        # type: Dict[str, str]
            "last_run": None
        }
        self._load()

    # --------------------------------------------------------------------- #
    # Persistence helpers
    # --------------------------------------------------------------------- #

    def _load(self) -> None:
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
                    if isinstance(data, dict):
                        self.state.update({
                            "sent_ids": data.get("sent_ids", []),
                            "ignored_ids": data.get("ignored_ids", []),
                            "pending": data.get("pending", {}) or {},
                            "last_run": data.get("last_run")
                        })
            except Exception:
                # Corrupt or unreadable file; start fresh but keep backup.
                backup_path = f"{self.state_file}.bak"
                try:
                    os.rename(self.state_file, backup_path)
                except OSError:
                    pass

    def save(self) -> None:
        tmp_path = f"{self.state_file}.tmp"
        self.state["last_run"] = datetime.utcnow().isoformat()
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(self.state, fh, indent=2)
        os.replace(tmp_path, self.state_file)

    # --------------------------------------------------------------------- #
    # State queries
    # --------------------------------------------------------------------- #

    def get_known_ids(self) -> Set[str]:
        """Return IDs that are already handled (sent, ignored, or waiting to retry)."""
        return (
            set(self.state["sent_ids"])
            | set(self.state["ignored_ids"])
            | set(self.state["pending"])
        )

    def get_pending(self) -> Dict[str, str]:
        """Return poster URLs waiting for a retry, with their first-failure time."""
        return dict(self.state["pending"])

    def is_final_attempt(self, poster_id: str, retry_days: int) -> bool:
        """True when a pending poster has been retried for retry_days or longer."""
        first = self.state["pending"].get(poster_id)
        if not first:
            return False
        try:
            started = datetime.fromisoformat(first)
        except ValueError:
            return True
        return datetime.utcnow() - started >= timedelta(days=retry_days)

    def get_last_sent_ids(self) -> List[str]:
        """Return the ordered list of IDs included in the last successful digest."""
        return list(self.state["sent_ids"])

    # --------------------------------------------------------------------- #
    # State updates
    # --------------------------------------------------------------------- #

    def record_sent(self, ids: Iterable[str]) -> None:
        """Record poster IDs that were emailed successfully."""
        for poster_id in reversed(list(ids)):
            self._remove_if_present(poster_id)
            self.state["pending"].pop(poster_id, None)
            self.state["sent_ids"].insert(0, poster_id)
        self._trim_history()

    def record_pending(self, ids: Iterable[str]) -> None:
        """Mark posters to retry next run, keeping the time of the first failure."""
        now = datetime.utcnow().isoformat()
        for poster_id in ids:
            if poster_id in self.state["sent_ids"]:
                continue
            self.state["pending"].setdefault(poster_id, now)

    def record_ignored(self, ids: Iterable[str]) -> None:
        """Record poster IDs that were processed but not emailed."""
        for poster_id in reversed(list(ids)):
            if poster_id in self.state["sent_ids"]:
                continue
            self._remove_from_list(poster_id, self.state["ignored_ids"])
            self.state["pending"].pop(poster_id, None)
            self.state["ignored_ids"].insert(0, poster_id)
        self._trim_history()

    # --------------------------------------------------------------------- #
    # Internal helpers
    # --------------------------------------------------------------------- #

    def _remove_if_present(self, poster_id: str) -> None:
        self._remove_from_list(poster_id, self.state["sent_ids"])
        self._remove_from_list(poster_id, self.state["ignored_ids"])

    @staticmethod
    def _remove_from_list(poster_id: str, target: List[str]) -> None:
        try:
            target.remove(poster_id)
        except ValueError:
            pass

    def _trim_history(self) -> None:
        if len(self.state["sent_ids"]) > self.history_limit:
            del self.state["sent_ids"][self.history_limit :]
        if len(self.state["ignored_ids"]) > self.history_limit:
            del self.state["ignored_ids"][self.history_limit :]
