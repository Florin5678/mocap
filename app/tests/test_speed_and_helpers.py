"""0.2.0 after rc3: deleting several trials at once with one confirmation and a progress bar, the work behind a
progress window (wait_for), the date field with a calendar, the freeze log, the Data tree's body parts, the CSV of
compared trials, and the Session/Cameras/sidebar layout changes."""

import csv
import time
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QMessageBox

from mocapapp.core import deletion, outputs
from mocapapp.core.session import Layout, load_session
from mocapapp.gui import common, privacy_dialog, watchdog
from mocapapp.gui.main_window import MainWindow
from tests.test_deletion import _finished
from tests.test_gui import isolated_settings  # noqa: F401 (autouse fixture)
from tests.test_window_privacy import auto_delete, boxes  # noqa: F401 (fixture)

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


# ---------- deleting several trials ----------

def test_plan_and_delete_several_trials_with_progress(tmp_path, monkeypatch):
    root = tmp_path / "S"
    session = _finished(root, monkeypatch)
    session.trials.append(session.trials[0].model_copy(update={"label": "3", "videos": {}}))  # an empty one
    layout = Layout(root)
    many = layout.trial("1") / "pose" / "cam01_json"
    for f in range(120):  # enough files for a few progress steps
        (many / f"cam01_{f:06d}.json").write_text("{}")
    plan = deletion.plan_trials(session, root, ["1", "3"])
    assert plan.labels == ["1", "3"] and plan.confirm_text == session.trial("1").code  # one participant's
    assert plan.blockers == [] and "Trials 1, 3 are removed" in plan.notes[-1]
    assert sum(i.files for i in plan.items) >= 120
    assert deletion.plan_trials(session, root, ["1", "2", "3"]).blockers  # nothing would be left

    steps = []
    deletion.execute(plan, session, plan.confirm_text, progress=lambda done, total, text: steps.append(
        (done, total, text)))
    assert steps[0][0] == 0 and steps[-1][0] == steps[-1][1] and "Updating the project" in steps[-1][2]
    assert any("Deleting 50 of" in s[2] for s in steps)
    assert [t.label for t in load_session(root).trials] == ["2"]
    assert not layout.trial("1").exists() and layout.trial("2").is_dir()
    entry = deletion.deletion_log(root)[-1]
    assert entry["scope"] == "trial" and entry["trials"] == ["1", "3"]


def test_several_participants_type_the_number_of_trials(tmp_path, monkeypatch):
    root = tmp_path / "S"
    session = _finished(root, monkeypatch)
    session.trials.append(session.trials[0].model_copy(update={"label": "3", "videos": {}}))
    plan = deletion.plan_trials(session, root, ["2", "3"])  # trial 2 is another participant's than trial 3
    assert plan.confirm_text == "2 trials"
    with pytest.raises(deletion.DeletionError, match="the number of trials"):
        deletion.execute(plan, session, session.trial("2").code)
    deletion.execute(plan, session, "2 TRIALS ")
    assert [t.label for t in session.trials] == ["1"]


def test_sizes_count_every_file(tmp_path):
    folder = tmp_path / "a" / "b"
    folder.mkdir(parents=True)
    (folder / "x.json").write_bytes(b"12345")
    (tmp_path / "a" / "y.json").write_bytes(b"123")
    assert deletion._tree_size(str(tmp_path / "a")) == (8, 2)
    item = deletion._item("derived", tmp_path / "a")
    assert item.size == 8 and item.files == 2 and item.is_dir


def test_session_deletes_selected_trials_in_one_dialog(qtbot, tmp_path, monkeypatch, boxes):  # noqa: F811
    root = tmp_path / "S"
    session = _finished(root, monkeypatch)
    session.trials.append(session.trials[0].model_copy(update={"label": "3", "videos": {}}))
    win = MainWindow()
    qtbot.addWidget(win)
    win.set_session(root, session)
    hub = win.section("session")
    assert "forms" not in hub.buttons and hub.table.columnCount() == 6  # no buttons in the table (0.2.0)
    assert [hub.table.horizontalHeaderItem(c).text() for c in range(6)][1] == "Name"
    hub.table.selectRow(0)
    hub.table.selectionModel().select(hub.table.model().index(2, 0),
                                      hub.table.selectionModel().SelectionFlag.Select
                                      | hub.table.selectionModel().SelectionFlag.Rows)
    assert hub.selected() == ["1", "3"] and hub.buttons["remove"].text() == "Delete trials (2) ..."
    shown = auto_delete(monkeypatch)
    hub.buttons["remove"].click()
    assert len(shown) == 1 and shown[0].labels == ["1", "3"]  # one dialog, one confirmation, for both
    assert shown[0].windowTitle() == "Delete trials 1, 3 with their data"
    assert [t.label for t in session.trials] == ["2"] and hub.table.rowCount() == 1
    assert "SD cards" in boxes[-1]


# ---------- waiting with a progress window ----------

def test_wait_for_returns_raises_and_shows_progress(qtbot):
    assert common.wait_for(None, "Adding ...", lambda a, b: a + b, 2, 3) == 5
    with pytest.raises(KeyError):
        common.wait_for(None, "Failing ...", lambda: {}["x"])
    seen = []

    def slow(progress):
        for i in range(5):
            time.sleep(0.15)
            progress(i + 1, 5, f"step {i + 1}")
        return "done"

    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QProgressDialog

    def look():
        for w in QApplication.topLevelWidgets():
            if isinstance(w, QProgressDialog) and w.isVisible():
                seen.append((w.labelText(), w.maximum()))

    timer = QTimer()
    timer.timeout.connect(look)
    timer.start(50)
    assert common.wait_for(None, "Working ...", slow, progress=True) == "done"
    timer.stop()
    assert seen and seen[-1][1] == 5 and seen[-1][0].startswith("step")  # shown after half a second, with a bar
    assert QApplication.overrideCursor() is None


# ---------- the date field ----------

def test_date_field_picks_a_day_in_a_calendar(qtbot):
    field = common.DateField("2026-11-20", "YYYY-MM-DD")
    qtbot.addWidget(field)
    field.show()
    finished = []
    field.editingFinished.connect(lambda: finished.append(field.text()))
    field.pick()
    assert field.popup.isVisible() and field.calendar.selectedDate() == QDate(2026, 11, 20)
    field.calendar.clicked.emit(QDate(2026, 11, 24))
    assert field.text() == "2026-11-24" and finished == ["2026-11-24"] and not field.popup.isVisible()
    field.setText("")
    field.pick()
    assert field.calendar.selectedDate() == QDate.currentDate()  # empty: today to start from


# ---------- the freeze log ----------

def test_freeze_log_notes_where_the_window_was_busy(qtbot, tmp_path, monkeypatch):
    log = tmp_path / "freezes.log"
    monkeypatch.setattr(watchdog, "log_path", lambda: log)
    watch = watchdog.FreezeWatch(limit=0.3)
    try:
        qtbot.wait(250)

        def busy_here():
            time.sleep(0.9)  # the window's thread does not answer

        busy_here()
        qtbot.waitUntil(lambda: log.is_file(), timeout=3000)
    finally:
        watch.stop()
    text = log.read_text(encoding="utf-8")
    assert "froze" in text and "busy_here" in text and str(Path.home()) not in text.replace("\\", "/")
    assert watchdog.recent(1)[0].startswith(text.split("\n")[0][:10])


# ---------- the Data tab ----------

def test_body_parts_of_the_opensim_coordinates():
    assert outputs.column_group("arm_rot_r") == ("Right arm", "Shoulder and upper arm", "")
    assert outputs.column_group("arm_rot_l") == ("Left arm", "Shoulder and upper arm", "")
    for name in ("L5_S1_Flex_Ext", "L5_S1_Lat_Bending", "L5_S1_axial_rotation"):
        assert outputs.column_group(name) == ("Trunk and pelvis", "Trunk", "")
    assert outputs.column_group("hip_r_x") == ("Right leg", "Hip and thigh", "")
    assert outputs.column_group("elbow_flex_r") == ("Right arm", "Elbow and forearm", "")


def test_csv_of_compared_trials(tmp_path):
    def table(name, cols, n):
        return outputs.Table(name, tmp_path / name, np.arange(n) / 10, cols,
                             np.arange(n * len(cols), dtype=float).reshape(n, len(cols)), ["deg"] * len(cols))

    out = outputs.write_compare_csv([("Trial 1 (A)", table("a", ["x", "y"], 2)),
                                     ("Trial 2 (B)", table("b", ["x"], 3))], tmp_path / "c.csv", ["x", "y"])
    rows = list(csv.reader(out.open(encoding="utf-8")))
    assert rows[0] == ["trial", "time (s)", "x (deg)", "y (deg)"]
    assert [r[0] for r in rows[1:]] == ["Trial 1 (A)"] * 2 + ["Trial 2 (B)"] * 3
    assert rows[3] == ["Trial 2 (B)", "0.00000", "0", ""]  # trial 2 has no y: an empty cell
    with pytest.raises(outputs.OutputError):
        outputs.write_compare_csv([], tmp_path / "d.csv", ["x"])


# ---------- layout ----------

def test_sidebar_has_no_ticks_and_cameras_table_widths(qtbot, tmp_path, monkeypatch):
    root = tmp_path / "S"
    session = _finished(root, monkeypatch)
    monkeypatch.setattr(QMessageBox, "exec", lambda box: 0)
    win = MainWindow()
    qtbot.addWidget(win)
    win.set_session(root, session)
    assert "✓" in win.badges().values()
    assert not any("✓" in win.sidebar.item(i).text() for i in range(win.sidebar.count()))
    win.go("cameras")
    cams = win.section("cameras")
    from mocapapp.gui.sections import cameras as cameras_mod

    assert cams.table.columnWidth(cameras_mod.LAYOUTS) == cameras_mod.LAYOUTS_WIDTH
    assert cams.table.horizontalHeaderItem(cameras_mod.ADVICE).text() == "Advice"
    assert cams.table.wordWrap()


def test_participant_data_dialog_opens_with_sizes(qtbot, tmp_path, monkeypatch):
    root = tmp_path / "S"
    session = _finished(root, monkeypatch)
    win = MainWindow()
    qtbot.addWidget(win)
    win.set_session(root, session)
    dlg = privacy_dialog.ParticipantDataDialog(win, session, root)
    qtbot.addWidget(dlg)
    assert all("stored (" in dlg.table.item(r, 3).text() for r in range(2))
