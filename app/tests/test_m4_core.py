"""M4 core: PDFs, texts, workflow helpers shared by CLI and GUI."""

from pathlib import Path

import cv2
import pypdf
import pytest

from mocapapp.cli.main import main
from mocapapp.core import pdfs
from mocapapp.core.calibration.intrinsics import BoardDetector, BoardSpec
from mocapapp.core.session import Layout, load_session
from mocapapp.core.texts import s, tutorial
from mocapapp.core.workflow import (
    NewSession,
    SetupError,
    check_new_session,
    create_session,
    inputs_ready,
    pick_video,
    prepare_session,
    set_mapping,
)
from tests.conftest import make_video


@pytest.mark.parametrize("kind", ["charuco", "chess"])
def test_printed_board_is_detected_by_the_app(kind):
    spec = BoardSpec(kind, (5, 8), 25.0)
    img = cv2.copyMakeBorder(pdfs.board_image(spec), 60, 60, 60, 60, cv2.BORDER_CONSTANT, value=255)
    found = BoardDetector(spec).detect(img)
    assert found is not None and len(found[0]) == spec.n_corners


def test_board_pdf(tmp_path):
    out = pdfs.board_pdf(tmp_path / "b.pdf", BoardSpec("charuco", (5, 8), 25.0))
    page = pypdf.PdfReader(out).pages[0]
    text = page.extract_text()
    assert "100 %" in text and "5 cm" in text and "DICT_4X4_50" in text
    assert float(page.mediabox.width) > float(page.mediabox.height)  # landscape A4
    with pytest.raises(pdfs.PdfError, match="does not fit on A3"):
        pdfs.board_pdf(tmp_path / "big.pdf", BoardSpec("chess", (9, 14), 60.0))


def test_consent_pdf_is_plain_printable_text(tmp_path):
    from mocapapp.core.session import StudyInfo

    info = StudyInfo(study_name="Gait 2026", researchers=[("A. Researcher", "a@uni.example"), ("B. Second", "")],
                     risks="Mild effort.", purpose="word " * 80)
    out = pdfs.consent_pdf(tmp_path / "c.pdf", "PA26-K7M2QX4", info=info)
    reader = pypdf.PdfReader(out)
    assert not reader.get_fields()  # no form boxes: what is entered in the app is printed text
    text = " ".join(" ".join(p.extract_text().split()) for p in reader.pages)
    assert text.startswith("Participation consent form") and "withdraw" in text
    assert "Pseudonym: PA26-K7M2QX4" in text and "Study name: Gait 2026" in text
    assert "A. Researcher (a@uni.example)" in text and "B. Second" in text and "Risks: Mild effort." in text
    assert text.count("word") == 80  # long text wraps, nothing is cut off
    assert "Compensation: ___" in text  # left blank in the app: a line to write on
    for gone in ("TEMPLATE", "Your rights", "[", "Template version", "(printed)", "Height", "mass",
                 "Data controller", "Benefits"):
        assert gone not in text, gone
    assert "(Optional) I consent" in text and "Data already published can no longer be removed." in text


def test_all_consent_forms_in_one_pdf(tmp_path, capsys):
    from mocapapp.core.session import StudyInfo, save_session
    from tests.m3_fakes import make_session

    out = pdfs.consent_pdf(tmp_path / "all.pdf", info=StudyInfo(study_name="Gait"), codes=["A-2345672", "B-2345672"])
    pages = [" ".join(p.extract_text().split()) for p in pypdf.PdfReader(out).pages]
    starts = [i for i, t in enumerate(pages) if t.startswith("Participation consent form")]
    assert len(starts) == 2 and "Pseudonym: A-2345672" in " ".join(pages[:starts[1]])
    assert "Pseudonym: B-2345672" in " ".join(pages[starts[1]:])
    session = make_session(tmp_path / "s", n_trials=3)
    save_session(session, tmp_path / "s")
    assert main(["pdf", "consent", "--out", str(tmp_path / "cli.pdf"), "--session", str(tmp_path / "s"),
                 "--all"]) == 0
    text = " ".join(p.extract_text() for p in pypdf.PdfReader(tmp_path / "cli.pdf").pages)
    assert all(f"T1-ABCDEF{i}" in text for i in (1, 2, 3))
    with pytest.raises(SystemExit):
        main(["pdf", "consent", "--out", str(tmp_path / "x.pdf"), "--all"])


def test_cli_pdf(tmp_path, capsys):
    assert main(["pdf", "board", "--out", str(tmp_path / "b.pdf"), "--type", "chess"]) == 0
    assert main(["pdf", "consent", "--out", str(tmp_path / "c.pdf"), "--code", "X-2345672"]) == 0
    assert (tmp_path / "b.pdf").is_file() and (tmp_path / "c.pdf").is_file()


def test_texts():
    pages = tutorial()
    assert len(pages) == 8
    assert pages[6].downloads == ("board",) and pages[7].downloads == ("consent",)
    assert "[[download" not in pages[7].markdown
    assert "60 frames per second" in pages[1].markdown and "Z points up" in pages[4].markdown
    assert "sync cue" in s("sync_reminder") and "Layouts" in pages[0].markdown


def _cams(tmp_path, n=2):
    dirs = []
    for i in range(1, n + 1):
        d = tmp_path / "raw" / f"cam{i}"
        make_video(d / "intrinsic.mp4", seconds=0.3 + 0.05 * i)
        make_video(d / "extrinsic.mp4", seconds=0.6 + 0.05 * i)
        make_video(d / "run1.mp4", seconds=1.0 + 0.05 * i)
        dirs.append(d)
    return dirs


def test_new_session_checks(tmp_path):
    spec = NewSession(out_root=tmp_path / "s", n_participants=2, camera_dirs=[tmp_path / "nope"], heights=["1.8", "x"])
    levels = {(i.where, i.level) for i in check_new_session(spec)}
    assert ("cameras", "error") in levels and ("cam01", "error") in levels and ("participant 2", "error") in levels
    with pytest.raises(SetupError):
        create_session(spec)


def test_changed_sources_are_prepared_again(tmp_path):
    dirs = _cams(tmp_path)
    root, session = create_session(NewSession(out_root=tmp_path / "s", n_participants=1, camera_dirs=dirs,
                                              heights=["1.7"]))
    report, plan = prepare_session(session, root, progress=lambda m: None)
    assert report.ok and plan is not None and inputs_ready(session, root)
    layout = Layout(root)

    # another extrinsic video: the old copy and anything computed from it are dropped
    other = tmp_path / "elsewhere" / "ext.mp4"
    make_video(other, seconds=0.8)
    layout.layout_work("L1").mkdir(parents=True, exist_ok=True)
    (layout.layout_work("L1") / "extrinsics_cam01.json").write_text("{}")
    layout.trial_calib("1").write_text("x")
    pick_video(session, "cam01", "extrinsic", other, root)
    assert not layout.layout_input("L1", "cam01").exists()
    assert not (layout.layout_work("L1") / "extrinsics_cam01.json").exists() and not layout.trial_calib("1").exists()
    assert not inputs_ready(session, root)
    prepare_session(session, root, progress=lambda m: None)
    assert inputs_ready(session, root)
    assert session.layout("L1").entry("cam01").extrinsic.origin == "manual"

    # remapping a trial file replaces its copy, even if a stale copy is still there
    new_trial = dirs[1] / "take9.mp4"
    make_video(new_trial, seconds=0.9)
    set_mapping(session, {("cam01", "1"): dirs[0] / "run1.mp4", ("cam02", "1"): new_trial}, root)
    assert not layout.trial_input("1", "cam02").exists()
    prepare_session(session, root, progress=lambda m: None)
    stamp = layout.trial_input("1", "cam02").with_name("cam02.mp4.source").read_text()
    assert "take9.mp4" in stamp and load_session(root).trials[0].mapping_method == "manual"


def test_gone_calibration_videos_use_the_project_copies(tmp_path):
    """Originals of calibration videos removed after they were copied: the copies are used (trial 13, P&A pilot)."""
    from mocapapp.core.validate import validate

    dirs = _cams(tmp_path)
    root, session = create_session(NewSession(out_root=tmp_path / "s", n_participants=1, camera_dirs=dirs,
                                              heights=["1.7"]))
    prepare_session(session, root, progress=lambda m: None)
    layout = Layout(root)
    copies = [layout.camera_input("cam01"), layout.layout_input("L1", "cam01")]
    stamps = [c.stat().st_mtime_ns for c in copies]
    (dirs[0] / "intrinsic.mp4").unlink()
    (dirs[0] / "extrinsic.mp4").unlink()

    report = validate(session, root)
    assert report.ok, [str(i) for i in report.issues]
    gone = [i.where for i in report.issues if "is gone. The copy in the project is used" in i.what]
    assert gone == ["cam01 intrinsic", f"{session.layout('L1').name} cam01 extrinsic"]
    assert session.camera("cam01").intrinsic is not None and session.layout("L1").entry("cam01").extrinsic
    report, plan = prepare_session(session, root, progress=lambda m: None)
    assert report.ok and plan is not None and inputs_ready(session, root)
    assert [c.stat().st_mtime_ns for c in copies] == stamps  # kept, not copied again

    # without the copy it still asks for the video
    copies[0].unlink()
    report = validate(session, root)
    assert not report.ok and any(i.where == "cam01 intrinsic" and i.level == "action" for i in report.issues)


def test_choosing_the_projects_own_copy_never_deletes_it(tmp_path):
    dirs = _cams(tmp_path)
    root, session = create_session(NewSession(out_root=tmp_path / "s", n_participants=1, camera_dirs=dirs,
                                              heights=["1.7"]))
    prepare_session(session, root, progress=lambda m: None)
    copy = Layout(root).camera_input("cam02")
    session.camera("cam02").intrinsic.file = str(copy)
    session.camera("cam02").intrinsic.origin = "manual"
    report, plan = prepare_session(session, root, progress=lambda m: None)
    assert report.ok and plan is not None and copy.is_file() and inputs_ready(session, root)


def test_sample_session_layout(tmp_path, monkeypatch):
    """Without the 30 s conversion: the sample session is marked imported and assembled."""
    from mocapapp.core import sample

    def fake_convert(work: Path) -> Path:
        work.mkdir(parents=True, exist_ok=True)
        (work / "Calib.toml").write_text("[cam_1]\n")
        return work / "Calib.toml"

    monkeypatch.setattr(sample, "convert_demo_calibration", fake_convert)
    root, session = sample.make_sample_session(tmp_path, progress=lambda m: None)
    assert session.calibration_source == "imported" and session.trials[0].height_m == 1.72
    assert inputs_ready(session, root)
    from mocapapp.core.calibration.service import calibration_state

    assert set(calibration_state(session, root).values()) == {"ready"}
    assert (Layout(root).trial("1") / "calibration" / "Calib_scene.toml").is_file()


def test_moved_camera_folder_with_chosen_videos_does_not_block(tmp_path):
    """P&A pilot: the camera folders were moved twice; every trial had its own videos chosen, yet each move stopped
    every new trial with 'Folder ... does not exist'."""
    import shutil

    from mocapapp.core.validate import validate

    dirs = _cams(tmp_path)
    root, session = create_session(NewSession(out_root=tmp_path / "s", n_participants=1, camera_dirs=dirs,
                                              heights=["1.7"]))
    prepare_session(session, root, progress=lambda m: None)
    moved = tmp_path / "elsewhere" / "cam1"
    shutil.move(str(dirs[0]), str(moved))
    trial = session.trials[0]
    trial.videos["cam01"], trial.mapping_method = str(moved / "run1.mp4"), "manual"

    report = validate(session, root)
    assert report.ok, [str(i) for i in report.issues]
    assert any(i.where == "cam01" and i.level == "info" and "no longer exists" in i.what for i in report.issues)

    # a trial without a video for that camera still needs the folder
    trial.videos.pop("cam01")
    report = validate(session, root)
    assert any(i.where == "cam01" and i.level == "error" for i in report.issues)


def test_a_copy_stays_when_only_the_originals_time_changed():
    from mocapapp.core.assemble import _same_source

    old = '{"source": "D:\\\\cam01\\\\extrinsic.mp4", "size": 40330354, "mtime": 1795080422, "fps": null}'
    moved_back = '{"source": "D:\\\\cam01\\\\extrinsic.mp4", "size": 40330354, "mtime": 1796732396, "fps": null}'
    other = '{"source": "D:\\\\cam01\\\\extrinsic.mp4", "size": 40330355, "mtime": 1795080422, "fps": null}'
    assert _same_source(old, moved_back, frame_rate=False) and _same_source(old, moved_back, frame_rate=True)
    assert not _same_source(old, other, frame_rate=False)
    assert not _same_source(old, old.replace('"fps": null', '"fps": 30.0'), frame_rate=True)
