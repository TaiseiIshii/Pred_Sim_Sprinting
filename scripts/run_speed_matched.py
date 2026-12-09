"""Run the four fixed-speed controls from the archived Windows MATLAB/CasADi solver.

One fresh sandbox is made per job below --output. Each keeps its solver log,
original inputs' identities and the full solution for independent reanalysis.
"""

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

from scipy.io import loadmat


ROOT = Path(__file__).resolve().parents[1]
MAIN = Path("MainFunctions/main_pred_sim_sprinting.m")
SOURCE_SHA = "c11b08d2c0098c6904619f19c14c9b57412bf153cab35e37b4879ff89264a446"
MODEL_DIRS = ("MainFunctions", "ExternalFunctions", "MuscleModel", "OpenSimModel",
              "UtilityFunctions", "Polynomials", "CollocationScheme")
JOBS = [(weight, seed) for weight in ("0000", "0100") for seed in ("w0000_F", "w0100_B")]


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"Cannot identify unique upstream fragment: {old}")
    return source.replace(old, new)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def matched_source(original, refinement=False):
    if hashlib.sha256(original.encode()).hexdigest() != SOURCE_SHA:
        raise ValueError("Upstream solver must match the frozen source")
    fixed = replace_once(original, "warmStartFile_in)\n\nclc",
                         "warmStartFile_in, targetSpeed)\n\nclc")
    fixed = replace_once(fixed, "ubg = [ubg1];", """ubg = [ubg1];
% At fixed mean speed both step length and step time remain free.
g{end+1} = change_disp / finalTime_nsc - targetSpeed;
lbg(end+1,1) = 0;
ubg(end+1,1) = 0;
% Only the new equality lacks a corresponding archived multiplier.
assert(numel(prevSol.optimumOutput.lam_g_opt)+1 == numel(vertcat(g{:})));
prevSol.optimumOutput.lam_g_opt = [prevSol.optimumOutput.lam_g_opt(:); 0];
Options.speed_match_target_mps = targetSpeed;""")
    fixed = replace_once(fixed, "stats = solver.stats;", """stats = solver.stats;
constraintValues = full(sol.g);
stats.max_constraint_violation = max([0; lbg(:)-constraintValues; constraintValues-ubg(:)]);
stats.max_bound_violation = max([0; lbw(:)-w_opt; w_opt-ubw(:)]);
stats.speed_equality_residual_mps = constraintValues(end);
fprintf('[speed match] returned %s ; residual %.12g ; max constraint %.12g ; max bound %.12g\\n', ...
    stats.return_status, stats.speed_equality_residual_mps, stats.max_constraint_violation, stats.max_bound_violation);""")
    if refinement:
        fixed = replace_once(fixed, "options.ipopt.print_level=5;",
                             "options.ipopt.print_level=5;\noptions.ipopt.constr_viol_tol = 1e-6;")
    # Read the copied, hash-identified model inputs directly. A stale copy in
    # the OS temp folder is otherwise preferred even when a valid file exists.
    return replace_once(fixed, "contPrms = load(tempContFile);", "contPrms = load(contPrmsFile);")


def matlab_string(s):
    return "'" + str(s).replace("'", "''") + "'"


def run(args, row, target, weight, seed):
    job = f"w{weight}_from_{seed}"
    folder = args.output / job
    folder.mkdir(parents=True, exist_ok=False)
    result_dir = folder / "Results"
    result_dir.mkdir()
    for directory in MODEL_DIRS:
        shutil.copytree(args.source / directory, folder / directory)
    driver = folder / MAIN
    original = driver.read_text(encoding="utf-8")
    driver.write_text(matched_source(original, args.refinement), encoding="utf-8")
    archived = args.source / "Results" / row["source_file"]
    if digest(archived) != row["source_sha256"]:
        raise ValueError(f"Unexpected seed SHA-256: {seed}")
    metadata = dict(weight=int(weight)/1000, seed=seed, source_mat=row["source_file"],
                    source_sha256=row["source_sha256"], target_source="w0100_B",
                    target_speed_mps=target, solver_sha256_lf=SOURCE_SHA,
                    modified_solver_sha256=digest(driver))
    if args.refinement:
        metadata["ipopt_constr_viol_tol"] = 1e-6
    (folder / "input.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    statements = [f"addpath({matlab_string(args.casadi)})"]
    statements += [f"addpath({matlab_string(folder / d)})" for d in MODEL_DIRS]
    statements += [f"cd({matlab_string(folder)})", "disp(version)",
                   f"main_pred_sim_sprinting('_HamPareto_Nom_w{weight}',100,"
                   f"{matlab_string(archived)},{target:.17g})"]
    command = ("try; " + "; ".join(statements) +
               "; catch ME; disp(getReport(ME,'extended')); exit(1); end; exit(0);")
    env = os.environ.copy()
    env["PATH"] = os.pathsep.join((str(args.casadi), str(args.opensim / "bin"), env["PATH"]))
    env["OMP_NUM_THREADS"] = str(args.threads)
    env["OPENBLAS_NUM_THREADS"] = str(args.threads)
    with (folder / "launcher.txt").open("w", encoding="utf-8") as out:
        print(f"Starting {job}", flush=True)
        result = subprocess.run([args.matlab, "-wait", "-nodesktop", "-nosplash", "-logfile",
                                 str(folder / "solver.log"), "-r", command], cwd=folder,
                                env=env, stdout=out, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    (folder / "exit.json").write_text(json.dumps({"returncode":result.returncode}),
                                      encoding="utf-8")
    if result.returncode:
        raise RuntimeError(f"{job} failed, see {folder / 'solver.log'}")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", required=True, type=Path, help="Full archived solver and Results tree")
    p.add_argument("--output", type=Path, default=ROOT / "build/speed-matched")
    p.add_argument("--casadi", type=Path, default=Path("C:/casadi"))
    p.add_argument("--opensim", type=Path, default=Path("C:/OpenSim 4.2"))
    p.add_argument("--matlab", default="matlab")
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--threads", type=int, default=2)
    p.add_argument("--refinement", action="store_true",
                   help="Post hoc sensitivity using IPOPT constr_viol_tol=1e-6; choose a separate --output")
    p.add_argument("--jobs", nargs="+", default=[f"w{w}_from_{s}" for w,s in JOBS],
                   choices=[f"w{w}_from_{s}" for w,s in JOBS])
    args = p.parse_args()
    args.source, args.output = args.source.resolve(), args.output.resolve()
    with (ROOT / "reference/study2-solution-metrics.csv").open(encoding="utf-8") as f:
        rows = {r["tag"]:r for r in csv.DictReader(f)}
    ref = rows["w0100_B"]
    source = args.source / "Results" / ref["source_file"]
    if digest(source) != ref["source_sha256"]:
        raise ValueError("Cannot verify speed target file")
    o = loadmat(source, squeeze_me=True, struct_as_record=False)["optimumOutput"]
    q = o.optVars_nsc.q
    speed = float((q[3,-1] - q[3,0]) / o.optVars_nsc.totalTime)
    if abs(speed - float(o.ave_speed)) > 1e-12:
        raise ValueError("Inconsistent source speed")
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = [pool.submit(run,args,rows[s],speed,w,s) for w,s in JOBS
                if f"w{w}_from_{s}" in args.jobs]
        for task in jobs:
            task.result()


if __name__ == "__main__":
    main()
