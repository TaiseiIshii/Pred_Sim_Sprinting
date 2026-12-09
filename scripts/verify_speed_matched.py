"""Verify the four archived-speed reoptimizations and export their matched contrasts."""

import argparse
import csv
import json
from pathlib import Path
import re
import subprocess
import sys
import time

import numpy as np
from scipy.io import loadmat

from run_speed_matched import JOBS, ROOT, digest
from analyze_muscle_mechanics import muscle_parameters, phase_metrics, verified_trajectory, windows
from verify_primary_results import BIARTICULAR


WAVE_FIELDS = (
    "tag", "weight", "seed", "muscle", "stride_node", "source_leg",
    "stride_time_s", "toe_off_s", "terminal_swing_start_s", "terminal_swing_end_s",
    "in_terminal_swing", "normalized_fiber_length", "tendon_force_n",
    "active_fiber_force_n", "fiber_lengthening_velocity_mps",
)


def terminal_swing_mechanics(o, parameters, identity):
    t, contact, stride, _ = verified_trajectory(o, *parameters)
    start, end = windows(t[-1], contact)["swing_25"]
    measures = {}
    length_peaks = []
    waveforms = []
    for index, muscle in enumerate(BIARTICULAR):
        series = {key: values[index] for key, values in stride.items()}
        values = phase_metrics(t, series, start, end)
        length_peaks.append(values["peak_fiber_length"])
        measures[muscle+"_ts_peak_length"] = values["peak_fiber_length"]
        measures[muscle+"_ts_peak_force_n"] = values["peak_tendon_force_n"]
        measures[muscle+"_ts_active_absorbed_work_j"] = values["active_absorbed_work_j"]
        for node, seconds in enumerate(t):
            waveforms.append(dict(
                **identity, muscle=muscle, stride_node=node,
                source_leg="right" if node < len(o.timeNodes) else "symmetry-mapped left",
                stride_time_s=seconds, toe_off_s=contact, terminal_swing_start_s=start,
                terminal_swing_end_s=end, in_terminal_swing=int(start <= seconds <= end),
                normalized_fiber_length=series["length"][node], tendon_force_n=series["ft"][node],
                active_fiber_force_n=series["fa"][node], fiber_lengthening_velocity_mps=series["v"][node],
            ))
    measures["mean_ts_peak_length"] = float(np.mean(length_peaks))
    return measures, waveforms


def length_integrals_by_side_and_muscle(o):
    """One step, in seconds; left and right rows, SM, ST and BFlh columns."""
    n = int(o.options.N)
    duration = float(o.optVars_nsc.totalTime)
    excess = o.muscleValues.lMtilde[[6, 7, 8, 52, 53, 54], 1:] - 1.0
    positive = (excess + np.hypot(excess, 0.001)) / 2
    radau = np.array([(16-np.sqrt(6))/36, (16+np.sqrt(6))/36, 1/9])
    return (positive.reshape(2, 3, n, 3)**2 * radau).sum(axis=(2, 3)) * duration / n


def objective_components(o, *, verify=True):
    n = int(o.options.N)
    duration = float(o.optVars_nsc.totalTime)
    excess = o.muscleValues.lMtilde[[6, 7, 8, 52, 53, 54], 1:] - 1.0
    positive = (excess + np.hypot(excess, 0.001)) / 2
    radau = np.array([(16-np.sqrt(6))/36, (16+np.sqrt(6))/36, 1/9])
    # Preserve the original reduction order used for the December sweep tables.
    integral = float((positive.reshape(6, n, 3)**2 * radau).sum() * duration / n)
    penalty = 10000 * float(o.objFunWeights[12]) * integral
    regularization = float(o.objContribs.total + o.objFunWeights[11] * o.ave_speed)
    saved = float(np.atleast_1d(o.stats.iterations.obj)[-1])
    if verify:
        np.testing.assert_allclose(saved, float(o.objContribs.total) + penalty, atol=1e-7, rtol=0)
    return dict(objective=saved, regularization_cost=regularization,
                bilateral_length_cost_integral_s=integral, weighted_length_cost=penalty)


def get_metrics(solution, inputs, output_root, parameters):
    o = loadmat(solution, squeeze_me=True, struct_as_record=False)["optimumOutput"]
    q, duration = o.optVars_nsc.q, float(o.optVars_nsc.totalTime)
    n = int(o.options.N)
    if n != 100 or len(o.lam_g_opt) != 203574 or len(o.lam_x_opt) != 179901:
        raise ValueError(f"Unexpected NLP size at {solution}")
    target = float(o.options.speed_match_target_mps)
    np.testing.assert_allclose(target, inputs["target_speed_mps"], atol=1e-14, rtol=0)
    np.testing.assert_allclose(o.objFunWeights[12], inputs["weight"], atol=1e-15, rtol=0)
    displacement = float(q[3,-1]-q[3,0])
    speed = displacement / duration
    np.testing.assert_allclose(speed, float(o.ave_speed), atol=1e-12, rtol=0)
    np.testing.assert_allclose(speed-target, o.stats.speed_equality_residual_mps, atol=1e-10, rtol=0)
    status = str(o.stats.return_status)
    row = dict(weight=inputs["weight"], seed=inputs["seed"], status=status, solver_status=status,
               speed_target_mps=target, speed_residual_mps=speed-target,
               max_constraint_violation=float(o.stats.max_constraint_violation),
               max_bound_violation=float(o.stats.max_bound_violation),
               final_inf_pr=float(np.atleast_1d(o.stats.iterations.inf_pr)[-1]),
               iterations=int(o.stats.iter_count), seed_sha256=inputs["source_sha256"],
               result_file=solution.relative_to(output_root).as_posix(),
               result_sha256=digest(solution))
    if status != "Solve_Succeeded":
        row["acceptance_reason"] = "IPOPT did not return strict convergence"
        return row, []
    limits = {"speed_residual_mps":1e-6, "max_constraint_violation":1e-5,
              "max_bound_violation":1e-5, "final_inf_pr":1e-5}
    failed = [key for key, limit in limits.items()
              if not np.isfinite(row[key]) or abs(row[key]) > limit]
    if failed:
        row["status"] = "Failed_Feasibility_Check"
        row["acceptance_reason"] = ", ".join(failed)
        return row, []
    identity = dict(tag=solution.parent.parent.name, weight=row["weight"], seed=row["seed"])
    try:
        objective = objective_components(o)
        mechanics, waveforms = terminal_swing_mechanics(o, parameters, identity)
    except (ValueError, AssertionError, FloatingPointError) as error:
        row["status"] = "Failed_Trajectory_Check"
        row["acceptance_reason"] = " ".join(str(error).split())
        return row, []
    row.update(speed_mps=speed, step_displacement_m=displacement, step_duration_s=duration,
               anterior_tilt_deg=float(-np.rad2deg(q[0,0])),
               hip_flexion_r_deg=float(np.rad2deg(q[6,0])),
               **objective, **mechanics)
    return row, waveforms


def progress(folder):
    done = folder / "exit.json"
    if done.exists():
        return {"state":"ended", "returncode":json.loads(done.read_text())["returncode"]}
    log = folder / "solver.log"
    if not log.exists():
        return {"state":"preparing" if folder.exists() else "queued"}
    contents = log.read_text(encoding="ascii",errors="replace")
    points = re.findall(r"^\s*(\d+)\s+([-+\d.eE]+)\s+([-+\d.eE]+)\s+([-+\d.eE]+)\s+",contents,re.M)
    if not points:
        return {"state":"starting MATLAB or building NLP"}
    iteration, _, primal, dual = points[-1]
    return {"state":"IPOPT running", "iteration":iteration,
            "iteration_inf_pr":primal, "iteration_inf_du":dual}


def write_csv(path, rows, fields=None):
    if fields is None:
        fields = dict.fromkeys(k for row in rows for k in row)
    path.parent.mkdir(parents=True,exist_ok=True)
    temp = path.with_suffix(".tmp")
    with temp.open("w",encoding="utf-8",newline="") as f:
        writer = csv.DictWriter(f,fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    temp.replace(path)


def read_job_output(folder, output_root, parameters):
    inputs = json.loads((folder/"input.json").read_text(encoding="utf-8"))
    exit_code = json.loads((folder/"exit.json").read_text(encoding="utf-8"))["returncode"]
    files = list((folder/"Results").glob("pred_sprinting_data_*.mat"))
    if not files:
        record = dict(weight=inputs["weight"], seed=inputs["seed"], status="No_Solution_File",
                      solver_status="", acceptance_reason="MATLAB produced no trajectory file",
                      matlab_exit_code=exit_code, speed_target_mps=inputs["target_speed_mps"],
                      seed_sha256=inputs["source_sha256"])
        return record, []
    if len(files) > 1:
        raise SystemExit(f"Expected one MAT in {folder.name}, found {len(files)}")
    record, waves = get_metrics(files[0], inputs, output_root, parameters)
    record["matlab_exit_code"] = exit_code
    return record, waves
