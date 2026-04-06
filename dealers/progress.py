"""Simple JSON-backed ProgressTracker fallback used by `main.py`.

This is a minimal implementation intended to replace a missing external
`progress` package. It stores a small JSON file with the following shape:

{
  "last_url_index": 0,
  "last_started_index": 0,
  "processed_ids": ["123", "456"]
}

The API implemented mirrors the small subset used by `main.py` so the
project can run without requiring an external dependency.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Optional, List, Any


class ProgressTracker:
    """A tiny durable progress tracker backed by a JSON file.

    Methods implemented (used by main.py):
    - get_last_url_index()
    - get_last_started_index()
    - set_last_started_index(i)
    - set_last_url_index(i)
    - get_all_processed_dealer_ids()
    - mark_dealer_processed(id, row=None)
    - close()
    """

    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        self._lock = threading.RLock()
        if db_path is None:
            db_path = Path(__file__).parent / "data" / "progress.json"
        self._path = Path(db_path)
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass

        self._data = {
            "last_url_index": 0,
            "last_started_index": 0,
            "processed_ids": [],
        }
        self._load()

    def _load(self) -> None:
        try:
            if self._path.exists():
                with open(self._path, "r", encoding="utf-8") as fh:
                    obj = json.load(fh)
                    if isinstance(obj, dict):
                        self._data.update({k: obj.get(k, v) for k, v in self._data.items()})
                        # ensure processed_ids is a list
                        if not isinstance(self._data.get("processed_ids"), list):
                            self._data["processed_ids"] = list(self._data.get("processed_ids") or [])
        except Exception:
            # Best-effort: if load fails, continue with defaults
            pass

    def _save(self) -> None:
        try:
            with self._lock:
                tmp = self._path.with_suffix(self._path.suffix + ".tmp")
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump(self._data, fh, ensure_ascii=False, indent=2)
                tmp.replace(self._path)
        except Exception:
            # Non-fatal: don't raise on save failures
            pass

    def get_last_url_index(self) -> int:
        return int(self._data.get("last_url_index") or 0)

    def get_last_started_index(self) -> int:
        return int(self._data.get("last_started_index") or 0)

    def set_last_started_index(self, i: int) -> None:
        with self._lock:
            try:
                self._data["last_started_index"] = int(i)
            except Exception:
                self._data["last_started_index"] = 0
            self._save()

    def set_last_url_index(self, i: int) -> None:
        with self._lock:
            try:
                self._data["last_url_index"] = int(i)
            except Exception:
                self._data["last_url_index"] = 0
            self._save()

    def get_all_processed_dealer_ids(self) -> List[str]:
        return list(map(str, self._data.get("processed_ids") or []))

    def mark_dealer_processed(self, dealer_id: Any, row: Optional[dict] = None) -> None:
        if dealer_id is None:
            return
        sid = str(dealer_id)
        with self._lock:
            if sid not in self._data["processed_ids"]:
                self._data["processed_ids"].append(sid)
                # keep the list size bounded to a reasonable value to avoid unbounded growth
                if len(self._data["processed_ids"]) > 100000:
                    self._data["processed_ids"] = self._data["processed_ids"][-100000:]
                self._save()

    def close(self) -> None:
        # nothing special required; ensure a final save
        try:
            self._save()
        except Exception:
            pass

    def __repr__(self) -> str:  # pragma: no cover - helper for interactive use
        return f"<ProgressTracker path={str(self._path)!r} last_url={self.get_last_url_index()} started={self.get_last_started_index()} processed={len(self.get_all_processed_dealer_ids())}>"
