"""Evaluate post hoc IPOPT tolerance reruns separately from the four original attempts."""

import hashlib
import argparse
import csv
import json
from pathlib import Path
import subprocess
import sys
import time

from run_speed_matched import JOBS, MAIN, ROOT, digest, matched_source
from verify_speed_matched import WAVE_FIELDS, muscle_parameters, read_job_output, write_csv


def job_name(row):
    return f"w{round(1000 * float(row['weight'])):04d}_from_{row['seed']}"


def verify_inputs(primary_dir, refined_dir):
    first = json.loads((primary_dir/"input.json").read_text(encoding="utf-8"))
    second = json.loads((refined_dir/"input.json").read_text(encoding="utf-8"))
    for key in ("weight", "seed", "source_sha256", "target_source", "target_speed_mps",
                "solver_sha256_lf"):
        if first[key] != second[key]:
            raise ValueError(f"Different {key} for {primary_dir.name}")
    if second["ipopt_constr_viol_tol"] != 1e-6:
        raise ValueError("Unexpected refinement tolerance")
    original = (ROOT / "Pred_Sim_Sprinting" / MAIN).read_text(encoding="utf-8")
    for inputs, refined in [(first, False), (second, True)]:
        driver = matched_source(original, refinement=refined).replace("\n", "\r\n").encode()
        if hashlib.sha256(driver).hexdigest() != inputs["modified_solver_sha256"]:
            raise ValueError("The reconstructed Windows MATLAB driver differs from the stored run")



def build_summary(args, rows, eligible):
    results, waveforms = [], []
    params = muscle_parameters()
    for primary in eligible:
        name = job_name(primary)
        folder = args.output / name
        verify_inputs(args.primary_dir/name, folder)
        if digest(args.primary_dir/primary["result_file"]) != primary["result_sha256"]:
            raise ValueError("Original result identity has changed")
        record, waves = read_job_output(folder, args.output, params)
        for k in ("status", "solver_status", "max_constraint_violation", "result_file", "result_sha256"):
            record["primary_"+k] = primary[k]
        record["ipopt_constr_viol_tol"] = 1e-6
        baseline = next(r for r in rows if r["seed"] == primary["seed"] and float(r["weight"]) == 0)
        record["reference_weight_zero_status"] = baseline["status"]
        record["reference_weight_zero_result_file"] = baseline.get("result_file", "")
        record["reference_weight_zero_result_sha256"] = baseline.get("result_sha256", "")
        if baseline["status"] == "Solve_Succeeded":
            if digest(args.primary_dir/baseline["result_file"]) != baseline["result_sha256"]:
                raise ValueError("Original same-seed reference identity has changed")
            length = float(baseline["mean_ts_peak_length"])
            st_work = float(baseline["semiten_ts_active_absorbed_work_j"])
            record["reference_weight_zero_mean_ts_peak_length"] = length
            record["reference_weight_zero_semiten_ts_active_absorbed_work_j"] = st_work
            if record["status"] == "Solve_Succeeded":
                record["within_seed_change_mean_peak_pct"] = 100*(record["mean_ts_peak_length"]/length-1)
                record["within_seed_change_semiten_work_j"] = record["semiten_ts_active_absorbed_work_j"]-st_work
        results.append(record)
        waveforms.extend(waves)
    from reproduce_university_primary import compare_values
    from verify_primary_results import rows as read_rows
    compare_values(results, read_rows(ROOT / "reference/speed-refinement.csv"))
    table = args.table
    write_csv(table.with_name("speed-refinement-waveforms.csv"), waveforms, WAVE_FIELDS)
    write_csv(table, results, fields=None if results else ("weight", "seed", "status", "primary_status"))
    print(f"{table}: {len(results)} eligible refinements", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--primary-table", type=Path, default=ROOT/"reference/speed-matched-solutions.csv")
    p.add_argument("--primary-dir", type=Path, default=ROOT/"data/university-primary/fixed-speed")
    p.add_argument("--output", type=Path, default=ROOT/"data/refinement")
    p.add_argument("--table", type=Path, default=ROOT/"reproduced/refinement/speed-refinement.csv")
    p.add_argument("--watch", action="store_true", help="Wait for all primary and eligible refined files")
    p.add_argument("--source", type=Path, help="Launch any missing eligible reruns using this upstream tree")
    args = p.parse_args()
    expected = {f"w{weight}_from_{seed}" for weight,seed in JOBS}
    while not args.primary_table.is_file():
        if not args.watch:
            raise SystemExit("The four-attempt primary table is pending")
        time.sleep(60)
    with args.primary_table.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if len(rows) != len(JOBS) or {job_name(r) for r in rows} != expected:
        raise ValueError("Incomplete primary eligibility denominator")
    eligible = [r for r in rows if r["solver_status"] == "Solve_Succeeded" and
                r["status"] == "Failed_Feasibility_Check" and
                r["acceptance_reason"] == "max_constraint_violation"]
    for row in eligible:
        tag = job_name(row)
        if (args.output/tag).exists() or args.source is None:
            continue
        subprocess.run([sys.executable, str(Path(__file__).with_name("run_speed_matched.py")),
                        "--source", str(args.source), "--output", str(args.output), "--jobs", tag,
                        "--workers", "1", "--refinement"], check=False)
    while any(not (args.output/job_name(r)/"exit.json").is_file() for r in eligible):
        if not args.watch:
            raise SystemExit("An eligible tolerance rerun is pending")
        time.sleep(60)
    build_summary(args, rows, eligible)


if __name__ == "__main__":
    main()
