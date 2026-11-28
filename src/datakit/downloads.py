"""Bounded spool for native browser downloads of completed local exports."""

import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from time import monotonic
from uuid import uuid4

from fastapi.responses import FileResponse


class DownloadCapacityError(ValueError):
    pass


@dataclass
class _Export:
    path: Path
    expires_at: float | None = None
    sending: bool = False


class _ManagedFileResponse(FileResponse):
    def __init__(self, path, release, *, whole_file, media_type=None):
        headers = {"Referrer-Policy": "no-referrer"}
        if whole_file:
            headers["Accept-Ranges"] = "none"
        super().__init__(path, filename=path.name, headers=headers, media_type=media_type)
        self.release = release
        self.whole_file = whole_file

    async def __call__(self, scope, receive, send):
        # A ticket is consumed once. Ignore partial downloads and send the whole export.
        if self.whole_file:
            scope = {**scope, "headers": [(key, value) for key, value in scope["headers"]
                                         if key.lower() != b"range"]}
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.release()


class DownloadSpool:
    def __init__(self, root: Path, *, capacity: int, ttl_seconds: int, prefix="sql-export",
                 capacity_message=None, media_type=None):
        self.root = root
        self.capacity = capacity
        self.ttl_seconds = ttl_seconds
        self.prefix = prefix
        self.capacity_message = capacity_message or "Too many SQL exports are being prepared or downloaded. Try again shortly."
        self.media_type = media_type
        self._lock = RLock()
        self._entries: dict[str, _Export] = {}

    def reserve(self, filename: str) -> tuple[str, Path]:
        with self._lock:
            self.expire()
            if len(self._entries) >= self.capacity:
                raise DownloadCapacityError(self.capacity_message)
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            directory = Path(tempfile.mkdtemp(prefix=f"datakit-{self.prefix}-", dir=self.root))
            token = uuid4().hex
            path = directory / filename
            self._entries[token] = _Export(path)
            return token, path

    def set_output(self, token: str, path: Path) -> None:
        with self._lock:
            entry = self._entries[token]
            if entry.path.parent != path.parent:
                raise ValueError("The export output is outside its temporary directory.")
            entry.path = path

    def publish(self, token: str) -> None:
        with self._lock:
            self._entries[token].expires_at = monotonic() + self.ttl_seconds

    def response(self, token: str, *, ready_only: bool = True):
        with self._lock:
            self.expire()
            entry = self._entries.get(token)
            if (entry is None or entry.sending
                    or (ready_only and entry.expires_at is None)
                    or (entry.expires_at is not None and entry.expires_at <= monotonic())):
                return None
            entry.sending = True
            return _ManagedFileResponse(entry.path, lambda: self.discard(token),
                                        whole_file=ready_only, media_type=self.media_type)

    def discard(self, token: str, *, ready_only: bool = False) -> None:
        with self._lock:
            entry = self._entries.get(token)
            if entry is None or (ready_only and (entry.expires_at is None or entry.sending)):
                return
            try:
                shutil.rmtree(entry.path.parent)
            except FileNotFoundError:
                pass
            except OSError:
                # Keep failed deletions in the disk budget and retry during expiry.
                entry.sending = False
                entry.expires_at = monotonic()
                return
            del self._entries[token]

    def expire(self) -> None:
        with self._lock:
            now = monotonic()
            expired = [token for token, entry in self._entries.items()
                       if not entry.sending and entry.expires_at is not None and entry.expires_at <= now]
            for token in expired:
                self.discard(token)

    def close(self) -> None:
        with self._lock:
            for token in list(self._entries):
                self.discard(token)
