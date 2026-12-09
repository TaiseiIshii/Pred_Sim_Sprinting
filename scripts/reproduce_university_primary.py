"""Reproduce the university thesis from archived trajectories and the four deposited fixed-speed MATs."""
import argparse
import csv
import hashlib
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from scipy.io import loadmat

from analyze_muscle_mechanics import analyze, muscle_parameters, windows
from analyze_thesis_tradeoff import measure, model_parameters, paired_pose, references, stride_outputs
from run_speed_matched import JOBS
from verify_archived_solver_log import verified_records
from verify_primary_results import BIARTICULAR, COMMIT, REPO, ROOT, rows, solution_tables, verify_archive
from verify_speed_matched import length_integrals_by_side_and_muscle, read_job_output
from verify_thesis_contrasts import MUSCLE_LABELS, fixed_speed_table, study1_table


PACKAGE = ROOT / "data/university-primary"
FIXED = PACKAGE / "fixed-speed"


def check_deposit():
    manifest = json.loads((PACKAGE / "manifest.json").read_text(encoding="utf-8"))
    if manifest["archive_commit"] != COMMIT:
        raise ValueError("Fixed-speed deposit and simulation archive identify different revisions")
    expected = manifest["fixed_speed_files_sha256"]
    for name, digest in expected.items():
        path = FIXED / name
        data = path.read_bytes()
        if path.suffix != ".mat":
            data = data.replace(b"\r\n", b"\n")
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Deposit checksum differs: {name}")
    if {p.relative_to(FIXED).as_posix() for p in FIXED.rglob("*") if p.is_file()} != set(expected):
        raise ValueError("The fixed-speed package does not match its manifest")


def compare_values(measured, deposited):
    """Check fresh computations against comparable, nonempty cells in the archived exports."""
    if len(measured) != len(deposited):
        raise ValueError("Different number of records in recomputed and deposited data")
    for actual, expected in zip(measured, deposited, strict=True):
        for key, value in actual.items():
            if key not in expected:
                raise ValueError(f"Missing deposited field: {key}")
            original = expected[key]
            try:
                number, reference = float(value), float(original)
            except (TypeError, ValueError):
                if str(value) != original:
                    raise ValueError(f"Different {key}: {value} / {original}")
            else:
                np.testing.assert_allclose(number, reference, rtol=1e-8, atol=1e-9, err_msg=key)


def check_log(path, record):
    log = path.read_text(encoding="ascii")
    numbers = re.search(r"^Constraint violation\.+:\s+(\S+)\s+(\S+)", log, re.M)
    iteration = re.search(r"^Number of Iterations\.+:\s+(\d+)", log, re.M)
    if not numbers or not iteration or int(iteration[1]) != record["iterations"]:
        raise ValueError(f"Missing or inconsistent solver summary in {path.name}")
    np.testing.assert_allclose([float(numbers[1]), float(numbers[2])],
                               [record["final_inf_pr"], record["max_constraint_violation"]],
                               rtol=1e-9, atol=1e-14)
    if f"[speed match] returned {record['solver_status']} ;" not in log:
        raise ValueError(f"Solver return status differs in {path.name}")


def matched_sensitivities(archives, fixed_records):
    parameters = model_parameters()
    cases, traces, events, penalty, net_fiber, windows_by_case = [], {}, {}, {}, {}, []
    for record in fixed_records:
        weight, seed = record["weight"], record["seed"]
        path = FIXED / record["result_file"]
        case = dict(stage="primary", mesh=100, variant="nominal", seed=seed,
                    case=f"primary_{seed}_w{weight:.2f}", weight=weight, status=record["status"],
                    source=path.relative_to(ROOT).as_posix(), sha256=record["result_sha256"],
                    max_constraint_violation=record["max_constraint_violation"])
        cases.append(case)
        detail, trace = measure(case, parameters)
        windows_by_case.extend(detail)
        if trace is None:
            continue
        traces[case["case"]] = trace
        if seed != "w0000_F":
            continue
        raw = loadmat(path, squeeze_me=True, struct_as_record=False)["optimumOutput"]
        t, toe_off, pose, (fiber, _, _, _) = stride_outputs(raw, case, parameters)
        # Follow the symmetric preceding step for negative offsets, the current step for positive offsets.
        offsets = np.arange(-2, 3) / 240
        event_times = np.where(offsets < 0, t[-1] + offsets, offsets)
        events[weight] = np.array([np.interp(event_times, t, angle) for angle in pose[:2]])
        penalty[weight] = length_integrals_by_side_and_muscle(raw).sum(axis=0)
        swing = np.flatnonzero((t > toe_off) & (t < t[-1]))
        max_knee_flexion = t[swing[np.argmin(pose[2, swing])]]
        terminal, _ = windows(t[-1], toe_off)["swing_25"]
        bflh_mm = 1000 * parameters[2, 2, 0] * fiber[2]
        net_fiber[weight] = bflh_mm[-1] - np.interp([max_knee_flexion, terminal], t, bflh_mm)
    references(cases)
    peak_poses = paired_pose(cases, traces)
    if len(peak_poses) != 12 or len(events) != 2 or len(windows_by_case) != 45:
        raise ValueError("Unexpected primary paired or accepted window count")
    expected_poses = rows(ROOT / "data/thesis-reanalysis/study2-fixed-peak-posture.csv")
    compare_values(peak_poses, [r for r in expected_poses if r["pair"].startswith("primary_")])
    differences = events[.10][:, :, None] - events[0][:, None, :]
    change = penalty[.10] - penalty[0]
    st_fraction = 100 * change[1] / change.sum()
    forward = sorted((r for r in archives if r["tag"].endswith("_F")), key=lambda r: float(r["weight"]))
    score = np.diff([r["speed_change_pct"] for r in forward]) / np.diff(
        [r["mean_ts_peak_length_change_pct"] for r in forward])
    np.testing.assert_allclose(score, [.04, .10, .15], atol=.005, rtol=0)
    np.testing.assert_allclose(st_fraction, 80.75, atol=.005, rtol=0)
    np.testing.assert_allclose(net_fiber[0], [39.39, -5.03], atol=.005, rtol=0)
    np.testing.assert_allclose(net_fiber[.10], [37.30, -1.92], atol=.005, rtol=0)
    extrema = [(x.min(), x.max()) for x in differences]
    np.testing.assert_allclose(extrema, [[-6.24, -.98], [-12.03, 3.05]], atol=.005, rtol=0)
    summary = dict(forward_series_speed_loss_per_length_point=score.tolist(),
                   st_share_whole_step_integral_decrease_pct=st_fraction,
                   bflh_net_fiber_mm_knee_peak_to_td_and_final_quarter={str(w): x.tolist() for w, x in net_fiber.items()},
                   matched_frame_difference_deg=dict(zip(("pelvic_tilt", "right_hip"), extrema, strict=True)))
    return windows_by_case, peak_poses, summary


def reproduce():
    check_deposit()
    archived = solution_tables(verify_archive())["study2-solution-metrics.csv"]
    compare_values(archived, rows(ROOT / "reference/study2-solution-metrics.csv"))
    solver = verified_records()
    compare_values(solver, rows(ROOT / "reference/study2-solver-residuals.csv"))
    muscles, checks, _ = analyze()
    compare_values(muscles, rows(ROOT / "reference/muscle-mechanics.csv"))
    slopes = study1_table(REPO)
    if slopes != list(csv.reader((ROOT / "reference/S5.csv").read_text().splitlines())):
        raise ValueError("Recomputed S5 differs from the numeric reference")
    reference = {r["tag"]: r for r in archived}
    fixed, waves = [], []
    params = muscle_parameters()
    for weight, seed in JOBS:
        folder = FIXED / f"w{weight}_from_{seed}"
        inputs = json.loads((folder / "input.json").read_text(encoding="utf-8"))
        if inputs["source_sha256"] != reference[seed]["source_sha256"] or inputs["seed"] != seed:
            raise ValueError(f"Unexpected initialization for {folder.name}")
        np.testing.assert_allclose(inputs["target_speed_mps"], reference["w0100_B"]["speed_mps"], atol=1e-12, rtol=0)
        record, native = read_job_output(folder, FIXED, params)
        check_log(folder / "solver-summary.txt", record)
        fixed.append(record)
        waves.extend(native)
    zero = {r["seed"]: r for r in fixed if r["weight"] == 0 and r["status"] == "Solve_Succeeded"}
    for record in fixed:
        if record["status"] == "Solve_Succeeded":
            base = zero[record["seed"]]["mean_ts_peak_length"]
            record["within_seed_change_mean_peak_pct"] = 100 * (record["mean_ts_peak_length"] / base - 1)
    compare_values(fixed, rows(ROOT / "reference/speed-matched-solutions.csv"))
    compare_values(waves, rows(ROOT / "reference/speed-matched-waveforms.csv"))
    matched, st = fixed_speed_table(fixed, waves)
    if matched != list(csv.reader((ROOT / "reference/S6.csv").read_text().splitlines())):
        raise ValueError("Recomputed S6 differs from the numeric reference")
    details, poses, summary = matched_sensitivities(archived, fixed)
    summary["st_distance_mm_and_mean_active_force_n"] = [r[:2] for r in st]
    pair = next(r for r in fixed if r["weight"] == .10 and r["status"] == "Solve_Succeeded")
    summary["paired_fixed_mean_peak_length_change_pct"] = pair["within_seed_change_mean_peak_pct"]
    summary["paired_fixed_speed_mps"] = pair["speed_mps"]
    summary["free_speed_weighted_motions_meeting_both_cutoffs"] = sum(
        1 for r in archived if float(r["weight"]) > 0 and abs(r["speed_change_pct"]) <= .5
        and r["mean_ts_peak_length_change_pct"] <= -3)
    scope = {key: len(value) for key, value in (("archived_trajectories", checks), ("fixed_attempts", fixed),
                                                ("accepted_fixed_trajectories", {r["tag"] for r in waves}))}
    summary.update(scope)
    slope_fields = ["muscle", "slope_per_deg", "r_squared", "leave_one_out_min", "leave_one_out_max"]
    fixed_fields = ["muscle", "length_0", "force_n_0", "work_j_0", "length_010", "force_n_010", "work_j_010"]
    tables = {"study1-slopes": [dict(zip(slope_fields, r, strict=True)) for r in slopes],
              "free-speed": archived, "free-speed-solver": solver, "archived-muscle-windows": muscles,
              "fixed-attempts": fixed, "fixed-waveforms": waves, "fixed-muscle-windows": details,
              "fixed-peak-posture": poses, "fixed-muscles": [dict(zip(fixed_fields, r, strict=True)) for r in matched]}
    return tables, summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Write the reconstructed CSVs and JSON summary here")
    args = parser.parse_args()
    tables, summary = reproduce()
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=args.output) as staging:
            destination = Path(staging)
            for name, records in tables.items():
                with (destination / (name + ".csv")).open("w", encoding="utf-8", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=dict.fromkeys(k for r in records for k in r))
                    writer.writeheader()
                    writer.writerows(records)
            (destination / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8",
                                                      newline="\n")
            for path in destination.iterdir():
                path.replace(args.output / path.name)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
