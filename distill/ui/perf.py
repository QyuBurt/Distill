"""Small performance helpers: an LRU dict for cover caches and a debounce for search boxes."""
from __future__ import annotations

from collections import OrderedDict

from PySide6.QtCore import QTimer


class LruDict(OrderedDict):
    """A dict whose reads count as use, so eviction (popitem(last=False)) drops the least recently used entry."""

    def __getitem__(self, key):
        value = super().__getitem__(key)
        self.move_to_end(key)
        return value

    def get(self, key, default=None):
        if key in self:
            return self[key]
        return default

    def put(self, key, value, limit: int) -> None:
        if key in self:
            self.move_to_end(key)
        elif len(self) >= limit:
            self.popitem(last=False)
        self[key] = value


def debounce_text(edit, slot, ms: int = 200) -> QTimer:
    """Call slot once, ms after typing in `edit` pauses (instead of on every keystroke)."""
    timer = QTimer(edit)
    timer.setSingleShot(True)
    timer.setInterval(ms)
    timer.timeout.connect(slot)
    edit.textChanged.connect(lambda *_: timer.start())
    return timer
