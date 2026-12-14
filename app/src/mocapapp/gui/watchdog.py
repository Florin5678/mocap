"""Freeze log (0.2.0): when the window stops answering for more than a second, the place in the app's code where it
was busy is written to a small log next to the app's settings. Help > Copy diagnostics includes the last entries,
so a freeze on the researcher's computer can be found and fixed. Only the app's own code locations are kept
(file, line, function), never file names, values or anything about participants."""

from __future__ import annotations

import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

LIMIT = 1.0  # seconds without an answer that count as a freeze
KEEP = 40  # entries kept in the log
PACKAGE = "mocapapp"


def log_path() -> Path:
    from PySide6.QtCore import QStandardPaths

    base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    return Path(base or Path.home() / ".mocapapp") / "freezes.log"


def where(frame) -> list[str]:
    """The app's own frames of a stack, outermost first, plus the innermost frame (often the slow library call)."""
    stack = traceback.extract_stack(frame)
    out = []
    for f in stack:
        parts = Path(f.filename).parts
        if PACKAGE in parts:
            rel = "/".join(parts[len(parts) - parts[::-1].index(PACKAGE):])
            out.append(f"{rel}:{f.lineno} {f.name}")
    if stack and PACKAGE not in Path(stack[-1].filename).parts:
        out.append(f"... {Path(stack[-1].filename).name}:{stack[-1].lineno} {stack[-1].name}")
    return out


def recent(n: int = 10) -> list[str]:
    """The last n entries of the log (for Copy diagnostics)."""
    try:
        entries = log_path().read_text(encoding="utf-8").split("\n\n")
    except OSError:
        return []
    return [e.strip() for e in entries if e.strip()][-n:]


class FreezeWatch:
    """A timer in the window's thread beats every 100 ms; a watching thread notices when the beat stops and notes
    where the window's thread is. When the beat comes back, the entry is written with how long it lasted."""

    def __init__(self, limit: float = LIMIT):
        from PySide6.QtCore import QTimer

        self.limit = limit
        self.main = threading.main_thread().ident
        self.last = time.monotonic()
        self.caught: list[str] | None = None
        self.timer = QTimer()
        self.timer.setInterval(100)
        self.timer.timeout.connect(self._beat)
        self.timer.start()
        self.stopped = threading.Event()
        threading.Thread(target=self._watch, name="freeze-watch", daemon=True).start()

    def stop(self) -> None:
        self.stopped.set()
        self.timer.stop()

    def _beat(self) -> None:
        now = time.monotonic()
        caught, self.caught = self.caught, None
        if caught is not None:
            self._write(now - self.last, caught)
        self.last = now

    def _watch(self) -> None:
        while not self.stopped.wait(0.25):
            if self.caught is None and time.monotonic() - self.last > self.limit:
                frame = sys._current_frames().get(self.main)
                if frame is not None:
                    self.caught = where(frame)

    def _write(self, seconds: float, stack: list[str]) -> None:
        path = log_path()
        entry = f"{datetime.now().isoformat(timespec='seconds')} froze {seconds:.1f} s\n" + "\n".join(
            f"  {line}" for line in stack)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            entries = recent(KEEP - 1) + [entry]
            path.write_text("\n\n".join(entries) + "\n", encoding="utf-8")
        except OSError:
            pass
