"""Recalculate Study 2 contrasts from the pinned archive and local fixed-speed MATs."""
import argparse
import copy
import csv
import hashlib
import io
import re
import tempfile
from pathlib import Path
from xml.etree import ElementTree

import numpy as np
from scipy.io import loadmat

from analyze_muscle_mechanics import MODEL, archive_csv, phase_work, step_timing, windows
from verify_primary_results import BIARTICULAR, COMMIT, ROOT, archived_blob, rows
from verify_speed_matched import objective_components


OUT = ROOT / "data/thesis-reanalysis"
INDICES = [6, 7, 8, 52, 53, 54]  # left then right SM, ST, BFlh


def model_parameters():
    source = archived_blob(MODEL).decode("utf-8")
    values = []
    for name in BIARTICULAR:
        muscle = re.search(f'<Thelen2003Muscle name="{name}_r">.*?</Thelen2003Muscle>', source, re.S)
        element = ElementTree.fromstring(muscle[0])
        values.append([2 * float(element.findtext("max_isometric_force")),
                       float(element.findtext("tendon_slack_length")),
                       float(element.findtext("optimal_fiber_length"))])
    return np.tile(values, (2, 1)).T[:, :, None]


def stride_outputs(out, case, parameters):
    step, columns, toe_off = step_timing(out, case["mesh"])
    mv = out.muscleValues
    fmax, slack, optimal_length = parameters
    if case["variant"] == "weak":
        fmax = 0.8 * fmax
    if case["variant"] == "short":
        optimal_length = 0.8 * optimal_length
    fiber_length = mv.lMtilde[INDICES]
    np.testing.assert_allclose(fiber_length * optimal_length, mv.lM[INDICES], atol=1e-12, rtol=0)
    velocity = mv.vMtilde[INDICES] * mv.vMax[INDICES]
    force = fmax * out.optVars_nsc.act[INDICES][:, columns] * mv.Fiso[INDICES] * mv.FMvtilde[INDICES]
    tendon = mv.FT[INDICES]
    np.testing.assert_allclose(force + 0.01 * fmax * mv.vMtilde[INDICES], mv.Fce[INDICES], atol=1e-8, rtol=0)
    np.testing.assert_allclose(fmax * out.optVars_nsc.FTtilde[INDICES][:, columns], tendon, atol=1e-7, rtol=0)
    # Keep the projection signed, as in the solver's force-equilibrium equation.
    cosine = (mv.lMTk_lr[INDICES] - slack * mv.lTtildek[INDICES]) / mv.lM[INDICES]
    residual = ((mv.Fce[INDICES] + mv.Fpass[INDICES]) * cosine - tendon) / fmax
    np.testing.assert_allclose(residual, mv.Hilldiff[INDICES], atol=1e-10, rtol=0)
    np.testing.assert_allclose(residual, 0, atol=1e-5, rtol=0)
    def mirror(values):
        return np.concatenate([values[3:], values[:3]], axis=1)

    q = out.optVars_nsc.q[:, columns]
    np.testing.assert_allclose(q[[0, 6, 9], 0], q[[0, 13, 16], -1], atol=1e-5, rtol=0)
    pose = np.rad2deg(np.column_stack([q[[0, 6, 9]], q[[0, 13, 16]]]))
    pose[0] *= -1  # anterior pelvic tilt positive; knee retains signed OpenSim coordinate
    time = np.r_[step, step + step[-1]]
    return time, toe_off, pose, [mirror(x) for x in (fiber_length, tendon, force, velocity)]


def measure(case, parameters):
    raw = (archived_blob("Pred_Sim_Sprinting/Results/" + case["source"]) if case["stage"] == "archive"
           else (ROOT / case["source"]).read_bytes())
    if hashlib.sha256(raw).hexdigest() != case["sha256"]:
        raise ValueError(f"MAT digest mismatch for {case['source']}")
    out = loadmat(io.BytesIO(raw), squeeze_me=True, struct_as_record=False)["optimumOutput"]
    if case["stage"] != "archive":
        stats = out.stats
        np.testing.assert_allclose(float(case["max_constraint_violation"]), stats.max_constraint_violation)
        accepted = (stats.return_status == "Solve_Succeeded" and abs(stats.speed_equality_residual_mps) <= 1e-6
                    and max(stats.max_constraint_violation, stats.max_bound_violation,
                            np.atleast_1d(stats.iterations.inf_pr)[-1]) <= 1e-5)
        if accepted != (case["status"] == "Solve_Succeeded"):
            raise ValueError(f"Fixed-speed eligibility differs from the stored audit for {case['case']}")
    if case["status"] != "Solve_Succeeded":
        return [], None
    # The unweighted morphology controls predate the thirteenth objective coefficient.
    if len(out.objFunWeights) == 12:
        if case["case"] not in ("HamFascicle_m20", "HamStrength_m20"):
            raise ValueError("Unexpected objective without a fiber-length term")
        out = copy.copy(out)
        out.objFunWeights = np.r_[out.objFunWeights, 0.]
    np.testing.assert_allclose(out.objFunWeights[12], case["weight"], atol=1e-12, rtol=0)
    cost = objective_components(out)
    t, contact, pose, (length, tension, force, velocity) = stride_outputs(out, case, parameters)
    q = out.optVars_nsc.q
    duration = float(out.optVars_nsc.totalTime)
    speed = (q[3, -1] - q[3, 0]) / duration
    np.testing.assert_allclose(speed, out.ave_speed, atol=1e-10, rtol=0)
    case.update(speed_mps=speed, mean_ts_peak_length=0., **cost, step_time_s=duration,
                anterior_tilt_at_td_deg=pose[0, 0], hip_flexion_at_td_deg=pose[1, 0],
                knee_coordinate_at_td_deg=pose[2, 0])
    phases = windows(t[-1], contact)
    detailed, events = [], {}
    for window, (start, end) in phases.items():
        selection = np.flatnonzero((t >= start) & (t <= end))
        for i, muscle in enumerate(BIARTICULAR):
            peak_node = selection[np.argmax(length[i, selection])]
            positive_velocity = np.maximum(velocity[i], 0)
            work = phase_work(t, force[i] * positive_velocity, start, end)
            distance = phase_work(t, positive_velocity, start, end)
            detailed.append(dict(case=case["case"], muscle=muscle, window=window,
                                 peak_length=length[i, peak_node], peak_tendon_force_n=tension[i, selection].max(),
                                 active_absorbed_work_j=work, cumulative_lengthening_mm=1000 * distance,
                                 lengthening_weighted_active_force_n=work/distance if distance > 0 else ""))
            if window == "swing_25":
                case["mean_ts_peak_length"] += length[i, peak_node] / len(BIARTICULAR)
                events[muscle] = peak_node
    if case["stage"] == "archive":
        return detailed, None
    # Check coordinate names and time mapping against the accompanying exported motion.
    motion, = (ROOT / case["source"]).parent.glob("*coords*.mot")
    lines = motion.read_text(encoding="ascii").splitlines()
    header = lines.index("endheader") + 1
    names = [x.split("/")[-2] if "/" in x else x for x in lines[header].split()]
    cols = [names.index(name) for name in ("pelvis_tilt", "hip_flexion_r", "knee_angle_r", "hip_flexion_l", "knee_angle_l")]
    samples = np.loadtxt(lines[header+1:])
    np.testing.assert_allclose(samples[:, 0], out.timeGrid, atol=6e-9, rtol=0)
    np.testing.assert_allclose(samples[:, cols], np.rad2deg(q[[0, 6, 9, 13, 16]].T), atol=2e-7, rtol=0)
    return detailed, (t / t[-1], pose, length, events)


def references(cases):
    for row in cases:
        if row["stage"] == "archive":
            group = [r for r in cases if r["stage"] == "archive" and r["mesh"] == row["mesh"]
                     and r["variant"] == row["variant"]]
        else:
            group = [r for r in cases if r["stage"] == "primary" and r["seed"] == row["seed"]]
        base, = (r for r in group if r["weight"] == 0 and r["status"] == "Solve_Succeeded")
        row["reference"] = base["case"]
        if row["status"] != "Solve_Succeeded":
            continue
        for field in ["speed_mps", "mean_ts_peak_length", "bilateral_length_cost_integral_s"]:
            row[field + "_change_pct"] = 100 * (row[field] / base[field] - 1)
        if row["stage"] == "archive":
            row["individual_screen"] = int(abs(row["speed_mps_change_pct"]) <= .5 and row["mean_ts_peak_length_change_pct"] <= -3.)


def paired_pose(cases, traces):
    result = []
    for pair in cases:
        if pair["stage"] == "archive" or pair["status"] != "Solve_Succeeded" or not pair["weight"]:
            continue
        names = [pair["reference"], pair["case"]]
        for origin in names:
            phases, _, _, events = traces[origin]
            for i, muscle in enumerate(BIARTICULAR):
                node = events[muscle]
                for name in names:
                    phase, pose, length, _ = traces[name]
                    np.testing.assert_allclose(phase[node], phases[node], atol=1e-12, rtol=0)
                    result.append(dict(pair=pair["case"], peak_phase_from=origin, muscle=muscle, case=name,
                                       stride_pct=100*phase[node], normalized_fiber_length=length[i, node],
                                       anterior_pelvic_tilt_deg=pose[0, node], hip_flexion_deg=pose[1, node],
                                       knee_coordinate_deg=pose[2, node]))
    return result
