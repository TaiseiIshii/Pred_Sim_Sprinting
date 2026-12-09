"""Check the published primary summaries against hash-identified simulation outputs."""
import csv
import hashlib
import io
import json
import subprocess
from pathlib import Path

import numpy as np
from scipy.io import loadmat

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/imported/pred_sim_sprinting"
REPO = ROOT
COMMIT = json.loads((DATA / "provenance.json").read_text(encoding="utf-8"))["commit"]
MUSCLES = ("semimem", "semiten", "bifemlh", "bifemsh")
BIARTICULAR = MUSCLES[:3]
# The pinned OpenSim model's three right-muscle maxima, doubled by the solver.
MAX_ISOMETRIC_FORCE_N = 2 * np.array([1288.0, 410.0, 896.0])
BODY_WEIGHT_N = 72.17 * 9.80665


def rows(path):
    with path.open(encoding="utf-8") as stream:
        return list(csv.DictReader(stream))


def archived_blob(relative_path):
    return (REPO / relative_path).read_bytes()


def verify_close(actual, expected, digits):
    np.testing.assert_allclose(actual, float(expected), rtol=0, atol=0.50001 * 10**-digits)


def study2_solution(out, row, source_hash, window, length_peaks):
    """Use the same limb, time window and saved collocation points for both outcomes."""
    variables = out.optVars_nsc
    q = variables.q
    step_duration = float(variables.totalTime)
    displacement = float(q[3, -1] - q[3, 0])
    motion_name = row["out_file"].replace("_data_", "_coords_").replace(".mat", ".mot")
    # The two output writers timestamp their files separately in this archived run.
    if row["tag"] == "w0100_C":
        motion_name = motion_name.replace("07-39-58", "07-39-59")
    motion = archived_blob(f"Pred_Sim_Sprinting/Results/{motion_name}").decode("ascii").splitlines()
    header = motion.index("endheader") + 1
    columns = dict(zip(motion[header].split(), map(float, motion[header + 1].split())))
    np.testing.assert_allclose(
        np.degrees(q[[0, 6], 0]),
        [columns["/jointset/ground_pelvis/pelvis_tilt/value"], columns["/jointset/hip_r/hip_flexion_r/value"]],
        atol=1e-7, rtol=0,
    )
    np.testing.assert_allclose(displacement / step_duration, out.ave_speed, atol=1e-9, rtol=0)
    np.testing.assert_allclose(out.objFunWeights[12], float(row["weight"]), atol=1e-12, rtol=0)

    # q and FTtilde include the start of every interval. The muscle series stores
    # the initial state once, followed by three Radau collocation points per interval.
    n = int(out.options.N)
    collocation_columns = np.arange(4 * n).reshape(n, 4)[:, 1:].ravel()
    columns = np.r_[0, collocation_columns]
    np.testing.assert_allclose(out.timeNodes, out.timeGrid[columns], atol=1e-12, rtol=0)
    abscissae = np.array([(4 - np.sqrt(6)) / 10, (4 + np.sqrt(6)) / 10, 1.0])
    expected_times = np.r_[0, ((np.arange(n)[:, None] + abscissae) / n).ravel()]
    np.testing.assert_allclose((out.timeNodes - out.timeNodes[0]) / step_duration,
                               expected_times, atol=1e-12, rtol=0)
    if out.GRFs.L[0, 1] >= 0.05 * BODY_WEIGHT_N:
        raise ValueError(f"Contralateral foot in contact at initial node of {row['tag']}")
    tendon = out.muscleValues.FT
    for side in (slice(52, 55), slice(6, 9)):
        independent_force = variables.FTtilde[side][:, columns] * MAX_ISOMETRIC_FORCE_N[:, None]
        np.testing.assert_allclose(tendon[side], independent_force, atol=1e-6, rtol=0)
    tendon_stride = np.concatenate((tendon[52:55], tendon[6:9]), axis=1)
    force_peaks = tendon_stride[:, window].max(axis=1)

    # objContribs.total contains the baseline terms. The solver objective also
    # includes the added length cost evaluated with Radau quadrature on both sides.
    weight = float(row["weight"])
    excess = out.muscleValues.lMtilde[[6, 7, 8, 52, 53, 54], 1:] - 1.0
    smooth_excess = (excess + np.hypot(excess, 0.001)) / 2
    quadrature = np.array([(16 - np.sqrt(6)) / 36, (16 + np.sqrt(6)) / 36, 1 / 9])
    cost = (smooth_excess.reshape(6, n, 3) ** 2 * quadrature).sum() * step_duration / n
    np.testing.assert_allclose(out.stats.iterations.obj[-1] - out.objContribs.total,
                               10000 * weight * cost, atol=1e-7, rtol=0)

    solution = dict(tag=row["tag"], weight=row["weight"], init_method=row["init_method"],
                    solver_status=out.stats.return_status, source_file=row["out_file"],
                    source_sha256=source_hash, speed_mps=out.ave_speed,
                    anterior_tilt_deg=-np.degrees(q[0, 0]), hip_flexion_r_deg=np.degrees(q[6, 0]),
                    step_duration_s=step_duration, pelvis_displacement_m=displacement,
                    mean_ts_peak_length=np.mean(length_peaks))
    for muscle, length, force in zip(BIARTICULAR, length_peaks, force_peaks):
        solution[f"{muscle}_ts_peak_length"] = length
        solution[f"{muscle}_ts_peak_tendon_force_n"] = force
    return solution


def solution_tables(solutions):
    solutions = sorted(solutions, key=lambda row: row["tag"])
    baseline = next(row for row in solutions if row["tag"] == "w0000_F")
    percent_columns = {"speed_change_pct": "speed_mps",
                       "mean_ts_peak_length_change_pct": "mean_ts_peak_length"}
    for muscle in BIARTICULAR:
        percent_columns[f"{muscle}_ts_peak_length_change_pct"] = f"{muscle}_ts_peak_length"
        percent_columns[f"{muscle}_ts_peak_tendon_force_change_pct"] = f"{muscle}_ts_peak_tendon_force_n"
    for row in solutions:
        for delta, metric in percent_columns.items():
            row[delta] = 100 * (row[metric] / baseline[metric] - 1)
        for angle in ("anterior_tilt", "hip_flexion_r"):
            row[f"{angle}_change_deg"] = row[f"{angle}_deg"] - baseline[f"{angle}_deg"]
    legacy = []
    for row in solutions:
        entry = {key: row[key] for key in ("tag", "weight", "source_sha256", "speed_mps")}
        entry.update({muscle: row[f"{muscle}_ts_peak_length"] for muscle in BIARTICULAR})
        legacy.append(entry)
    return {"study2-solution-metrics.csv": solutions, "study2-muscle-peaks.csv": legacy}


def write_solutions(solutions):
    for filename, data in solution_tables(solutions).items():
        with (ROOT / "reference" / filename).open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=data[0].keys())
            writer.writeheader()
            writer.writerows(data)


def verify_archive():
    metadata = json.loads((DATA / "provenance.json").read_text(encoding="utf-8"))
    for item in metadata["files"]:
        path = DATA / item["local_file"]
        if hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() != item["sha256"]:
            raise ValueError(f"Imported table differs from provenance: {path.name}")
    manifest = archived_blob("Results/Independent_Audit_20260819/sha256_manifest.csv")
    hashes = {row["file"]: row["sha256"] for row in csv.DictReader(manifest.decode("utf-8").splitlines())}
    study1 = rows(DATA / "raw_mat_recalculated_primary_N100.csv")
    study2 = rows(DATA / "pareto_checkpoint_audit.csv")
    checkpoint_file = archived_blob("Results/HamPareto_N100/checkpoint.csv")
    checkpoints = list(csv.DictReader(checkpoint_file.decode("utf-8").splitlines()))
    path_fields = ("tag", "condition", "out_file", "init_method", "ws_file")
    study2_paths = {tuple(row[key] for key in path_fields) for row in study2}
    checkpoint_paths = {tuple(row[key] for key in path_fields) for row in checkpoints}
    if len(study2) != 7 or len({row["out_file"] for row in study2}) != 7:
        raise ValueError("Expected seven distinct Study 2 output files")
    if (len(checkpoints) != 7 or len({row["tag"] for row in study2}) != 7
            or study2_paths != checkpoint_paths):
        raise ValueError("Study 2 conditions or initializations differ from the source checkpoint")
    if any(row["solver_status"] != "Solve_Succeeded" for row in checkpoints):
        raise ValueError("Unexpected termination in the Study 2 source checkpoint")
    solutions = []
    for filename in sorted({r["source_file"] for r in study1} | {r["out_file"] for r in study2}):
        raw = archived_blob(f"Pred_Sim_Sprinting/Results/{filename}")
        if hashlib.sha256(raw).hexdigest() != hashes[filename]:
            raise ValueError(f"Hash mismatch for {filename}")
        out = loadmat(io.BytesIO(raw), squeeze_me=True, struct_as_record=False)["optimumOutput"]
        if out.options.N != 100 or out.stats.return_status != "Solve_Succeeded":
            raise ValueError(f"Unexpected mesh or termination for {filename}")
        tilt = np.degrees(out.optVars_nsc.q[0, 0])
        lengths = out.muscleValues.lMtilde
        if out.optVars_nsc.q.shape[0] != 37 or lengths.shape[0] != 92:
            raise ValueError(f"Unexpected model dimensions for {filename}")
        stride = np.concatenate((lengths[52:56], lengths[6:10]), axis=1)
        step_time = out.timeNodes - out.timeNodes[0]
        times = np.concatenate((step_time, step_time + step_time[-1]))
        grf = out.GRFs.R
        if grf.shape[0] != step_time.size:
            grf = grf.T
        # The simulation exports world x/y/z, with vertical force in column y.
        stance = grf[:, 1] > 0.05 * BODY_WEIGHT_N
        if not stance[0] or stance.all():
            raise ValueError(f"Cannot identify initial contact interval for {filename}")
        contact = step_time[np.flatnonzero(~stance)[0] - 1]
        window = times >= times[-1] - 0.25 * (times[-1] - contact)
        peaks = stride[:, window].max(axis=1)
        for row in (r for r in study1 if r["source_file"] == filename):
            i = MUSCLES.index(row["muscle"])
            verify_close(stride[i].max(), row["peak_lMtilde"], 5)
            verify_close(peaks[i], row["TS_peak_lMtilde"], 5)
            verify_close(100 * times[stride[i].argmax()] / times[-1], row["tPeak_pct_stride"], 2)
            verify_close(out.ave_speed, row["speed_mps"], 6)
            verify_close(-tilt, row["anterior_tilt_deg"], 3)
        for row in (r for r in study2 if r["out_file"] == filename):
            verify_close(peaks[:3].mean(), row["surrogate_TSpeaklM"], 5)
            verify_close(out.ave_speed, row["recomputed_speed"], 6)
            verify_close(tilt, row["recomputed_tilt"], 4)
            solutions.append(study2_solution(out, row, hashes[filename], window, peaks[:3]))
        print("Verified", filename, flush=True)

    for summary in rows(DATA / "regression_summary_N100.csv"):
        subset = [row for row in study1 if row["muscle"] == summary["muscle"]]
        angles = [float(row["anterior_tilt_deg"]) for row in subset]
        peaks = [float(row["peak_lMtilde"]) for row in subset]
        slope, _ = np.polyfit(angles, peaks, 1)
        verify_close(slope, summary["slope_per_deg_anterior"], 6)
    baseline = next(row for row in study2 if row["tag"] == "w0000_F")
    for row in study2:
        for source, delta in [("recomputed_speed", "dSpeed_pct"), ("surrogate_TSpeaklM", "dSurro_pct")]:
            change = 100 * (float(row[source]) / float(baseline[source]) - 1)
            verify_close(change, row[delta], 4)
    print("Verified four tilt slopes and all baseline-relative changes.")
    return solutions


def main():
    solutions = verify_archive()
    write_solutions(solutions)
    print(f"Verified {len(solutions)} Study 2 solutions, their tendon forces and quadrature costs.")


if __name__ == "__main__":
    main()
