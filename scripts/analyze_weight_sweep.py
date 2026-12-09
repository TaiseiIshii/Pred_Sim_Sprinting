"""Verify the free-speed Study 2 weight sweep and apply the frozen mesh-selection rules."""
import argparse
import json
from pathlib import Path
import tempfile

import numpy as np
from scipy.io import loadmat

from analyze_muscle_mechanics import muscle_parameters, phase_metrics, step_timing, verified_trajectory, windows
from run_speed_matched import MAIN, ROOT, SOURCE_SHA, digest
from run_weight_sweep import SEEDS, WEIGHTS as WEIGHT_TOKENS, job_name
from verify_archived_solver_log import unique
from verify_primary_results import BIARTICULAR, rows
from verify_speed_matched import objective_components, write_csv


WEIGHTS = tuple(i / 1000 for i in WEIGHT_TOKENS)
PRIMARY_JOBS = [(w, s) for w in WEIGHTS for s in SEEDS]
MESH_JOB_FIELDS = ("weight", "seed", "result_file", "result_sha256")
OUTCOME_FIELDS = (
    "speed_mps", "mean_ts_peak_length", "speed_change_pct", "length_change_pct",
    "anterior_tilt_deg", "hip_flexion_r_deg", "step_duration_s", "step_displacement_m",
    "toe_off_s", "window_start_s", "window_end_s",
    *(f"{muscle}_ts_{measure}" for muscle in BIARTICULAR
      for measure in ("peak_fiber_length", "peak_tendon_force_n", "tendon_force_at_peak_length_n",
                      "active_absorbed_work_j")),
)
ATTEMPT_FIELDS = (
    "mesh", "weight", "seed", "job", "attempt_role", "state", "accepted", "candidate", "reason",
    "secondary_reason", "solver_status", "iterations", "solver_wall_minutes", "wall_seconds",
    "max_constraint_violation", "max_bound_violation", "final_inf_pr", "objective_abs_error",
    "objective", "reconstructed_objective", "weighted_length_cost", "bilateral_length_cost_integral_s",
    *OUTCOME_FIELDS, "source_mat", "source_sha256", "baseline_sha256", "result_file", "result_sha256",
)


def tag(weight, seed):
    return job_name(round(1000 * weight), seed)


def mechanics(out, mesh, parameters):
    t, toe_off, stride, quality = verified_trajectory(out, *parameters, expected_mesh=mesh)
    start, end = windows(t[-1], toe_off)["swing_25"]
    result = dict(toe_off_s=toe_off, window_start_s=start, window_end_s=end,
                  max_abs_normalized_hill_residual=quality["max_abs_normalized_hill_residual"])
    for i, muscle in enumerate(BIARTICULAR):
        metrics = phase_metrics(t, {k: v[i] for k, v in stride.items()}, start, end)
        for key in ("peak_fiber_length", "peak_tendon_force_n", "tendon_force_at_peak_length_n",
                    "active_absorbed_work_j"):
            result[f"{muscle}_ts_{key}"] = float(metrics[key])
    result["mean_ts_peak_length"] = float(np.mean(
        [result[f"{m}_ts_peak_fiber_length"] for m in BIARTICULAR]))
    if not np.isfinite(list(result.values())).all():
        raise ValueError("Nonfinite terminal-swing measurement")
    return result


def peak_lengths(out, mesh):
    t, _, toe_off = step_timing(out, mesh)
    times = np.r_[t, t + t[-1]]
    start, end = windows(times[-1], toe_off)["swing_25"]
    lengths = out.muscleValues.lMtilde
    right = np.concatenate((lengths[52:55], lengths[6:9]), axis=1)
    peaks = right[:, (times >= start) & (times <= end)].max(axis=1)
    if not np.isfinite(peaks).all() or min(peaks) <= 0:
        raise ValueError("Invalid normalized peak fiber lengths")
    return {**{f"{m}_ts_peak_fiber_length": float(p) for m, p in zip(BIARTICULAR, peaks)},
            "mean_ts_peak_length": float(peaks.mean()), "toe_off_s": toe_off,
            "window_start_s": start, "window_end_s": end}


def verify_log(record, path):
    log = path.read_text(encoding="ascii", errors="replace")
    reported, constraint, bound = unique(
        r"^\[weight sweep\]\s+(\S+)\s+;\s+max constraint (\S+)\s+;\s+max bound (\S+)\s*$", log)
    if record["solver_status"] != reported:
        raise ValueError("Solver status differs between MAT and transcript")
    np.testing.assert_allclose([record["max_constraint_violation"], record["max_bound_violation"]],
                               [float(constraint), float(bound)], rtol=6e-11, atol=1e-15)
    iters = int(unique(r"^Number of Iterations\.+:\s+(\d+)\s*$", log))
    if iters != record["iterations"]:
        raise ValueError("Iteration count differs between MAT and transcript")
    scaled, unscaled = map(float, unique(r"^Constraint violation\.+:\s+(\S+)\s+(\S+)\s*$", log))
    record.update(log_exit=unique(r"^EXIT:\s+([^\r\n]+)", log),
                  log_scaled_constraint_violation=scaled, log_unscaled_constraint_violation=unscaled)
    if reported == "Solve_Succeeded":
        if record["log_exit"] != "Optimal Solution Found.":
            raise ValueError("IPOPT exit differs from the stored success status")
        np.testing.assert_allclose(record["final_inf_pr"], scaled, rtol=1e-10, atol=1e-15)


def verify_refinement(out, coarse_mat):
    coarse = loadmat(coarse_mat, squeeze_me=True, struct_as_record=False,
                     variable_names=["optimumOutput"])["optimumOutput"]
    if int(out.options.weight_sweep_reference_mesh) != int(coarse.options.N) or int(coarse.options.N) != 100:
        raise ValueError("Missing N100 reference-mesh identity in the fine solve")
    if set(out.scaling._fieldnames) != set(coarse.scaling._fieldnames):
        raise ValueError("Unexpected change to the stored physical scaling")
    for k in coarse.scaling._fieldnames:
        np.testing.assert_array_equal(getattr(out.scaling, k), getattr(coarse.scaling, k))
    slope, intercept = coarse.scaling.totalTime
    time_bounds = (np.array([-1, 1]) - intercept) / slope
    np.testing.assert_allclose(out.options.weight_sweep_time_bounds_s, time_bounds, atol=1e-13, rtol=0)
    for name in ("q", "qdot", "uAcc"):
        bounds = getattr(out.options.weight_sweep_physical_bounds, name)
        if (bounds.lower.shape != (37,) or bounds.upper.shape != (37,) or
                not np.isfinite([bounds.lower, bounds.upper]).all() or np.any(bounds.lower > bounds.upper)):
            raise ValueError(f"Invalid saved physical bounds for {name}")
    return dict(reference_mesh=100, time_lower_bound_s=float(time_bounds[0]),
                time_upper_bound_s=float(time_bounds[1]))


def inspect_result(record, mat, mesh, weight, parameters, coarse_mat=None):
    out = loadmat(mat, squeeze_me=True, struct_as_record=False, variable_names=["optimumOutput"])["optimumOutput"]
    if int(out.options.N) != mesh or hasattr(out.options, "speed_match_target_mps"):
        raise ValueError("Expected the assigned mesh and a free-speed trajectory")
    np.testing.assert_allclose(out.objFunWeights[12], weight, atol=1e-15, rtol=0)
    if mesh == 150:
        record.update(verify_refinement(out, coarse_mat))
    stats = out.stats
    np.testing.assert_allclose(stats.sweep_constr_viol_tol, 1e-6, rtol=0, atol=0)
    record.update(solver_status=str(stats.return_status), iterations=int(stats.iter_count),
                  solver_wall_minutes=float(stats.t_wall_total) / 60,
                  casadi_t_proc_minutes=float(stats.t_proc_total) / 60)
    for key in ("max_constraint_violation", "max_bound_violation"):
        record[key] = float(getattr(stats, key))
    record["final_inf_pr"] = float(np.atleast_1d(stats.iterations.inf_pr)[-1])
    verify_log(record, mat.parent / "solver-summary.txt")
    if record["solver_status"] != "Solve_Succeeded":
        record["reason"] = record["solver_status"]
        return
    objectives = objective_components(out, verify=False)
    reconstructed = float(out.objContribs.total) + objectives["weighted_length_cost"]
    record.update(objectives, reconstructed_objective=reconstructed,
                  objective_abs_error=abs(reconstructed - objectives["objective"]))
    limits = dict(max_constraint_violation=1e-5, max_bound_violation=1e-5, final_inf_pr=1e-5,
                  objective_abs_error=1e-7)
    failed = [k for k, limit in limits.items()
              if not np.isfinite(record[k]) or not 0 <= record[k] <= limit]
    if failed:
        record["reason"] = "exceeds numerical acceptance limit: " + ", ".join(failed)
        return
    record.update(accepted=1, reason="")
    q = out.optVars_nsc.q
    duration = float(out.optVars_nsc.totalTime)
    displacement = float(q[3, -1] - q[3, 0])
    speed = displacement / duration
    if not np.isfinite(speed) or speed <= 0:
        raise ValueError("Invalid mean speed")
    np.testing.assert_allclose(speed, float(out.ave_speed), atol=1e-10, rtol=0)
    record.update(peak_lengths(out, mesh), step_duration_s=duration,
                  step_displacement_m=displacement, speed_mps=speed,
                  anterior_tilt_deg=float(-np.rad2deg(q[0, 0])),
                  hip_flexion_r_deg=float(np.rad2deg(q[6, 0])))
    try:
        secondary = mechanics(out, mesh, parameters)
        np.testing.assert_allclose(secondary["mean_ts_peak_length"], record["mean_ts_peak_length"],
                                   rtol=0, atol=1e-14)
    except (ValueError, KeyError, AssertionError, FloatingPointError, IndexError, AttributeError) as exc:
        record["secondary_reason"] = " ".join(str(exc).split())
    else:
        record.update(secondary)


def match_baselines(records):
    """Apply the gate only to feasible same-mesh, same-initialization pairs."""
    bases = {(r["mesh"], r["seed"]): r for r in records if r["weight"] == 0 and r["accepted"] == 1
             and "mean_ts_peak_length" in r}
    for row in records:
        base = bases.get((row["mesh"], row["seed"]))
        if row["accepted"] != 1 or "mean_ts_peak_length" not in row or base is None:
            continue
        row["baseline_sha256"] = base["result_sha256"]
        row["speed_change_pct"] = 100 * (row["speed_mps"] / base["speed_mps"] - 1)
        row["length_change_pct"] = 100 * (row["mean_ts_peak_length"] / base["mean_ts_peak_length"] - 1)
        row["candidate"] = int(abs(row["speed_change_pct"]) <= 0.5 and row["length_change_pct"] <= -3)
