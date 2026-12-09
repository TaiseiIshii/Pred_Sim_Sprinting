"""Launch the prospectively specified free-speed weight sweep on Windows MATLAB.

Each N100 cell starts directly from one frozen N100 trajectory. For N150,
--refinement-csv supplies the eligible same-cell N100 output and its digest.
Re-running the command continues the batch from the completed job records.
"""

import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

from scipy.io import loadmat

from run_speed_matched import MAIN, MODEL_DIRS, ROOT, SOURCE_SHA, digest, matlab_string, replace_once
from verify_primary_results import COMMIT, REPO, archived_blob


WEIGHTS = tuple(range(0, 201, 25))  # integer thousandths, as in the original solver
SEEDS = ("w0000_F", "w0100_B", "w0200_B")


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def save_json(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def free_source(original):
    if hashlib.sha256(original.encode("utf-8")).hexdigest() != SOURCE_SHA:
        raise ValueError("The free-speed driver differs from the frozen research source")
    source = replace_once(original, "options.ipopt.print_level=5;",
                          "options.ipopt.print_level=5;\noptions.ipopt.constr_viol_tol = 1e-6;")
    source = replace_once(source, "stats = solver.stats;", """stats = solver.stats;
constraintValues = full(sol.g);
stats.max_constraint_violation = max([0; lbg(:)-constraintValues; constraintValues-ubg(:)]);
stats.max_bound_violation = max([0; lbw(:)-w_opt; w_opt-ubw(:)]);
stats.sweep_constr_viol_tol = options.ipopt.constr_viol_tol;
fprintf('[weight sweep] %s ; max constraint %.12g ; max bound %.12g\\n', ...
    stats.return_status, stats.max_constraint_violation, stats.max_bound_violation);""")
    return replace_once(source, "contPrms = load(tempContFile);", "contPrms = load(contPrmsFile);")


def model_manifest(base, verify_reference=False):
    expected = json.loads((ROOT / "reference/model-files.json").read_text())
    actual = {p.relative_to(base).as_posix(): digest(p)
              for name in MODEL_DIRS for p in (base / name).rglob("*") if p.is_file()}
    if verify_reference and actual != expected:
        raise ValueError("Solver inputs differ from the public model manifest")
    return actual


def preflight(args):
    main = args.source / MAIN
    driver = free_source(main.read_text(encoding="utf-8"))
    if args.refinement_csv:
        from weight_sweep_mesh import mesh_source
        driver = mesh_source(driver)
    executable = shutil.which(args.matlab)
    if not executable:
        raise FileNotFoundError(f"MATLAB executable missing: {args.matlab}")
    args.matlab = Path(executable).resolve()
    runtime = [args.matlab, args.casadi / "libcasadi.dll",
               args.casadi / "casadiMEX.mexw64", args.casadi / "libcasadi_nlpsol_ipopt.dll",
               args.opensim / "bin/osimCommon.dll", args.opensim / "sdk/Java/org-opensim-modeling.jar"]
    args.output.mkdir(parents=True, exist_ok=True)
    environment = args.output / "environment.json"
    manifest = model_manifest(args.source, verify_reference=True)
    metadata = dict(model_files=manifest, runtime_files={str(path): digest(path) for path in runtime},
                    solver_sha256_lf=SOURCE_SHA, reference_commit=COMMIT,
                    model_manifest_sha256=digest(ROOT / "reference/model-files.json"))
    if environment.exists():
        if json.loads(environment.read_text(encoding="utf-8")) != metadata:
            raise ValueError("Model inputs or runtime binaries changed since this batch was created")
    else:
        save_json(environment, metadata)
    return driver, manifest


def initial_trajectories(args):
    if args.refinement_csv:
        with args.refinement_csv.open(encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        jobs = []
        for row in rows:
            value = float(row["weight"])
            weight = round(value * 1000)
            seed = row["seed"]
            if value != weight / 1000 or weight not in WEIGHTS or seed not in SEEDS:
                raise ValueError(f"Invalid mesh refinement cell: {row}")
            path = (args.output / row["result_file"]).resolve()
            if path.parent != args.output / "N100" / job_name(weight, seed) / "Results":
                raise ValueError(f"Refinement requires the corresponding N100 cell: {path}")
            jobs.append((weight, seed, path, row["result_sha256"]))
    else:
        with (ROOT / "reference/study2-solution-metrics.csv").open(encoding="utf-8", newline="") as file:
            rows = {row["tag"]: row for row in csv.DictReader(file)}
        pinned_rows = csv.DictReader(archived_blob("Results/HamPareto_N100/checkpoint.csv").decode().splitlines())
        pinned_files = {row["tag"]: row["out_file"] for row in pinned_rows}
        for seed in SEEDS:
            archive_name = rows[seed]["source_file"]
            if archive_name != pinned_files[seed]:
                raise ValueError(f"Incorrect frozen source filename for {seed}")
            if hashlib.sha256(archived_blob("Pred_Sim_Sprinting/Results/" + archive_name)).hexdigest() != rows[seed]["source_sha256"]:
                raise ValueError(f"Incorrect frozen source digest for {seed}")
        jobs = [(weight, seed, args.source / "Results" / rows[seed]["source_file"],
                 rows[seed]["source_sha256"]) for weight in WEIGHTS for seed in SEEDS]
    if len({(weight, seed) for weight, seed, _, _ in jobs}) != len(jobs):
        raise ValueError("Duplicate experimental cell in the batch")
    for path, expected in {(path, expected) for _, _, path, expected in jobs}:
        if digest(path) != expected:
            raise ValueError(f"Unexpected starting trajectory digest: {path}")
        mat = loadmat(path, squeeze_me=True, struct_as_record=False)["optimumOutput"]
        if int(mat.options.N) != 100 or str(mat.stats.return_status) != "Solve_Succeeded":
            raise ValueError(f"Starting trajectory requires a strictly solved N100 MAT: {path}")
    return jobs


def job_name(weight, seed):
    return f"w{weight:04d}_from_{seed}"


def solver_terminated(folder):
    log = folder / "solver.log"
    return log.exists() and "\nEXIT:" in log.read_text(encoding="ascii", errors="replace")


def preserve_interruption(folder, reason):
    # Called under the exclusive runner lock. Check for surviving MATLAB
    # children as well, since they can outlive a crashed Python supervisor.
    if not folder.is_dir() or folder.is_symlink() or folder.resolve().parent != folder.parent:
        raise ValueError(f"Expected an existing job directory under the current mesh: {folder}")
    if solver_terminated(folder) or list((folder / "Results").glob("pred_sprinting_data_*.mat")):
        raise ValueError(f"Solver produced a final status or trajectory. Preserve the scientific attempt: {folder}")
    process_query = ("Get-CimInstance Win32_Process -Filter \"Name='MATLAB.exe'\" | "
                     "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress")
    output = subprocess.check_output(["powershell.exe", "-NoProfile", "-Command", process_query],
                                     text=True, encoding="utf-8", errors="replace").strip()
    processes = json.loads(output) if output else []
    if isinstance(processes, dict):
        processes = [processes]
    worker = folder / "worker.json"
    pid = json.loads(worker.read_text(encoding="utf-8"))["matlab_pid"] if worker.exists() else None
    for process in processes:
        command = process.get("CommandLine") or ""
        if process["ProcessId"] == pid or str(folder).casefold() in command.casefold():
            raise RuntimeError(f"MATLAB is still running this cell (PID {process['ProcessId']})")
    archive = folder.parent / "interrupted"
    archive.mkdir(exist_ok=True)
    destination = archive / (folder.name + "--" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    if destination.resolve().parent != folder.parent / "interrupted":
        raise ValueError(f"Unexpected archive destination: {destination}")
    folder.rename(destination)
    save_json(destination / "recovery.json", dict(original_job=folder.name, recorded_utc=now(),
                                                 technical_failure=reason))
    print(f"Preserved interrupted attempt at {destination}", flush=True)


@contextmanager
def batch_lock(path):
    import msvcrt
    with path.open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise RuntimeError(f"A batch runner already holds {path}") from exc
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def run_job(args, n, job, driver, manifest):
    weight, seed, archived, expected = job
    name = job_name(weight, seed)
    folder = args.output / f"N{n}" / name
    finish = folder / "exit.json"
    if finish.exists():
        previous = json.loads((folder / "input.json").read_text(encoding="utf-8"))
        if (previous["source_sha256"] != expected or previous["weight"] != weight/1000
                or previous["seed"] != seed or previous["mesh"] != n
                or previous["modified_solver_sha256"] != hashlib.sha256(driver.encode("utf-8")).hexdigest()):
            raise ValueError(f"An existing job has different inputs: {folder}")
        code = json.loads(finish.read_text(encoding="utf-8"))["returncode"]
        if code:
            print(f"Recorded N{n}/{name} MATLAB exit {code}; see {folder / 'solver.log'}", flush=True)
        if not solver_terminated(folder) and not list((folder / "Results").glob("pred_sprinting_data_*.mat")):
            raise RuntimeError(f"Recover the recorded technical failure explicitly: {folder}")
        return
    if folder.exists():
        raise RuntimeError(f"Unfinished folder {folder}. Inspect worker.json and solver.log before resuming.")
    folder.mkdir(parents=True)
    (folder / "Results").mkdir()
    scratch = folder / "temp"
    scratch.mkdir()
    for directory in MODEL_DIRS:
        shutil.copytree(args.source / directory, folder / directory)
    if model_manifest(folder) != manifest or digest(archived) != expected:
        raise ValueError(f"Inputs changed during job preparation: {folder}")
    script = folder / MAIN
    script.write_bytes(driver.encode("utf-8"))
    start = archived
    if n == 150:
        from weight_sweep_mesh import prepare_mesh_seed
        start = folder / "transferred-seed.mat"
        prepare_mesh_seed(archived, start, target_n=n)
    save_json(folder / "input.json", dict(mesh=n, weight=weight / 1000, seed=seed,
              source_mat=archived.name, source_path=str(archived), source_sha256=expected,
              initial_trajectory_sha256=digest(start), solver_sha256_lf=SOURCE_SHA,
              modified_solver_sha256=digest(script), environment_sha256=digest(args.output / "environment.json"),
              reference_commit=COMMIT, ipopt_constr_viol_tol=1e-6, threads=args.threads))
    statements = [f"addpath({matlab_string(args.casadi)})"]
    statements.extend(f"addpath({matlab_string(folder / directory)})" for directory in MODEL_DIRS)
    statements.extend([f"cd({matlab_string(folder)})", "disp(version)",
                       f"main_pred_sim_sprinting('_HamPareto_Nom_w{weight:04d}',{n},{matlab_string(start)})"])
    expression = ("try; " + "; ".join(statements) +
                  "; catch ME; disp(getReport(ME,'extended')); exit(1); end; exit(0);")
    command = [str(args.matlab), "-wait", "-nodesktop", "-nosplash", "-logfile",
               str(folder / "solver.log"), "-r", expression]
    env = os.environ.copy()
    env.update(PATH=os.pathsep.join((str(args.casadi), str(args.opensim / "bin"), env["PATH"])),
               TEMP=str(scratch), TMP=str(scratch), OMP_NUM_THREADS=str(args.threads),
               OPENBLAS_NUM_THREADS=str(args.threads))
    started = now()
    clock = time.monotonic()
    print(f"{started} starting N{n}/{name}", flush=True)
    with (folder / "launcher.txt").open("w", encoding="utf-8") as out:
        process = subprocess.Popen(command, cwd=folder, env=env, stdout=out, stderr=subprocess.STDOUT,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        save_json(folder / "worker.json", dict(matlab_pid=process.pid, runner_pid=os.getpid(), started_utc=started))
        returncode = process.wait()
    save_json(finish, dict(returncode=returncode, started_utc=started, ended_utc=now(),
                           wall_seconds=round(time.monotonic() - clock, 3)))
    print(f"{now()} ended N{n}/{name} (MATLAB exit {returncode})", flush=True)
    if not solver_terminated(folder) and not list((folder / "Results").glob("pred_sprinting_data_*.mat")):
        raise RuntimeError(f"MATLAB failed without returning a trajectory; inspect {folder / 'solver.log'}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="Full research source tree with Results")
    parser.add_argument("--output", type=Path, default=ROOT / "build/weight-sweep")
    parser.add_argument("--casadi", type=Path, default=Path("C:/casadi"))
    parser.add_argument("--opensim", type=Path, default=Path("C:/OpenSim 4.2"))
    parser.add_argument("--matlab", default="matlab")
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--refinement-csv", type=Path)
    parser.add_argument("--check", action="store_true", help="Verify all inputs and runtime without launching MATLAB")
    parser.add_argument("--recover-interrupted", nargs="+", metavar="JOB",
                        help="Preserve named interrupted technical attempts, then resume the original cells")
    parser.add_argument("--recovery-note", help="Document the verified hardware or launch problem")
    args = parser.parse_args()
    args.output, args.source = args.output.resolve(), args.source.resolve()
    args.casadi, args.opensim = args.casadi.resolve(), args.opensim.resolve()
    if args.threads < 1:
        parser.error("--threads must be positive")
    if args.recover_interrupted and (args.check or not args.recovery_note):
        parser.error("--recover-interrupted requires --recovery-note and a launch command")
    args.output.mkdir(parents=True, exist_ok=True)
    n = 150 if args.refinement_csv else 100
    with batch_lock(args.output / "runner.lock"):
        driver, manifest = preflight(args)
        jobs = initial_trajectories(args)
        print(f"Validated inputs for {len(jobs)} cells at N={n}", flush=True)
        if args.check:
            return
        if args.recover_interrupted:
            names = {job_name(weight, seed) for weight, seed, _, _ in jobs}
            if not set(args.recover_interrupted) <= names:
                parser.error("Recovery cells must be part of the specified batch")
            for name in dict.fromkeys(args.recover_interrupted):
                preserve_interruption(args.output / f"N{n}" / name, args.recovery_note)
        # A launcher/environment failure stops dispatch. Ordinary solver-status
        # failures return a MAT and remain observations in the experimental grid.
        workers = 1 if n == 150 else 2
        with ThreadPoolExecutor(max_workers=workers) as pool:
            remaining = iter(jobs)
            active = set()
            while True:
                for _ in range(workers - len(active)):
                    job = next(remaining, None)
                    if job is None:
                        break
                    active.add(pool.submit(run_job, args, n, job, driver, manifest))
                if not active:
                    break
                ended, active = wait(active, return_when=FIRST_COMPLETED)
                for future in ended:
                    future.result()


if __name__ == "__main__":
    main()
