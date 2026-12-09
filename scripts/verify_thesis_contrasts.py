"""Print and check the two university tables of descriptive within-model contrasts."""

import argparse
import hashlib
import io
import re
import subprocess
from pathlib import Path

import numpy as np
from scipy.io import loadmat

from analyze_muscle_mechanics import phase_work, work_with_velocity_crossings
from verify_primary_results import BIARTICULAR, COMMIT, MUSCLES, ROOT, rows


MUSCLE_LABELS = ("SM", "ST", "BFlh", "BFsh")


def study1_table(archive):
    """Fit the eight unrounded full-stride peaks taken directly from the pinned MATs."""
    records = rows(ROOT / "reference/muscle-mechanics.csv")
    files = {row["tag"]: (row["source_file"], row["source_sha256"]) for row in records
             if row["study"] == "1" and row["muscle"] == MUSCLES[0] and row["window"] == "swing_25"}
    if set(files) != {"p6", "p4", "p2", "p0", "m2", "m4", "m6", "m8"}:
        raise ValueError("Expected the eight prescribed pelvic-tilt conditions at 100 intervals")
    angles, peaks = [], []
    for filename, expected_sha in files.values():
        data = (archive / "Pred_Sim_Sprinting/Results" / filename).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected_sha:
            raise ValueError(f"Unexpected trajectory digest for {filename}")
        out = loadmat(io.BytesIO(data), squeeze_me=True, struct_as_record=False)["optimumOutput"]
        if out.options.N != 100 or out.stats.return_status != "Solve_Succeeded":
            raise ValueError(f"Unexpected mesh or solver status in {filename}")
        angles.append(-np.degrees(out.optVars_nsc.q[0, 0]))
        lengths = out.muscleValues.lMtilde
        peaks.append(np.concatenate((lengths[52:56], lengths[6:10]), axis=1).max(axis=1))

    x = np.asarray(angles)
    result = []
    for label, y in zip(MUSCLE_LABELS, np.asarray(peaks).T, strict=True):
        slope, intercept = np.polyfit(x, y, 1)
        residual = y - (intercept + slope * x)
        r_squared = 1.0 - np.sum(residual**2) / np.sum((y - np.mean(y))**2)
        omit_one = [np.polyfit(np.delete(x, i), np.delete(y, i), 1)[0] for i in range(len(x))]
        result.append([label, f"{slope:.6f}", f"{r_squared:.4f}", f"{min(omit_one):.6f}",
                       f"{max(omit_one):.6f}"])
    return result


def fixed_speed_table(fixed=None, waves=None):
    """Verify the printed primary pair against the native-time waveform export."""
    if fixed is None:
        fixed = rows(ROOT / "reference/speed-matched-solutions.csv")
    valid = {(row["seed"], float(row["weight"])): row for row in fixed if row["status"] == "Solve_Succeeded"}
    if len(fixed) != 4 or set(valid) != {("w0000_F", 0.0), ("w0000_F", 0.1), ("w0100_B", 0.0)}:
        raise ValueError("The primary fixed-speed eligibility or denominator has changed")
    if waves is None:
        waves = rows(ROOT / "reference/speed-matched-waveforms.csv")
    result = []
    st_comparison = []
    for muscle, label in zip(BIARTICULAR, MUSCLE_LABELS[:3], strict=True):
        cells = [label]
        for weight in (0.0, 0.1):
            primary = valid["w0000_F", weight]
            nodes = sorted((r for r in waves if r["muscle"] == muscle and r["seed"] == "w0000_F"
                            and float(r["weight"]) == weight), key=lambda r: int(r["stride_node"]))
            def series(field):
                return np.array([float(r[field]) for r in nodes])

            time = series("stride_time_s")
            start, end = float(nodes[0]["terminal_swing_start_s"]), float(nodes[0]["terminal_swing_end_s"])
            mask = (time >= start) & (time <= end)
            np.testing.assert_array_equal(mask, series("in_terminal_swing").astype(bool))
            velocity = series("fiber_lengthening_velocity_mps")
            positive_velocity = np.maximum(velocity, 0)
            power = series("active_fiber_force_n") * positive_velocity
            work = phase_work(time, power, start, end)
            measured = [series("normalized_fiber_length")[mask].max(), series("tendon_force_n")[mask].max(), work]
            if muscle == "semiten":
                distance = phase_work(time, positive_velocity, start, end)
                linear_distance = work_with_velocity_crossings(time, np.ones_like(time), velocity, start, end)
                st_comparison.append((1000 * distance, work / distance, 1000 * linear_distance))
            expected = [float(primary[f"{muscle}_ts_{field}"])
                        for field in ("peak_length", "peak_force_n", "active_absorbed_work_j")]
            np.testing.assert_allclose(measured, expected, atol=1e-8, rtol=0)
            cells.extend([f"{measured[0]:.4f}", f"{measured[1]:.1f}", f"{measured[2]:.2f}"])
        result.append(cells)
    return result, st_comparison
