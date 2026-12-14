"""Command line entry point: `mocapapp <command>`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def _projects_folder(given: str | None) -> Path | None:
    """--dir, else where the app keeps projects (its settings), else None."""
    if given:
        return Path(given)
    try:
        from mocapapp.gui.common import projects_folder

        return projects_folder()
    except Exception:  # the settings could not be read: the check falls back to the app's own drive
        return None


def _cmd_doctor(args: argparse.Namespace) -> int:
    from mocapapp.core.env import run_checks

    checks = run_checks(_projects_folder(args.dir))
    for c in checks:
        mark = "OK  " if c.ok else "FAIL"
        print(f"[{mark}] {c.name}: {c.detail}")
        if not c.ok and c.fix:
            print(f"       -> {c.fix}")
    return 0 if all(c.ok for c in checks) else 1


def _pairs(values: list[str] | None, what: str) -> dict[str, str]:
    out = {}
    for v in values or []:
        key, sep, val = v.partition("=")
        if not sep or not key or (not val and what != "set"):
            raise SystemExit(f"--{what} expects NAME=VALUE, got '{v}'.")
        out[key.strip()] = val.strip()
    return out


def _cmd_session_new(args: argparse.Namespace) -> int:
    from mocapapp.core.workflow import NewSession, SetupError, check_new_session, create_session

    cams = _pairs(args.cam, "cam")
    if not cams:
        raise SystemExit("Give at least two cameras: --cam cam01=<folder> --cam cam02=<folder>.")
    names = sorted(cams, key=lambda n: (len(n), n))
    expected = [f"cam{i:02d}" for i in range(1, len(names) + 1)]
    if names != expected:
        raise SystemExit(f"Name cameras {', '.join(expected)} (got {', '.join(names)}); "
                         "the order must match the calibration file.")
    picks = {(n, "intrinsic"): Path(f) for n, f in _pairs(args.intrinsic, "intrinsic").items()}
    picks |= {(n, "extrinsic"): Path(f) for n, f in _pairs(args.extrinsic, "extrinsic").items()}
    spec = NewSession(out_root=Path(args.out), n_participants=args.participants,
                      camera_dirs=[Path(cams[n]) for n in names], study=args.study or "",
                      heights=args.heights.split(",") if args.heights else [], picks=picks,
                      trials_per_participant=args.trials_per_participant)
    for issue in check_new_session(spec):
        if issue.level != "error":
            print(issue)
    try:
        root, session = create_session(spec)
    except SetupError as exc:
        print(exc)
        return 1
    print(f"Session created: {root}")
    for p in session.participants:
        trials = ", ".join(t.label for t in session.trials_of(p.label))
        print(f"  participant {p.label}: pseudonym {p.code}, height {p.height_m or 'auto (not recommended)'}, "
              f"trial{'s' if session.trials_per_participant > 1 else ''} {trials}")
    print("Next: mocapapp validate --session", root)
    return 0


def _cmd_session_pseudonym(args: argparse.Namespace) -> int:
    from mocapapp.core.session import load_session
    from mocapapp.core.workflow import SetupError, new_pseudonym, rename_participant

    root = Path(args.session)
    session = load_session(root)
    try:
        session.participant(args.participant)
        person = (new_pseudonym(session, root, args.participant, args.confirm) if args.random
                  else rename_participant(session, root, args.participant, args.set, args.confirm))
    except (SetupError, KeyError) as exc:
        print(exc if isinstance(exc, SetupError) else f"There is no participant {args.participant} in this session.")
        if isinstance(exc, SetupError) and "needs confirming" in str(exc):
            print("Run the same command with --confirm to change it.")
        return 1
    print(f"Participant {person.label}: pseudonym {person.code}")
    return 0


def _cmd_session_move(args: argparse.Namespace) -> int:
    from mocapapp.core.session import load_session
    from mocapapp.core.workflow import SetupError, move_session, plan_move

    root = Path(args.session)
    try:
        plan = plan_move(load_session(root), root, Path(args.to))
        print(plan.describe())
        if args.dry_run:
            return 0
        dest, warnings = move_session(plan)
    except SetupError as exc:
        print(exc)
        return 1
    print(f"Session moved to {dest}")
    for w in warnings:
        print(w)
    print("A project file (.mocapproj) for this session must be saved again: "
          f"mocapapp project save --session \"{dest}\" --out <file>")
    return 1 if warnings else 0


def _print_details(session) -> None:
    for d in session.details:
        kind = {"number": f"number{f' ({d.unit})' if d.unit else ''}", "choice": "choice: " + " / ".join(d.choices),
                "text": "text"}[d.kind]
        print(f"  [{'x' if d.enabled else ' '}] {d.key}: {d.label} - {kind}{'' if d.builtin else ' (custom)'}")


def _cmd_session_import(args: argparse.Namespace) -> int:
    """Participants and their details from a CSV file (0.2.0rc3; as Participants > Import CSV in the app)."""
    from mocapapp.core.participants_csv import example_header, import_participants
    from mocapapp.core.session import load_session
    from mocapapp.core.workflow import SetupError

    root = Path(args.session)
    session = load_session(root)
    try:
        result = import_participants(session, root, Path(args.file))
    except (OSError, SetupError) as exc:
        print(exc)
        print(f"The first row names the columns, for this project: {example_header(session)}")
        return 1
    print(result.summary())
    return 0


def _cmd_session_details(args: argparse.Namespace) -> int:
    """Which participant details are asked per trial (0.1.0rc13)."""
    from mocapapp.core.session import load_session
    from mocapapp.core.workflow import SetupError, add_detail, remove_detail, set_detail_enabled

    root = Path(args.session)
    session = load_session(root)
    try:
        for spec in args.add or []:
            label, _, rest = spec.partition(":")
            kind, _, extra = rest.partition(":")
            kind = kind.strip().lower() or "text"
            if kind == "choice":
                add_detail(session, root, label, "choice", choices=extra.replace(",", "/").split("/"))
            else:
                add_detail(session, root, label, kind, unit=extra)
        for key in args.enable or []:
            set_detail_enabled(session, root, key, True)
        for key in args.disable or []:
            set_detail_enabled(session, root, key, False)
        for key in args.remove or []:
            try:
                remove_detail(session, root, key)
            except KeyError:
                raise SetupError(f"No participant detail '{key}' in this session.") from None
    except SetupError as exc:
        print(exc)
        return 1
    print("Participant details ([x] = asked for every trial):")
    _print_details(session)
    return 0


def _cmd_session_trial_details(args: argparse.Namespace) -> int:
    from mocapapp.core.session import load_session
    from mocapapp.core.workflow import SetupError, set_trial_detail

    root = Path(args.session)
    session = load_session(root)
    try:
        trial = session.trial(args.trial)
        for key, value in _pairs(args.set, "set").items():
            try:
                set_trial_detail(session, root, args.trial, key, value)
            except KeyError:
                raise SetupError(f"No participant detail '{key}' in this session (see: mocapapp session "
                                 "details).") from None
    except (SetupError, KeyError) as exc:
        print(exc if isinstance(exc, SetupError) else f"There is no trial {args.trial} in this session.")
        return 1
    print(f"Trial {trial.label} ({trial.code}):")
    for d in session.asked_details:
        value = trial.details.get(d.key, "")
        if d.key == "height" and not value:
            value = f"{trial.height_m:g} (participant's height)" if trial.height_m else "not given (estimated)"
        print(f"  {d.label}: {value or '-'}{f' {d.unit}' if value and d.unit and d.key != 'height' else ''}")
    return 0


def _cmd_session_add_trial(args: argparse.Namespace) -> int:
    from mocapapp.core.session import load_session
    from mocapapp.core.workflow import SetupError, add_trial

    root = Path(args.session)
    session = load_session(root)
    try:
        trial = add_trial(session, root, args.participant)
    except (SetupError, KeyError) as exc:
        print(exc if isinstance(exc, SetupError) else f"There is no participant {args.participant} in this session.")
        return 1
    print(f"Trial {trial.label} added for participant {trial.participant} ({trial.code}); details copied from "
          "their earlier trial.")
    print(f"Next: choose its videos with mocapapp trial videos --session \"{root}\" --trial {trial.label} "
          "--set camNN=FILE (one per camera), then mocapapp trial check.")
    return 0


def _cmd_session_remove_trial(args: argparse.Namespace) -> int:
    from mocapapp.core.session import load_session
    from mocapapp.core.workflow import SetupError, remove_empty_trial

    root = Path(args.session)
    session = load_session(root)
    try:
        remove_empty_trial(session, root, args.trial)
    except SetupError as exc:
        print(str(exc).replace("Delete it with its data instead (you will be asked to type the pseudonym).",
                               f"Delete it with its data: mocapapp delete-trial --session \"{root}\" "
                               f"--trial {args.trial}"))
        return 1
    except KeyError:
        print(f"There is no trial {args.trial} in this session.")
        return 1
    print(f"Trial {args.trial} removed.")
    return 0


def _print_mapping(session, report) -> None:
    print(f"\nTrial videos ({report.mapping_method}):")
    for t in session.trials:
        lay = session.trial_layout(t.label)
        cells = []
        for cid in (lay.camera_ids() if lay else []):
            name = Path(t.videos.get(cid, "-")).name
            flag = "?" if (cid, t.label) in report.low_confidence else ""
            cells.append(f"{cid}={name}{flag}")
        print(f"  trial {t.label:<4} {t.code:<15} {lay.name if lay else '(no layout)'}: " + "  ".join(cells))
    if report.needs_mapping_review:
        print("  Check this table. Fix it with: mocapapp map --session <dir> --set cam01:<trial>=<file> ...")


def _imported(session) -> bool:
    """Sessions with an imported calibration (the sample) have their videos in place: nothing to check or copy."""
    if session.calibration_source != "imported":
        return False
    print("This session uses an imported calibration and its videos are already in place (for example, the "
          "sample session). Checking or copying videos is not needed; continue with 'mocapapp run'.")
    return True


def _cmd_validate(args: argparse.Namespace) -> int:
    from mocapapp.core.session import load_session, save_session
    from mocapapp.core.validate import validate

    root = Path(args.session)
    session = load_session(root)
    if _imported(session):
        return 0
    report = validate(session, root)
    for issue in report.issues:
        print(issue)
    if report.mapping_method:
        _print_mapping(session, report)
    save_session(session, root)
    print("\nValidation passed." if report.ok else "\nValidation found problems that must be fixed (see above).")
    return 0 if report.ok else 1


def _cmd_map(args: argparse.Namespace) -> int:
    from mocapapp.core.session import load_session, save_session

    root = Path(args.session)
    session = load_session(root)
    if _imported(session):
        return 0
    from mocapapp.core.workflow import SetupError, set_mapping

    table = {}
    for item in args.set:
        left, sep, file = item.partition("=")
        cam, sep2, label = left.partition(":")
        if not (sep and sep2):
            raise SystemExit(f"--set expects cam01:<trial>=<file>, got '{item}'.")
        table[(cam, label)] = Path(file)
    try:
        set_mapping(session, table, root)
    except (SetupError, KeyError) as exc:
        raise SystemExit(str(exc).strip("'\"")) from exc
    save_session(session, root)
    print("Mapping saved as manual. Run `mocapapp validate` again.")
    return 0


def _cmd_pick(args: argparse.Namespace) -> int:
    from mocapapp.core.session import load_session, save_session
    from mocapapp.core.workflow import SetupError, pick_video

    root = Path(args.session)
    session = load_session(root)
    try:
        pick_video(session, args.camera, args.role, Path(args.file), root, layout=args.layout)
    except (SetupError, KeyError) as exc:
        raise SystemExit(str(exc).strip("'\"")) from exc
    save_session(session, root)
    print(f"{args.camera} {args.role} = {Path(args.file).resolve()}. Run `mocapapp validate` again.")
    return 0


def _cmd_assemble(args: argparse.Namespace) -> int:
    from mocapapp.core.assemble import assemble_trials, plan_inputs, prepare_inputs
    from mocapapp.core.session import load_session, save_session
    from mocapapp.core.validate import validate

    root = Path(args.session)
    session = load_session(root)
    if _imported(session):
        return 0
    report = validate(session, root)
    if not report.ok:
        for issue in report.issues:
            print(issue)
        print("\nFix these problems first (mocapapp validate).")
        return 1
    plan = plan_inputs(session, root, report)
    print(plan.describe())
    if args.dry_run:
        return 0
    prepare_inputs(plan, report)
    if args.command == "assemble":
        assemble_trials(session, root)
    save_session(session, root)
    return 0


def _print_issues(issues) -> bool:
    for issue in issues:
        print(issue)
    return not any(i.level in ("error", "action") for i in issues)


def _layout_arg(session, layout: str | None, camera: str | None = None) -> str:
    """--layout, or the only layout (with this camera)."""
    if layout:
        session.layout(layout)
        return layout
    layouts = session.layouts_with_camera(camera) if camera else session.layouts
    if len(layouts) != 1:
        where = f" with {camera}" if camera else ""
        raise ValueError(f"There are {len(layouts)} layouts{where}: say which one with --layout "
                         f"({', '.join(x.id for x in layouts) or 'none yet'}).")
    return layouts[0].id


def _cmd_scene(args: argparse.Namespace) -> int:
    from mocapapp.core.calibration import scene_points as sp
    from mocapapp.core.calibration.service import (
        CalibrationStepError,
        layout_scene,
        set_layout_points,
        write_calibration,
    )
    from mocapapp.core.session import load_session, save_session

    root = Path(args.session)
    session = load_session(root)
    try:
        layout = _layout_arg(session, args.layout)
        if args.scene_command == "set":
            try:
                scene = layout_scene(session, layout)
            except CalibrationStepError:
                scene = sp.Scene()
            if args.unit:
                scene.unit = args.unit
            if args.csv:
                scene.points = sp.from_csv(Path(args.csv).read_text(encoding="utf-8-sig"), scene.unit)
            if args.snippet:
                scene.points = sp.from_snippet(Path(args.snippet).read_text(encoding="utf-8"))
            if args.origin is not None:
                scene.origin_text = args.origin
            if args.x_axis is not None:
                scene.x_axis_text = args.x_axis
            if args.y_note is not None:
                scene.y_axis_note = args.y_note
            for line in set_layout_points(session, root, layout, scene):
                print(line)
            if session.calibration_source == "app":  # recomputed positions: rewrite the trials' calibration
                write_calibration(session, root)
            save_session(session, root)
            print(f"{len(scene.points)} reference points saved for {session.layout(layout).name}.")
        scene = layout_scene(session, layout)
    except (CalibrationStepError, ValueError, KeyError) as exc:
        print(str(exc).strip("'\""))
        return 1
    if args.scene_command == "show":
        print(sp.axes_description(scene))
        print()
        print(sp.to_csv(scene.points, scene.unit) if args.format == "csv" else scene.as_config_snippet())
        return 0
    ok = _print_issues(sp.check_scene(scene))
    print("\nReference points OK." if ok else "\nFix the reference points (see above).")
    return 0 if ok else 1


def _cmd_calibrate(args: argparse.Namespace) -> int:
    from mocapapp.core.calibration import extrinsics as ex
    from mocapapp.core.calibration import service
    from mocapapp.core.session import load_session, save_session

    root = Path(args.session)
    session = load_session(root)
    try:
        if args.calib_command == "intrinsics":
            cams = [args.camera] if args.camera else None
            for r in service.run_intrinsics(session, root, cams, args.every, args.force):
                print(f"{r.camera}: {r.rms_px:.3f} px from {r.n_used}/{r.n_frames} frames, coverage {r.coverage:.0%}, "
                      f"tilt spread {r.tilt_spread_deg:.0f} deg, {r.layout} -> {r.status.upper()}")
                for a in r.advice:
                    print(f"    -> {a}")
        elif args.calib_command == "frame":
            layout = _layout_arg(session, args.layout, args.camera)
            print(service.export_frame(root, layout, args.camera, args.frame))
            print("Measure the pixel position (u = from left, v = from top) of each visible reference point and "
                  "write label,u,v lines to a CSV ('hidden' for points this camera cannot see).")
        elif args.calib_command == "extrinsics":
            layout = _layout_arg(session, args.layout, args.camera)
            clicks = ex.read_clicks_csv(Path(args.points).read_text(encoding="utf-8-sig"))
            r = service.run_extrinsics(session, root, layout, args.camera, clicks, args.frame, args.override)
            pos = ", ".join(f"{v:.2f}" for v in r.camera_position)
            print(f"{r.camera}: {r.rms_px:.2f} px = {r.rms_cm:.2f} cm from {r.n_points} points; camera at ({pos}) m "
                  f"-> {r.status.upper()}{' (overridden)' if r.overridden else ''}")
            for w in r.warnings:
                print(f"    -> {w}")
            if r.status == "fail" and not r.overridden:
                print(f"    Above {ex.WARN_CM} cm this camera blocks the run. "
                      "Fix the points, or accept with --override.")
        elif args.calib_command == "status":
            for cam in session.cameras:
                print(f"{service.camera_title(session, cam.id)}: {service._intrinsic_state(root, cam)}")
            for lay in session.layouts:
                for what, state in service.layout_state(session, root, lay.id).items():
                    print(f"{what}: {state}")
            return 0
        elif args.calib_command in ("position", "video"):
            print("A camera moved between trials is now a second layout: mocapapp layout duplicate --layout L1, "
                  "then layout edit --video camNN=FILE and trial edit --trial N --layout L2. Another intrinsic video "
                  "is a second camera: mocapapp camera duplicate --camera camNN, then camera edit --intrinsic FILE.")
            return 1
        if args.calib_command in ("intrinsics", "extrinsics"):
            written = service.write_calibration(session, root)
            if written:
                print(f"Calibration written for {len(written)} trial(s).")
    except (service.CalibrationStepError, ex.ExtrinsicsError, ValueError) as exc:
        print(exc)
        return 1
    except KeyError as exc:
        print(str(exc).strip("'\""))
        return 1
    finally:
        save_session(session, root)
    return 0


def _cmd_confirm(args: argparse.Namespace) -> int:
    print("A sync-cue confirmation is no longer needed. Remember to record a sync cue (for example a clap) at the "
          "start of every trial video.")
    return 0


def _cmd_consent(args: argparse.Namespace) -> int:
    from datetime import datetime

    from mocapapp.core.session import load_session, save_session

    root = Path(args.session)
    session = load_session(root)
    trial = session.trial(args.trial)
    if args.attest:
        trial.consent.attested = True
        trial.consent.attested_at = datetime.now().isoformat(timespec="seconds")
    if args.raw_storage is not None:
        trial.consent.raw_footage_storage = args.raw_storage == "yes"
        trial.delete_raw = not trial.consent.raw_footage_storage  # default follows consent (§6.2)
    save_session(session, root)
    print(f"Trial {trial.label} ({trial.code}): consent attested={trial.consent.attested}, "
          f"raw footage storage={trial.consent.raw_footage_storage}, delete raw after run={trial.delete_raw}.")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    import threading

    from mocapapp.core import runner
    from mocapapp.core.session import load_session

    root = Path(args.session)
    session = load_session(root)
    chosen = [v.strip() for item in args.trial or [] for v in item.split(",") if v.strip()]
    labels = chosen or [t.label for t in session.trials if t.raw_present]
    if args.fix_sync:  # every player first (one after another), then the trials run without waiting for anyone
        if not chosen:
            raise SystemExit("--fix-sync needs --trial (one or several).")
        checked = []
        for label in chosen:
            print(f"Trial {label}: the synchronisation player opens. Close it when the offsets look right.")
            if runner.sync_player(session, root, label):
                checked.append(label)
            else:
                print(f"Trial {label}: the player stopped with an error; this trial is left out.")
        todo = list(checked)
        runner.run_queue(session, root, lambda: todo.pop(0) if todo else None, _printer(args.verbose))
        states = session.run_state.trial_status
        return 0 if checked == chosen and all(states.get(lb) == "done" for lb in chosen) else 1
    issues = runner.preflight(session, root, labels)
    if not _print_issues(issues):
        print("\nFix the items above before running.")
        return 1
    est = runner.estimate_seconds(session, root, labels)
    print(f"Rough time estimate on CPU: {est / 60:.0f} min. You can stop with Ctrl+C and resume later.\n")
    cancel = threading.Event()
    try:
        results = runner.run_session(session, root, labels, _printer(args.verbose), cancel, resume=not args.restart,
                                     accept_sync=args.accept_sync)
    except (KeyboardInterrupt, runner.Cancelled):
        cancel.set()
        print("\nStopped. Run the same command again to resume.")
        return 130
    print()
    for label, status in results.items():
        from mocapapp.core.readiness import status_message, trial_status

        state = trial_status(session, root, label)
        msg = status_message(session, root, label, state)
        print(f"trial {label}: {state}" + (f" - {msg}" if msg else ""))
        if status == "needs_sync_fix":
            print(f"    -> check it with: mocapapp run --session {root} --trial {label} --fix-sync"
                  f"   (or accept as is with --accept-sync)")
        elif status == "failed" and "synchronization" in session.run_state.stage_done.get(label, []):
            print(f"    -> if its synchronisation was wrong, check it with: mocapapp run --session {root} "
                  f"--trial {label} --fix-sync")
    from mocapapp.core.qa import write_report

    report, _ = write_report(session, root, labels)
    print(f"\nQuality report: {report}")
    return 0 if all(s == "done" for s in results.values()) else 1


def _printer(verbose: bool):
    from mocapapp.core.runner import Event, step_name

    last = {"pct": -1}

    def show(e: Event) -> None:
        if e.kind == "stage_start":
            print(f"[trial {e.trial}] {step_name(e.stage)[0].upper()}{step_name(e.stage)[1:]} ...", flush=True)
        elif e.kind == "stage_end":
            print(f"[trial {e.trial}]   {'done' if e.ok else 'FAILED'}: {e.message}", flush=True)
        elif e.kind == "progress" and e.fraction is not None:
            pct = int(e.fraction * 100)
            if pct // 5 != last["pct"] // 5:
                last["pct"] = pct
                print(f"[trial {e.trial}]   {pct}% of this trial", flush=True)
        elif e.kind == "needs_sync_fix":
            print(f"[trial {e.trial}]   synchronisation needs a fix: {e.message}", flush=True)
        elif e.kind == "line" and verbose:
            print(f"    {e.message}", flush=True)

    return show


def _cmd_qa(args: argparse.Namespace) -> int:
    from mocapapp.core.qa import LIGHT_TEXT, write_report
    from mocapapp.core.session import load_session

    root = Path(args.session)
    session = load_session(root)
    path, results = write_report(session, root, [args.trial] if args.trial else None)
    for r in results:
        print(f"trial {r.label} ({r.code}): {LIGHT_TEXT[r.light]} [{r.status}]")
        for m in r.metrics:
            print(f"    {m.name}: {m.value} {m.unit} -> {LIGHT_TEXT[m.light]}")
        for w in r.warnings:
            print(f"    ! {w}")
    print(f"Report: {path}")
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    from mocapapp.core.export import default_selection, export
    from mocapapp.core.qa import trial_qa
    from mocapapp.core.session import load_session

    root = Path(args.session)
    session = load_session(root)
    selection = args.select.split(",") if args.select else default_selection(session.settings.filter.type)
    labels = [args.trial] if args.trial else None
    qa = {t.label: trial_qa(session, root, t.label).light for t in session.active_trials
          if not labels or t.label in labels}
    try:
        out, warnings = export(session, root, selection, labels, qa)
    except ValueError as exc:
        print(exc)
        return 1
    for w in warnings:
        print(f"! {w}")
    print(f"Exported to {out}")
    return 0


def _cmd_pdf(args: argparse.Namespace) -> int:
    from mocapapp.core import pdfs

    if args.pdf_command == "board":
        from mocapapp.core.calibration.intrinsics import BoardSpec

        spec = BoardSpec(args.type, (args.rows - 1, args.cols - 1), args.square_mm, args.marker_bits)
        try:
            print(pdfs.board_pdf(Path(args.out), spec))
        except pdfs.PdfError as exc:
            print(exc)
            return 1
    else:
        from mocapapp.core.session import load_session

        session = load_session(Path(args.session)) if args.session else None
        if args.all and session is None:
            raise SystemExit("--all needs --session: the forms are made for that session's participants.")
        codes = [p.code for p in session.active_participants] if args.all else None
        print(pdfs.consent_pdf(Path(args.out), args.code or "", info=session.study_info if session else None,
                               codes=codes))
    return 0


def _cmd_sample(args: argparse.Namespace) -> int:
    from mocapapp.core.sample import SampleError, make_sample_session

    try:
        root, _ = make_sample_session(Path(args.out))
    except SampleError as exc:
        print(exc)
        return 1
    print(f"Sample session ready: {root}")
    print(f'Next: mocapapp participant consent --session "{root}" --participant 1 --state delete; '
          f'mocapapp run --session "{root}"')
    return 0


def _delete(args: argparse.Namespace, scope: str) -> int:
    from mocapapp.core import deletion
    from mocapapp.core.session import load_session

    root = Path(args.session)
    session = load_session(root)
    try:
        if scope == "raw":
            plan = deletion.plan_raw(session, root, args.trial, args.include_originals, after_run=args.after_run)
        elif scope == "trial":
            labels = [x.strip() for x in args.trial.split(",") if x.strip()]  # several: one list, one --confirm
            plan = deletion.plan_trials(session, root, labels, args.include_originals)
        elif args.trial:
            plan = deletion.plan_participant(session, root, args.trial, args.include_originals)
        else:
            plan = deletion.plan_session(session, root, args.include_originals)
    except deletion.DeletionError as exc:
        print(exc)
        return 1
    print(plan.describe())
    if not args.yes:
        confirm = f' --confirm "{plan.confirm_text}"' if plan.confirm_text else ""
        print(f"\nNothing was deleted (dry run). Add --yes{confirm} to delete.")
        return 0
    try:
        result = deletion.execute(plan, session, args.confirm)
    except deletion.DeletionError as exc:
        print(f"\n{exc}")
        return 1
    print(f"\nDeleted {result.deleted} item(s), {deletion.human_size(result.bytes)}.")
    for f in result.failures:
        print(f"Could not delete {f}")
    print("\nThe app cannot do these for you - please check:")
    for line in result.checklist:
        print(f"  [ ] {line}")
    return 1 if result.failures else 0


def _cmd_delete_raw(args: argparse.Namespace) -> int:
    return _delete(args, "raw")


def _cmd_delete_session(args: argparse.Namespace) -> int:
    return _delete(args, "participant")


def _cmd_delete_trial(args: argparse.Namespace) -> int:
    return _delete(args, "trial")


def _cmd_reminders(args: argparse.Namespace) -> int:
    from mocapapp.core.deletion import session_reminders
    from mocapapp.core.session import SESSION_FILE

    base = Path(args.root)
    roots = [base] if (base / SESSION_FILE).is_file() else sorted(p.parent for p in base.glob(f"*/{SESSION_FILE}"))
    found = 0
    for root in roots:
        for line in session_reminders(root):
            print(f"{root.name}: {line}")
            found += 1
    if not found:
        print("No raw footage waiting to be deleted.")
    return 0


def _cmd_models(args: argparse.Namespace) -> int:
    from mocapapp.core import models

    modes = models.MODES if args.mode == "all" else (args.mode,)
    kp = args.keypoints
    for m in models.models(modes, kp):
        print(f"[{'OK  ' if m.ready else 'MISS'}] {m.mode} {m.role}: {m.onnx.name}")
    gone = models.missing(modes, kp)
    if not gone:
        print("Everything needed is downloaded; processing works offline.")
        return 0
    if not args.download:
        size = f" (about {sum(models.SIZES_MB[m] for m in modes)} MB, once)" if kp == "Body_with_feet" else ""
        print(f"Missing {len(gone)} model(s). Download them{size} with --download.")
        return 1
    try:
        models.download(modes, keypoints=kp)
    except OSError as exc:
        print(exc)
        return 1
    return 0


def _cmd_diagnostics(args: argparse.Namespace) -> int:
    from mocapapp.core.diagnostics import diagnostics_text

    print(diagnostics_text(_projects_folder(None)))
    return 0


def _cmd_gui(args: argparse.Namespace) -> int:
    from mocapapp.gui.app import run_gui

    target = args.project or args.session
    return run_gui(Path(target) if target else None)


def _cmd_data(args: argparse.Namespace) -> int:
    from mocapapp.core import outputs
    from mocapapp.core.session import Layout, load_session

    root = Path(args.session)
    session = load_session(root)
    link = outputs.find_link(session, args.trial)
    if link is not None:  # imported Pose2Sim data (project pose2sim)
        tdir = Path(link.path)
    else:
        try:
            session.trial(args.trial)
        except KeyError:
            print(f"There is no trial {args.trial} in this session.")
            return 1
        tdir = Layout(root).trial(args.trial)
    who = link.name if link else f"trial {args.trial}"
    try:
        if args.markers:
            files = outputs.marker_files(tdir)
            source = args.markers if args.markers in files else next(iter(files), None)
            if source is None:
                print(f"{who.capitalize() if not link else who} has no 3D marker results"
                      + ("." if link else " yet. Run it first."))
                return 1
            table = outputs.read_markers(files[source]).table()
        else:
            mot = outputs.angle_file(tdir)
            if mot is None:
                print(f"{who.capitalize() if not link else who} has no joint angles"
                      + (" (use --markers)." if link else " yet. Run it first (or use --markers)."))
                return 1
            table = outputs.read_angles(mot)
        columns = [c.strip() for c in args.columns.split(",")] if args.columns else None
        if args.csv:
            print(f"Saved: {outputs.write_csv(table, Path(args.csv), columns)}")
            return 0
        rows = outputs.summary(table, columns)
    except outputs.OutputError as exc:
        print(exc)
        return 1
    print(f"{table.title} of {who}: {table.path.name}, {len(table.time)} frames, "
          f"{table.time[0]:.2f}-{table.time[-1]:.2f} s")
    print(f"  {'column':<26}{'min':>10}{'max':>10}{'range':>10}{'peak speed':>14}")

    def num(v):
        return "n/a" if v is None else f"{v:.3g}"

    for r in rows:
        print(f"  {r['column']:<26}{num(r['min']):>10}{num(r['max']):>10}{num(r['range']):>10}"
              f"{num(r['peak_speed']):>9} {outputs.rate_unit(r['unit'])}")
    return 0


def _cmd_project(args: argparse.Namespace) -> int:
    from mocapapp.core.project import ProjectError, load_project, save_project

    try:
        if args.project_command == "save":
            print(f"Project saved: {save_project(Path(args.out), Path(args.session), args.step)}")
            return 0
        p = load_project(Path(args.file))
    except ProjectError as exc:
        print(exc)
        return 1
    print(f"Session folder: {p.session}")
    print(f"Section: {p.step}")
    print(f"Saved: {p.saved_at} (mocapapp {p.app_version})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mocapapp", description="Markerless mocap with Pose2Sim (research use only).")
    from mocapapp import __version__

    parser.add_argument("--version", action="version", version=f"mocapapp {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    doctor = sub.add_parser("doctor", help="check that everything needed is installed")
    doctor.add_argument("--dir", help="folder where projects are stored, for the disk-space check (default: the "
                        "app's folder for new projects, else the last project's folder, else the app's own drive)")
    doctor.set_defaults(func=_cmd_doctor)

    mod = sub.add_parser("models", help="check or download the pose-estimation models (needed once, then offline)")
    mod.add_argument("--mode", choices=["lightweight", "balanced", "performance", "all"], default="balanced")
    mod.add_argument("--keypoints", choices=["Body_with_feet", "Whole_body_wrist", "Whole_body"],
                     default="Body_with_feet", help="keypoint set (Whole_body includes hands and face)")
    mod.add_argument("--download", action="store_true", help="download what is missing")
    mod.set_defaults(func=_cmd_models)

    diag = sub.add_parser("diagnostics", help="versions and checks to paste into a bug report (no personal data)")
    diag.set_defaults(func=_cmd_diagnostics)

    gui = sub.add_parser("gui", help="open the app window")
    gui.add_argument("--session", help="open this session directly")
    gui.add_argument("--project", help="open this project file (.mocapproj) at its saved step")
    gui.set_defaults(func=_cmd_gui)

    data = sub.add_parser("data", help="a trial's joint angles or marker positions: summary or CSV")
    data.add_argument("--session", required=True)
    data.add_argument("--trial", required=True, help="a trial number, or imported Pose2Sim data (e.g. i1)")
    data.add_argument("--markers", nargs="?", const="best", metavar="SOURCE",
                      help="marker positions instead of joint angles: 'smoothed + LSTM', 'smoothed' or 'raw' "
                           "(default: the best available)")
    data.add_argument("--columns", help="comma-separated columns, e.g. elbow_flex_r,arm_flex_r or 'RWrist Y'")
    data.add_argument("--csv", metavar="FILE", help="write the values to a CSV file instead of the summary")
    data.set_defaults(func=_cmd_data)

    def project_save_show(prsub) -> None:
        from mocapapp.core.project import OLD_STEPS, STEPS

        ps = prsub.add_parser("save", help="write a project file for a project folder")
        ps.add_argument("--session", required=True)
        ps.add_argument("--out", required=True, help="project file to write (.mocapproj is added if missing)")
        ps.add_argument("--step", choices=STEPS + tuple(OLD_STEPS), default="session",
                        help="section to open at (default session; 0.1.x step names are understood)")
        psh = prsub.add_parser("show", help="which project folder and step a project file points to")
        psh.add_argument("file")
        for p in (ps, psh):
            p.set_defaults(func=_cmd_project)

    from mocapapp.cli.projects import register

    register(sub, project_save_show)

    pdf = sub.add_parser("pdf", help="printable calibration board and consent form")
    psub = pdf.add_subparsers(dest="pdf_command", required=True)
    pb = psub.add_parser("board", help="calibration board PDF (print at 100 %%)")
    pb.add_argument("--out", required=True)
    pb.add_argument("--type", choices=["charuco", "chess"], default="charuco")
    pb.add_argument("--cols", type=int, default=9, help="squares across (default 9)")
    pb.add_argument("--rows", type=int, default=6, help="squares down (default 6)")
    pb.add_argument("--square-mm", type=float, default=25.0)
    pb.add_argument("--marker-bits", type=int, default=4, help=argparse.SUPPRESS)
    pc = psub.add_parser("consent", help="fillable consent form template")
    pc.add_argument("--out", required=True)
    pc.add_argument("--pseudonym", "--code", dest="code", help="pre-fill this pseudonym")
    pc.add_argument("--session", help="fill in the study details saved in this session folder")
    pc.add_argument("--all", action="store_true", help="one PDF with a form for every participant of --session")
    for p in (pb, pc):
        p.set_defaults(func=_cmd_pdf)

    sample = sub.add_parser("sample", help="create a ready-to-run session from the bundled sample data")
    sample.add_argument("--out", required=True)
    sample.set_defaults(func=_cmd_sample)

    session = sub.add_parser("session", help="create, rename and move sessions")
    ssub = session.add_subparsers(dest="session_command", required=True)
    new = ssub.add_parser("new", help="create a new session folder")
    new.add_argument("--study", default="", help="optional study label, A-Z/0-9, up to 8 characters")
    new.add_argument("--participants", "--trials", dest="participants", type=int, required=True,
                     help="number of participants")
    new.add_argument("--trials-per-participant", type=int, default=1,
                     help="trials recorded per participant (default 1); at most 10 trials in total")
    new.add_argument("--heights", help="participant heights in participant order, metres or cm, comma separated")
    new.add_argument("--cam", action="append", metavar="camNN=FOLDER", help="camera folder; repeat per camera")
    new.add_argument("--intrinsic", action="append", metavar="camNN=FILE", help="intrinsic video outside the folder")
    new.add_argument("--extrinsic", action="append", metavar="camNN=FILE", help="extrinsic video outside the folder")
    new.add_argument("--out", required=True, help="output root; the session folder is created inside it")
    new.set_defaults(func=_cmd_session_new)
    pn = ssub.add_parser("pseudonym", help="change a participant's pseudonym")
    pn.add_argument("--session", required=True)
    pn.add_argument("--participant", required=True, help="participant number, e.g. 2")
    group = pn.add_mutually_exclusive_group(required=True)
    group.add_argument("--set", metavar="PSEUDONYM", help="the new pseudonym (letters, digits, - or _)")
    group.add_argument("--random", action="store_true", help="a new random pseudonym")
    pn.add_argument("--confirm", action="store_true",
                    help="change it although a signed consent form or results already carry the old one")
    pn.set_defaults(func=_cmd_session_pseudonym)
    mv = ssub.add_parser("move", help="move a session folder into another output folder")
    mv.add_argument("--session", required=True)
    mv.add_argument("--to", required=True, help="the new output folder; the session folder moves into it")
    mv.add_argument("--dry-run", action="store_true", help="only check and show what would happen")
    mv.set_defaults(func=_cmd_session_move)
    si = ssub.add_parser("import", help="add or update participants from a CSV file (Pseudonym, Height, Weight ...)")
    si.add_argument("--session", required=True)
    si.add_argument("file", help="CSV file, first row = column names; consent is never imported")
    si.set_defaults(func=_cmd_session_import)
    sd = ssub.add_parser("details", help="which participant details are asked for every trial")
    sd.add_argument("--session", required=True)
    sd.add_argument("--enable", action="append", metavar="KEY", help="ask this detail (e.g. weight)")
    sd.add_argument("--disable", action="append", metavar="KEY", help="stop asking this detail")
    sd.add_argument("--add", action="append", metavar="SPEC",
                    help="a custom detail: 'Leg length:number:cm', 'Dominant leg:choice:left/right' or 'Notes:text'")
    sd.add_argument("--remove", action="append", metavar="KEY", help="remove a custom detail and its values")
    sd.set_defaults(func=_cmd_session_details)
    st = ssub.add_parser("trial-details", help="show or set a trial's participant details")
    st.add_argument("--session", required=True)
    st.add_argument("--trial", required=True)
    st.add_argument("--set", action="append", metavar="KEY=VALUE", help="e.g. height=1.78, weight=70, "
                    "handedness=left; empty value clears it")
    st.set_defaults(func=_cmd_session_trial_details)
    sa = ssub.add_parser("add-trial", help="another trial for a participant (details copied from their first)")
    sa.add_argument("--session", required=True)
    sa.add_argument("--participant", required=True, help="participant number, e.g. 2")
    sa.set_defaults(func=_cmd_session_add_trial)
    sr = ssub.add_parser("remove-trial", help="remove a trial that has no copied videos or results yet")
    sr.add_argument("--session", required=True)
    sr.add_argument("--trial", required=True)
    sr.set_defaults(func=_cmd_session_remove_trial)

    val = sub.add_parser("validate", help="check inputs and show the trial mapping")
    val.add_argument("--session", required=True)
    val.set_defaults(func=_cmd_validate)

    prep = sub.add_parser("prepare", help="convert/copy all videos into the session (needed before calibration)")
    prep.add_argument("--session", required=True)
    prep.add_argument("--dry-run", action="store_true", help="only show what would be copied or converted")
    prep.set_defaults(func=_cmd_assemble)

    scene = sub.add_parser("scene", help="reference points for camera-position calibration")
    scsub = scene.add_subparsers(dest="scene_command", required=True)
    sset = scsub.add_parser("set", help="set points (CSV label,x,y,z, or a Config.toml snippet in metres) and axes")
    sset.add_argument("--session", required=True)
    sset.add_argument("--csv")
    sset.add_argument("--unit", choices=["m", "cm", "in", "ft"],
                      help="unit of the CSV numbers (default: the unit set before, else metres)")
    sset.add_argument("--snippet", help="text file containing object_coords_3d = [[x,y,z], ...]")
    sset.add_argument("--origin", help="where the origin is, e.g. 'tape cross by the door'")
    sset.add_argument("--x-axis", help="what +X points toward, e.g. 'the window'")
    sset.add_argument("--y-note", help="optional: your own description of +Y")
    for name, helptext in (("show", "print axes and points"), ("check", "validate the points")):
        p = scsub.add_parser(name, help=helptext)
        p.add_argument("--session", required=True)
        if name == "show":
            p.add_argument("--format", choices=["toml", "csv"], default="toml")
    for p in scsub.choices.values():
        p.add_argument("--layout", help="the layout (default: the only one)")
        p.set_defaults(func=_cmd_scene)

    cal = sub.add_parser("calibrate", help="lens (intrinsic) and position (extrinsic) calibration")
    csub = cal.add_subparsers(dest="calib_command", required=True)
    ci = csub.add_parser("intrinsics", help="calibrate lenses from the intrinsic videos")
    ci.add_argument("--camera")
    ci.add_argument("--every", type=float, default=1.0, help="use one frame every N seconds (default 1)")
    ci.add_argument("--force", action="store_true", help="recompute even if a result exists")
    cf = csub.add_parser("frame", help="save a frame of the extrinsic video as PNG for clicking")
    cf.add_argument("--camera", required=True)
    cf.add_argument("--frame", type=int, default=0)
    ce = csub.add_parser("extrinsics", help="camera position from clicked points (CSV label,u,v)")
    ce.add_argument("--camera", required=True)
    ce.add_argument("--points", required=True)
    ce.add_argument("--frame", type=int, default=0)
    ce.add_argument("--override", action="store_true", help="accept an error above 2.5 cm (recorded in the session)")
    for p in (cf, ce):
        p.add_argument("--layout", help="the layout (default: the only one with this camera)")
    cp = csub.add_parser("position", help="only if a camera was moved between trials: another extrinsic video "
                                          "for the trials recorded after the move")
    cp.add_argument("--camera", required=True)
    cp.add_argument("--add", metavar="FILE", help="the extrinsic video recorded in the new position")
    cp.add_argument("--position", help="an existing position (2, 3, ...)")
    cp.add_argument("--trials", dest="position_trials",
                    help="comma list of the trials recorded in this position, e.g. 3,4")
    cp.add_argument("--remove", action="store_true", help="remove --position (its trials use the main one again)")
    cv = csub.add_parser("video", help="further intrinsic or extrinsic videos of a camera, each used by the trials "
                                       "you choose (the others use the camera's main video)")
    cv.add_argument("--camera", required=True)
    cv.add_argument("--role", choices=["intrinsic", "extrinsic"], required=True)
    cv.add_argument("--add", metavar="FILE", help="another calibration video for this camera")
    cv.add_argument("--key", help="an existing further video (2, 3, ...); '' is the main one")
    cv.add_argument("--trials", dest="video_trials", help="comma list of the trials that use it, e.g. 3,4")
    cv.add_argument("--remove", action="store_true", help="remove --key (its trials use the main video again)")
    cs = csub.add_parser("status", help="what is calibrated and what is missing")
    for p in (ci, cf, ce, cp, cv, cs):
        p.add_argument("--session", required=True)
        p.set_defaults(func=_cmd_calibrate)

    conf = sub.add_parser("confirm", help="pre-run confirmations")
    conf.add_argument("--session", required=True)
    conf.add_argument("--sync-cue", action="store_true", help="no longer needed (kept so old scripts still work)")
    conf.set_defaults(func=_cmd_confirm)

    cons = sub.add_parser("consent", help="record that signed consent was received for a trial's participant")
    cons.add_argument("--session", required=True)
    cons.add_argument("--trial", required=True)
    cons.add_argument("--attest", action="store_true", help="signed consent received for this trial's pseudonym")
    cons.add_argument("--raw-storage", choices=["yes", "no"], help="participant consented to keeping raw footage")
    cons.set_defaults(func=_cmd_consent)

    run = sub.add_parser("run", help="run Pose2Sim on every trial (resumes by default)")
    run.add_argument("--session", required=True)
    run.add_argument("--trial", action="append", help="only these trials, e.g. --trial 3 or --trial 3,4")
    run.add_argument("--restart", action="store_true", help="ignore finished stages and start over")
    run.add_argument("--accept-sync", action="store_true", help="continue even if synchronisation looks unreliable")
    run.add_argument("--fix-sync", action="store_true",
                     help="open the synchronisation player for each --trial, one after another, then run them")
    run.add_argument("--verbose", action="store_true", help="show Pose2Sim's own output")
    run.set_defaults(func=_cmd_run)

    qa = sub.add_parser("qa", help="quality report (HTML + JSON) and 3D previews")
    qa.add_argument("--session", required=True)
    qa.add_argument("--trial")
    qa.set_defaults(func=_cmd_qa)

    exp = sub.add_parser("export", help="copy selected results to export/ with README and manifest")
    exp.add_argument("--session", required=True)
    exp.add_argument("--trial")
    exp.add_argument("--select", help="comma list, e.g. config,trc.filt_lstm,c3d.filt_lstm,osim,mot,bvh "
                                      "(default: the ticked-by-default items)")
    exp.set_defaults(func=_cmd_export)

    dr = sub.add_parser("delete-raw", help="delete a trial's raw footage, overlay videos and 2D keypoints "
                                           "(dry run unless --yes)")
    dr.add_argument("--trial", required=True)
    dr.add_argument("--after-run", action="store_true",
                    help="the deletion chosen at setup: refuse unless results are complete and exported")
    dr.set_defaults(func=_cmd_delete_raw)
    ds = sub.add_parser("delete-session", help="delete all participant data: one trial (--trial) or the whole "
                                               "session (dry run unless --yes)")
    ds.add_argument("--trial", help="only this participant (withdrawal); omit to delete the whole session")
    ds.set_defaults(func=_cmd_delete_session)
    dt = sub.add_parser("delete-trial", help="remove trials with their videos, results and exports; the "
                                             "participants' other trials stay (dry run unless --yes)")
    dt.add_argument("--trial", required=True, help="a trial number, or several: 2,3,5")
    dt.set_defaults(func=_cmd_delete_trial)
    for p in (dr, ds, dt):
        p.add_argument("--session", required=True)
        p.add_argument("--include-originals", action="store_true",
                       help="also delete the original recordings in the camera folders")
        p.add_argument("--yes", action="store_true", help="really delete (otherwise only list what would go)")
        p.add_argument("--confirm", help="the pseudonym (or session folder name) when asked to type it")

    rem = sub.add_parser("reminders", help="list sessions whose raw footage is still stored")
    rem.add_argument("--root", required=True, help="output folder holding sessions, or one session folder")
    rem.set_defaults(func=_cmd_reminders)

    mp = sub.add_parser("map", help="set the trial mapping by hand")
    mp.add_argument("--session", required=True)
    mp.add_argument("--set", action="append", required=True, metavar="camNN:TRIAL=FILE")
    mp.set_defaults(func=_cmd_map)

    pick = sub.add_parser("pick", help="choose a calibration video from any folder")
    pick.add_argument("--session", required=True)
    pick.add_argument("--camera", required=True)
    pick.add_argument("--role", choices=["intrinsic", "extrinsic"], required=True)
    pick.add_argument("--file", required=True)
    pick.add_argument("--layout", help="for an extrinsic video: the layout (default: the only one with this camera)")
    pick.set_defaults(func=_cmd_pick)

    asm = sub.add_parser("assemble", help="convert videos and build one Pose2Sim project per trial")
    asm.add_argument("--session", required=True)
    asm.add_argument("--dry-run", action="store_true", help="only show what would be copied or converted")
    asm.set_defaults(func=_cmd_assemble)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "trials", None) is not None and not 1 <= args.trials <= 10:
        raise SystemExit("--trials must be between 1 and 10.")
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
