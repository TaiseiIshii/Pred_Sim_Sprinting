"""Recalculate phase-specific hamstring mechanics in 15 archived N=100 solutions."""
import argparse
import csv
import hashlib
import io
import json
import re
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
from scipy.io import loadmat

from verify_primary_results import (
    BODY_WEIGHT_N, COMMIT, DATA, MUSCLES, ROOT, archived_blob, rows, verify_close,
)

AUDIT = "Results/Independent_Audit_20260819"
RESULTS = "Pred_Sim_Sprinting/Results"
MODEL = "Pred_Sim_Sprinting/OpenSimModel/Scaled_FullBody_HamnerModel_Muscle_withContact.osim"
FIG_DATA = ROOT / "build/candidates/figure-data"
JOURNAL = ROOT / "reference"
FOUR_LEFT = np.arange(6, 10)
BOTH_SIDES = np.r_[FOUR_LEFT, FOUR_LEFT + 46]
BASELINE, CANDIDATE = "w0000_F", "w0100_B"


def archive_csv(name):
    return list(csv.DictReader(archived_blob(name).decode("utf-8-sig").splitlines()))


def write_csv(path, records):
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=records[0].keys())
        writer.writeheader()
        writer.writerows(records)


def muscle_parameters():
    model = archived_blob(MODEL).decode("utf-8")
    parameters = []
    for muscle in MUSCLES:
        # Legacy force names elsewhere in this OpenSim XML contain invalid XML tags.
        segment = re.search(f'<Thelen2003Muscle name="{muscle}_r">.*?</Thelen2003Muscle>',
                            model, flags=re.S)
        element = ET.fromstring(segment.group())
        parameters.append((2 * float(element.findtext("max_isometric_force")),
                           float(element.findtext("pennation_angle_at_optimal"))))
    return np.tile(parameters, (2, 1)).T[:, :, None]


def step_timing(out, expected_mesh, *, allow_delayed_threshold=False):
    """Validate consecutive physical Radau nodes and identify the initial stance."""
    t = out.timeNodes - out.timeNodes[0]
    n = int(out.options.N)
    if n != expected_mesh or out.stats.return_status != "Solve_Succeeded" or np.any(np.diff(t) <= 0):
        raise ValueError("Unexpected mesh, termination or physical time grid")
    columns = np.r_[0, np.arange(4 * n).reshape(n, 4)[:, 1:].ravel()]
    np.testing.assert_allclose(out.timeGrid[columns], out.timeNodes, atol=1e-12, rtol=0)
    np.testing.assert_allclose(t[-1], out.optVars_nsc.totalTime, atol=1e-12, rtol=0)
    vertical = out.GRFs.R[:, 1]
    in_contact = vertical > 0.05 * BODY_WEIGHT_N
    active = np.flatnonzero(in_contact)
    if not active.size or in_contact.all() or out.GRFs.L[0, 1] > .05 * BODY_WEIGHT_N:
        raise ValueError("No unique initial right-foot contact interval")
    if in_contact[0]:
        contact = t[np.flatnonzero(~in_contact)[0] - 1]
    elif allow_delayed_threshold and active[-1] < t.size-1 and np.all(np.diff(active) == 1):
        contact = t[active[-1]]
    else:
        raise ValueError("No unique initial right-foot contact interval")
    return t, columns, contact


def verified_trajectory(out, fmax, alpha_opt, *, expected_mesh=100, allow_delayed_threshold=False):
    mv = out.muscleValues
    t, columns, contact = step_timing(out, expected_mesh, allow_delayed_threshold=allow_delayed_threshold)
    n = int(out.options.N)
    vertical = out.GRFs.R[:, 1]
    h = BOTH_SIDES
    tendon = mv.FT[h]
    damped_force = mv.Fce[h]
    passive = mv.Fpass[h]
    velocity = mv.vMtilde[h] * mv.vMax[h]
    damping = 0.01 * fmax * mv.vMtilde[h]  # solver's linear fiber damping term, N
    active = fmax * out.optVars_nsc.act[h][:, columns] * mv.Fiso[h] * mv.FMvtilde[h]
    cosine = np.sqrt(1 - (np.sin(alpha_opt) / mv.lMtilde[h]) ** 2)
    hill_residual = ((damped_force + passive) * cosine - tendon) / fmax
    np.testing.assert_allclose(active + damping, damped_force, rtol=0, atol=1e-8)
    np.testing.assert_allclose(out.optVars_nsc.FTtilde[h][:, columns] * fmax,
                               tendon, rtol=0, atol=1e-7)
    np.testing.assert_allclose(passive, mv.Fpetilde[h] * fmax, rtol=0, atol=1e-8)
    np.testing.assert_allclose(hill_residual, mv.Hilldiff[h], atol=1e-10, rtol=0)
    np.testing.assert_allclose(hill_residual, 0, atol=1e-5, rtol=0)
    np.testing.assert_array_less(-1e-7, active)
    correlations = [np.corrcoef(np.gradient(length, t), v)[0, 1]
                    for length, v in zip(mv.lM[h], velocity)]
    if not np.isfinite(correlations).all() or min(correlations) < 0.9:
        raise ValueError("Fiber velocity needs review against the within-step length derivatives")
    stance = t <= contact
    qa = dict(mesh_intervals=n, physical_nodes_per_step=len(t), contact_s=contact,
              contact_threshold_n=0.05 * BODY_WEIGHT_N, initial_vertical_grf_n=vertical[0],
              peak_vertical_grf_bw=np.max(vertical[stance])/BODY_WEIGHT_N,
              stance_mean_vertical_grf_bw=np.trapezoid(vertical[stance], t[stance])/(contact*BODY_WEIGHT_N),
              step_s=t[-1], min_fiber_velocity_vs_length_derivative_r=min(correlations),
              max_abs_normalized_hill_residual=np.abs(hill_residual).max(),
              max_abs_active_plus_damping_residual_n=np.abs(active + damping - damped_force).max(),
              max_abs_tendon_state_residual_n=np.abs(
                  out.optVars_nsc.FTtilde[h][:, columns] * fmax - tendon).max())
    series = dict(length=mv.lMtilde[h], mtu=mv.lMTk_lr[h], v=velocity, ft=tendon,
                  fa=active, fp=passive, fpe=mv.Fpetilde[h], ce=damped_force)
    # Right reference limb: the saved right step followed by the symmetry-mapped left.
    # Keep both one-sided values at the join. Its zero duration contributes no work.
    stride = {key: np.concatenate([value[4:], value[:4]], axis=1)
              for key, value in series.items()}
    return np.r_[t, t + t[-1]], contact, stride, qa


def windows(end, contact):
    return dict(stride=(0, end), early_stance_50=(0, 0.5 * contact),
                **{f"swing_{pct}": (end - (pct / 100) * (end - contact), end)
                   for pct in (20, 25, 30)})


def phase_work(t, power, start, end):
    """Trapezoids of sampled power at native times, interpolated at phase boundaries."""
    interior = (t > start) & (t < end)
    window_t = np.r_[start, t[interior], end]
    window_p = np.r_[np.interp(start, t, power), power[interior], np.interp(end, t, power)]
    return np.trapezoid(window_p, window_t)


def work_with_velocity_crossings(t, f, v, start, end):
    """Exact positive-lengthening work for piecewise-linear force and velocity."""
    dt = np.diff(t)
    use = (dt > 0) & (t[1:] > start) & (t[:-1] < end)
    left, dt = t[:-1][use], dt[use]
    f0, df = f[:-1][use], np.diff(f)[use]
    v0, dv = v[:-1][use], np.diff(v)[use]
    lower = np.maximum(0., (start-left)/dt)
    upper = np.minimum(1., (end-left)/dt)
    crossing = np.divide(-v0, dv, out=np.zeros_like(v0), where=dv != 0)
    lower = np.where(dv > 0, np.maximum(lower, crossing), lower)
    upper = np.where(dv < 0, np.minimum(upper, crossing), upper)
    length = np.maximum(0., upper-lower)
    length[(dv == 0) & (v0 <= 0)] = 0.
    good = length > 0
    def power(frac):
        return (f0[good] + df[good]*frac) * (v0[good] + dv[good]*frac)
    a, b = lower[good], upper[good]
    # The product of linear interpolants is quadratic within the positive segment.
    return np.sum(dt[good]*length[good]*(power(a)+4*power((a+b)/2)+power(b))/6)


def phase_metrics(t, series, start, end):
    positions = np.flatnonzero((t >= start) & (t <= end))
    i_length = positions[np.argmax(series["length"][positions])]
    i_force = positions[np.argmax(series["ft"][positions])]
    v_pos = np.maximum(series["v"], 0)
    power = series["fa"] * v_pos
    work = phase_work(t, power, start, end)
    crossing_work = work_with_velocity_crossings(t, series["fa"], series["v"], start, end)
    return dict(start_s=start, end_s=end, samples=len(positions),
                peak_fiber_length=series["length"][i_length],
                peak_tendon_force_n=series["ft"][i_force],
                tendon_force_at_peak_length_n=series["ft"][i_length],
                active_force_at_peak_length_n=series["fa"][i_length],
                fiber_velocity_at_peak_length_mps=series["v"][i_length],
                peak_active_fiber_force_n=series["fa"][positions].max(),
                peak_passive_fiber_force_n=series["fp"][positions].max(),
                peak_fiber_lengthening_velocity_mps=v_pos[positions].max(),
                peak_active_absorbed_power_w=power[positions].max(),
                fiber_length_peak_pct_stride=100*t[i_length]/t[-1],
                tendon_force_peak_pct_stride=100*t[i_force]/t[-1],
                force_peak_minus_length_peak_ms=1000*(t[i_force] - t[i_length]),
                active_absorbed_work_j=work,
                active_work_interpolated_force_velocity_j=crossing_work,
                work_discretization_difference_j=crossing_work - work,
                damping_absorbed_during_lengthening_j=phase_work(
                    t, (series["ce"] - series["fa"]) * v_pos, start, end),
                passive_absorbed_during_lengthening_j=phase_work(
                    t, series["fp"] * v_pos, start, end))


def match_study1_audit(t, series, contact, audit):
    # Reproduce exactly the original stored-node window, CE definition (includes
    # damping) and positive-product sign rule. These differ from the new active work.
    start = windows(t[-1], contact)["swing_25"][0]
    mask = t >= start
    audit_power = np.maximum(series["ce"] * series["v"], 0)
    checks = [
        ("peak_active_force_N", series["ce"].max(), 1),
        ("peak_passive_force_N", series["fp"].max(), 1),
        ("peak_tendon_force_N", series["ft"].max(), 1),
        ("peak_Fpetilde", series["fpe"].max(), 4),
        ("peak_leng_vel_mps", np.maximum(series["v"], 0).max(), 4),
        ("peak_act_ecc_power_W", audit_power.max(), 1),
        ("neg_fiber_work_J", np.trapezoid(audit_power, t), 4),
        ("TS_neg_fiber_work_J", np.trapezoid(audit_power[mask], t[mask]), 4),
        ("peak_MTU_len_m", series["mtu"].max(), 5),
        ("MTU_excursion_m", np.ptp(series["mtu"]), 5),
    ]
    for key, value, precision in checks:
        verify_close(value, audit[key], precision)
    return len(checks)


def analyze():
    primary = rows(DATA / "raw_mat_recalculated_primary_N100.csv")
    secondary = {(r["offset"], r["muscle"]): r for r in
                 archive_csv(f"{AUDIT}/raw_mat_recalculated_secondary_N100.csv")}
    checkpoints = rows(DATA / "pareto_checkpoint_audit.csv")
    study1 = {r["offset"]: r["source_file"] for r in primary}
    files = [(1, tag, filename, "", "") for tag, filename in study1.items()]
    files.extend((2, r["tag"], r["out_file"], r["weight"], r["init_method"]) for r in checkpoints)
    if len(files) != 15 or len({x[2] for x in files}) != 15:
        raise ValueError("Expected eight distinct Study 1 and seven distinct Study 2 MATs")
    hashes = {r["file"]: r["sha256"] for r in archive_csv(f"{AUDIT}/sha256_manifest.csv")}
    parameters = muscle_parameters()
    metrics, checks, waves = [], [], []
    for study, tag, filename, weight, initialization in files:
        raw = archived_blob(f"{RESULTS}/{filename}")
        digest = hashlib.sha256(raw).hexdigest()
        if digest != hashes[filename]:
            raise ValueError(f"Hash mismatch for {filename}")
        out = loadmat(io.BytesIO(raw), squeeze_me=True, struct_as_record=False)["optimumOutput"]
        t, contact, stride, qa = verified_trajectory(out, *parameters)
        common = dict(study=study, tag=tag, weight=weight, init_method=initialization,
                      source_commit=COMMIT, source_file=filename, source_sha256=digest)
        audit_count = 0
        for i, muscle in enumerate(MUSCLES):
            s = {key: value[i] for key, value in stride.items()}
            if study == 1:
                audit_count += match_study1_audit(t, s, contact, secondary[tag, muscle])
            for name, (start, end) in windows(t[-1], contact).items():
                metrics.append(dict(**common, muscle=muscle, window=name, speed_mps=out.ave_speed,
                                    anterior_tilt_deg=-np.rad2deg(out.optVars_nsc.q[0, 0]),
                                    **phase_metrics(t, s, start, end)))
            if tag in (BASELINE, CANDIDATE) and i < 3:
                for k in np.flatnonzero(t >= contact):
                    waves.append(dict(**common, muscle=muscle, time_s=t[k],
                                      pct_stride=100*t[k]/t[-1], pct_swing=100*(t[k]-contact)/(t[-1]-contact),
                                      tendon_force_n=s["ft"][k], fiber_velocity_mps=s["v"][k],
                                      active_fiber_force_n=s["fa"][k], fiber_length=s["length"][k]))
        checks.append(dict(**common, **qa, study1_secondary_quantities_matched=audit_count))
    if sum(r["study1_secondary_quantities_matched"] for r in checks) != 320:
        raise ValueError("Incomplete Study 1 secondary replication")
    return metrics, checks, waves
