"""Shared GUI helpers: background jobs, issue lists, settings, opening files. No processing logic lives here."""

from __future__ import annotations

import html
import traceback
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QSettings, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QFrame,
    QLabel,
    QMessageBox,
    QScrollArea,
    QTextBrowser,
    QWidget,
)

ORG, APP = "mocapapp", "mocapapp"
MAX_RECENT = 8

# never colour-only: every status carries a word too (PROJECT.md §7)
LEVEL_TEXT = {"error": "Problem", "action": "To do", "warning": "Check", "info": "Note", "ok": "OK"}
LEVEL_COLOR = {"error": "#c62828", "action": "#1565c0", "warning": "#b26a00", "info": "#555", "ok": "#2e7d32"}
STATUS_LEVEL = {"ok": "ok", "ready": "ok", "done": "ok", "warn": "warning", "fail": "error", "failed": "error",
                "pending": "info", "missing": "action", "needs_sync_fix": "action", "cancelled": "warning",
                "running": "info", "partial": "warning", "not ready": "action", "needs sync fix": "action",
                "out of date": "warning", "footage deleted": "info", "withdrawn": "info", "stopped": "warning"}


def settings() -> QSettings:
    # defaultFormat() is the native store (registry/plist) unless changed: the tests switch it to INI files
    # in a temp folder, so they never touch the user's real settings.
    return QSettings(QSettings.defaultFormat(), QSettings.Scope.UserScope, ORG, APP)


def recent_sessions() -> list[Path]:
    paths = settings().value("recent_sessions", []) or []
    if isinstance(paths, str):
        paths = [paths]
    return [Path(p) for p in paths if (Path(p) / "session.json").is_file()]


def remember_session(root: Path) -> None:
    paths = [str(root)] + [str(p) for p in recent_sessions() if Path(p) != Path(root)]
    settings().setValue("recent_sessions", paths[:MAX_RECENT])


def forget_session(root: Path) -> None:
    settings().setValue("recent_sessions", [str(p) for p in recent_sessions() if Path(p) != Path(root)])


def last_output_root() -> str:
    """Help > Settings: the output folder for new sessions (until set there, the folder of the first session)."""
    return str(settings().value("output_root", "") or "")


def projects_folder() -> Path | None:
    """Where the projects are stored, for the disk-space check: the folder for new projects (Help > Settings),
    else the folder of the last project opened; None when there is none yet."""
    root = last_output_root()
    if root:
        return Path(root)
    recent = recent_sessions()
    return recent[0].parent if recent else None


def keep_screen_on() -> bool:
    """Help > Settings: keep the screen on and the computer awake while the app is working."""
    return settings().value("keep_screen_on", True, type=bool)


def badge(level: str, text: str | None = None) -> str:
    """HTML: coloured word, e.g. 'Problem'."""
    word = html.escape(text or LEVEL_TEXT.get(level, level))
    return f"<b style='color:{LEVEL_COLOR.get(level, '#555')}'>{word}</b>"


def status_badge(status: str) -> str:
    return badge(STATUS_LEVEL.get(status, "info"), status.replace("_", " "))


def issues_html(issues, empty: str = "No problems found.") -> str:
    if not issues:
        return f"<p>{badge('ok')} {html.escape(empty)}</p>"
    order = {"error": 0, "action": 1, "warning": 2, "info": 3}
    rows = []
    for i in sorted(issues, key=lambda i: order.get(i.level, 9)):
        fix = f"<br><span style='color:#444'>&rarr; {html.escape(i.fix)}</span>" if i.fix else ""
        rows.append(f"<li>{badge(i.level)} <b>{html.escape(i.where)}</b>: {html.escape(i.what)}{fix}</li>")
    return "<ul style='margin-left:-20px'>" + "".join(rows) + "</ul>"


class IssueView(QTextBrowser):
    def __init__(self, parent: QWidget | None = None, min_height: int = 90):
        super().__init__(parent)
        self.setOpenExternalLinks(True)
        self.setMinimumHeight(min_height)

    def show_issues(self, issues, empty: str = "No problems found.") -> None:
        self.setHtml(issues_html(issues, empty))


def note(text: str, kind: str = "info") -> QLabel:
    """A framed, wrapped paragraph (e.g. the sync reminder)."""
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(label.textFormat())
    border = {"info": "#90a4ae", "important": "#1565c0", "warning": "#b26a00"}[kind]
    label.setStyleSheet(f"QLabel {{ border-left: 4px solid {border}; background: palette(alternate-base); "
                        "padding: 8px; }")
    label.setFrameShape(QFrame.Shape.NoFrame)
    return label


def heading(text: str, size: int = 15) -> QLabel:
    label = QLabel(text)
    font = label.font()
    font.setPointSize(size)
    font.setBold(True)
    label.setFont(font)
    label.setWordWrap(True)
    return label


def open_path(path: Path) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def error_box(parent: QWidget | None, title: str, text: str, details: str = "") -> None:
    box = QMessageBox(QMessageBox.Icon.Warning, title, text, parent=parent)
    if details:
        box.setDetailedText(details)
    box.exec()


def confirm(parent: QWidget | None, title: str, text: str, ok: str = "Continue") -> bool:
    box = QMessageBox(QMessageBox.Icon.Question, title, text, parent=parent)
    yes = box.addButton(ok, QMessageBox.ButtonRole.AcceptRole)
    box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
    box.exec()
    return box.clickedButton() is yes


# ---------- background jobs ----------

class _Job(QObject):
    progress = Signal(str)
    done = Signal(object)
    failed = Signal(str, str)  # message, details

    def __init__(self, fn: Callable, args: tuple, kwargs: dict):
        super().__init__()
        self.fn, self.args, self.kwargs = fn, args, kwargs

    def run(self) -> None:
        try:
            result = self.fn(*self.args, **self.kwargs)
        except Exception as exc:  # shown to the user in plain words, details folded away
            self.failed.emit(str(exc) or exc.__class__.__name__, traceback.format_exc())
        else:
            self.done.emit(result)


class Background(QObject):
    """Run fn in a worker thread. fn may take a `progress` callable (pass progress=True)."""

    finished = Signal()

    def __init__(self, parent: QObject, fn: Callable, *args, on_done: Callable | None = None,
                 on_error: Callable | None = None, on_progress: Callable | None = None, progress: bool = False,
                 **kwargs):
        super().__init__(parent)
        self.thread = QThread()
        self.job = _Job(fn, args, kwargs)
        if progress:
            kwargs["progress"] = self.job.progress.emit
        self.job.moveToThread(self.thread)
        self.thread.started.connect(self.job.run)
        # Connect to slots of this object (it lives in the GUI thread) so the callbacks run there: a plain Python
        # callable would get a direct connection and touch widgets from the worker thread.
        self.on_done, self.on_error, self.on_progress = on_done, on_error, on_progress
        self.job.progress.connect(self._progress)
        self.job.done.connect(self._done)
        self.job.failed.connect(self._failed)
        self.thread.finished.connect(self._cleanup)
        self.thread.start()

    def _progress(self, text: str) -> None:
        if self.on_progress:
            self.on_progress(text)

    def _done(self, result) -> None:
        self.thread.quit()
        if self.on_done:
            self.on_done(result)

    def _failed(self, message: str, details: str) -> None:
        self.thread.quit()
        if self.on_error:
            self.on_error(message, details)

    def _cleanup(self) -> None:
        self.job.deleteLater()
        self.thread.deleteLater()
        self.finished.emit()
        self.deleteLater()

    def wait(self, ms: int = 600000) -> bool:
        return self.thread.wait(ms)


def readonly(text: str):
    """A non-editable table cell."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QTableWidgetItem

    item = QTableWidgetItem(text)
    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
    return item


def fit_rows(table, min_rows: int = 1, max_rows: int | None = None) -> None:
    """Size a small table to its rows (no large empty area below them). With max_rows, a longer table scrolls
    below its heading row (0.1.0rc17)."""
    table.resizeRowsToContents()
    shown = table.rowCount() if max_rows is None else min(table.rowCount(), max_rows)
    rows = sum(table.rowHeight(r) for r in range(shown))
    rows = max(rows, min_rows * table.verticalHeader().defaultSectionSize())
    scroll = table.horizontalScrollBar().sizeHint().height()
    table.setFixedHeight(table.horizontalHeader().sizeHint().height() + rows + 2 * table.frameWidth() + scroll)


class WheelGuard(QObject):
    """The mouse wheel never changes a value (0.2.0rc3): over a number box or a drop-down it scrolls the
    page or table around it instead. Values change by typing, clicking or the arrow keys. Installed once on the
    application (`guard_wheel`)."""

    WHEEL = QEvent.Type.Wheel

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt name)
        # every event of the app passes here: keep the first test cheap
        if event.type() != self.WHEEL or not isinstance(obj, (QAbstractSpinBox, QComboBox)):
            return False
        if obj.property("wheel_ok"):  # a widget that zooms or steps with the wheel on purpose
            return False
        parent = obj.parentWidget()
        if parent is not None:
            QCoreApplication.sendEvent(parent, event)  # the page or table around it scrolls
        return True


_guard: WheelGuard | None = None


def guard_wheel() -> None:
    """Install the WheelGuard on the running application (once). It is taken off again before the application
    closes: while Python shuts down, the widgets' last events must not reach Python code."""
    global _guard
    import atexit

    app = QApplication.instance()
    if app is not None and _guard is None:
        _guard = WheelGuard()
        app.installEventFilter(_guard)
        app.aboutToQuit.connect(unguard_wheel)
        atexit.register(unguard_wheel)


def unguard_wheel() -> None:
    global _guard
    app = QApplication.instance()
    if app is not None and _guard is not None:
        app.removeEventFilter(_guard)
    _guard = None


class NoWheelCombo(QComboBox):
    """A drop-down that ignores the mouse wheel: scrolling a page or table over it must never change it by accident
    (0.1.0rc17). It changes only by clicking it and choosing, or with the keyboard once it has the focus."""

    def __init__(self, parent: QWidget | None = None):
        from PySide6.QtCore import Qt

        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt name)
        event.ignore()  # the table or page around it scrolls instead

    def fit_items(self) -> None:
        """Wide enough for its longest item: AdjustToContents alone can still cut off the end of an item's text."""
        metrics = self.fontMetrics()
        longest = max((metrics.horizontalAdvance(self.itemText(i)) for i in range(self.count())), default=0)
        self.setMinimumWidth(longest + 48)  # frame, padding and the arrow


def para(text: str):
    """A wrapped paragraph label (an unwrapped long label forces the whole page wider than the window)."""
    label = QLabel(text)
    label.setWordWrap(True)
    return label


def clear_table(table) -> None:
    """Drop all rows, including cell widgets from an earlier fill."""
    table.clearContents()
    table.setRowCount(0)


def for_each(parent: QWidget | None, title: str, items: list, action: Callable,
             errors: tuple = (ValueError, KeyError, OSError)) -> list:
    """Apply an action to each selected row's item. What cannot be done is listed in one message (title); the rest
    is done. Returns the results of the actions that worked."""
    done, failed = [], []
    for item in items:
        try:
            done.append(action(item))
        except errors as exc:
            failed.append(str(exc).strip("'\""))
    if failed:
        error_box(parent, title, "\n\n".join(failed))
    return done


def scroll(widget: QWidget) -> QScrollArea:
    """A section's page in a scroll area (a long page never forces the window taller than the screen)."""
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setWidget(widget)
    return area


def selected_rows(view) -> list[int]:
    """Rows selected in a table or list, top to bottom."""
    return sorted({i.row() for i in view.selectedIndexes()})


# ---------- waiting for slow work with a progress window (0.2.0) ----------

class _Worker(QThread):
    step = Signal(int, int, str)  # done, total (0: unknown), text

    def __init__(self, fn: Callable, args: tuple, kwargs: dict):
        super().__init__()
        self.fn, self.args, self.kwargs = fn, args, kwargs
        self.result, self.error = None, None

    def run(self) -> None:
        try:
            self.result = self.fn(*self.args, **self.kwargs)
        except BaseException as exc:  # noqa: BLE001 - raised again in the GUI thread, where the caller handles it
            self.error = exc


class _InputBlock(QObject):
    """While the app waits, clicks and keys go nowhere (the progress window has no buttons)."""

    BLOCKED = {QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick,
               QEvent.Type.KeyPress, QEvent.Type.KeyRelease, QEvent.Type.Wheel, QEvent.Type.ShortcutOverride,
               QEvent.Type.Close}

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt name)
        return event.type() in self.BLOCKED


class _Steps(QObject):
    """Lives in the GUI thread: the worker's steps reach the progress window through it (queued)."""

    def __init__(self, dialog):
        super().__init__()
        self.dialog = dialog

    def show(self, done: int, total: int, text: str) -> None:
        if total > 0:
            self.dialog.setMaximum(total)
            self.dialog.setValue(min(done, total))
        if text:
            self.dialog.setLabelText(text)


def wait_for(parent: QWidget | None, text: str, fn: Callable, *args, progress: bool = False, **kwargs):
    """Run fn(*args, **kwargs) in a worker thread and return its result (or raise its exception) as if it ran here.
    The window keeps drawing; after half a second a progress window says what is happening, with a bar when fn
    takes a `progress(done, total, text)` callable (progress=True). Clicks and keys wait meanwhile."""
    from PySide6.QtCore import QEventLoop, Qt
    from PySide6.QtWidgets import QProgressDialog

    worker = _Worker(fn, args, kwargs)
    if progress:
        kwargs["progress"] = worker.step.emit
    dialog = QProgressDialog(text, "", 0, 0, parent)
    dialog.setCancelButton(None)
    dialog.setWindowTitle("Please wait")
    dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
    dialog.setAutoClose(False)
    dialog.setAutoReset(False)
    dialog.setMinimumWidth(420)
    dialog.setMinimumDuration(500)
    steps = _Steps(dialog)
    worker.step.connect(steps.show)
    loop = QEventLoop()
    worker.finished.connect(loop.quit)
    block = _InputBlock()
    app = QApplication.instance()
    app.installEventFilter(block)
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        worker.start()
        if not worker.isFinished():
            loop.exec()
        worker.wait()
    finally:
        QApplication.restoreOverrideCursor()
        app.removeEventFilter(block)
        dialog.close()
        dialog.deleteLater()
        worker.deleteLater()
    if worker.error is not None:
        raise worker.error
    return worker.result


# ---------- a date with a calendar (0.2.0) ----------

class DateField(QWidget):
    """A date as YYYY-MM-DD: clicking the field opens a calendar to pick the day; it can also be typed, or cleared
    (empty: the caller's default, e.g. the day the videos were recorded)."""

    def __init__(self, value: str = "", placeholder: str = "", parent: QWidget | None = None):
        from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QToolButton

        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit(value)
        self.edit.setPlaceholderText(placeholder)
        self.edit.installEventFilter(self)
        self.button = QToolButton()
        self.button.setText("Calendar ...")
        self.button.setToolTip("Pick the day in a calendar.")
        self.button.clicked.connect(self.pick)
        self.editingFinished = self.edit.editingFinished
        row.addWidget(self.edit, 1)
        row.addWidget(self.button)
        self.popup = None

    def text(self) -> str:
        return self.edit.text()

    def setText(self, value: str) -> None:  # noqa: N802 (Qt name)
        self.edit.setText(value)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 (Qt name)
        if obj is self.edit and event.type() == QEvent.Type.MouseButtonRelease and self.edit.isEnabled():
            self.pick()
        return False

    def pick(self) -> None:
        """The calendar under the field; choosing a day fills it in."""
        from PySide6.QtCore import QDate, Qt
        from PySide6.QtWidgets import QCalendarWidget, QPushButton, QVBoxLayout

        if self.popup is not None and self.popup.isVisible():
            return
        popup = QFrame(self, Qt.WindowType.Popup)
        popup.setFrameShape(QFrame.Shape.StyledPanel)
        layout = QVBoxLayout(popup)
        layout.setContentsMargins(4, 4, 4, 4)
        calendar = QCalendarWidget()
        calendar.setGridVisible(True)
        day = QDate.fromString(self.edit.text().strip(), "yyyy-MM-dd")
        calendar.setSelectedDate(day if day.isValid() else QDate.currentDate())
        clear = QPushButton("No date (clear)")
        layout.addWidget(calendar)
        layout.addWidget(clear)

        def chosen(d) -> None:
            self.edit.setText(d.toString("yyyy-MM-dd"))
            popup.close()
            self.edit.editingFinished.emit()

        def cleared() -> None:
            self.edit.clear()
            popup.close()
            self.edit.editingFinished.emit()

        calendar.clicked.connect(chosen)
        calendar.activated.connect(chosen)
        clear.clicked.connect(cleared)
        popup.move(self.edit.mapToGlobal(self.edit.rect().bottomLeft()))
        self.popup = popup
        self.calendar = calendar
        popup.show()
