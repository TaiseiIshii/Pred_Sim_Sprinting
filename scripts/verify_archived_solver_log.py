"""Join the seven free-speed IPOPT transcripts to their frozen Study 2 MAT files."""

import csv
import hashlib
import io
import re

import numpy as np
from scipy.io import loadmat

from verify_primary_results import COMMIT, ROOT, archived_blob


LOG = "Pred_Sim_Sprinting/Results/HamPareto_N100/matlab_console.log"
CHECKPOINT = "Results/HamPareto_N100/checkpoint.csv"
MANIFEST = "Results/Independent_Audit_20260819/sha256_manifest.csv"


def archived_rows(path):
    return list(csv.DictReader(archived_blob(path).decode("utf-8-sig").splitlines()))


def unique(pattern, block):
    matches = re.findall(pattern, block, re.M)
    if len(matches) != 1:
        raise ValueError(f"Expected one transcript match for {pattern}, found {len(matches)}")
    return matches[0]


def verified_records():
    blob = archived_blob(LOG)
    log_sha = hashlib.sha256(blob).hexdigest()
    log = blob.decode("ascii", errors="replace")
    headings = list(re.finditer(
        r"^### \[(\d+)/7\] (w\d{4}_[FBC])\s+cond=(\S+)\s+init=(\S+)\s*$", log, re.M))
    checkpoints = archived_rows(CHECKPOINT)
    hashes = {row["file"]:row["sha256"] for row in archived_rows(MANIFEST)}
    if len(headings) != 7 or len(checkpoints) != 7:
        raise ValueError("Expected seven free-speed cases")
    records = []
    for index, (heading, checkpoint) in enumerate(zip(headings, checkpoints)):
        ordinal, tag, condition, initialization = heading.groups()
        if (int(ordinal) != index+1 or tag != checkpoint["tag"] or
                condition != checkpoint["condition"] or initialization != checkpoint["init_method"]):
            raise ValueError(f"Checkpoint and transcript disagree at {tag}")
        next_start = headings[index+1].start() if index+1 < len(headings) else len(log)
        block = log[heading.end():next_start]
        unique(r"^[ \t]*\(scaled\)[ \t]+\(unscaled\)[ \t]*\r?$", block)
        log_iters = int(unique(r"^Number of Iterations\.+:\s+(\d+)\s*$", block))
        scaled, unscaled = map(float, unique(r"^Constraint violation\.+:\s+(\S+)\s+(\S+)\s*$", block))
        termination = unique(r"^EXIT:\s+([^\r\n]+)", block)
        source_file = checkpoint["out_file"]
        data = archived_blob("Pred_Sim_Sprinting/Results/"+source_file)
        if hashlib.sha256(data).hexdigest() != hashes[source_file]:
            raise ValueError(f"MAT hash differs from the pinned manifest at {tag}")
        sol = loadmat(io.BytesIO(data), squeeze_me=True, struct_as_record=False)["optimumOutput"]
        saved = float(np.atleast_1d(sol.stats.iterations.inf_pr)[-1])
        status = str(sol.stats.return_status)
        if (log_iters != int(sol.stats.iter_count) or log_iters != int(checkpoint["iters"])
                or status != "Solve_Succeeded" or status != checkpoint["solver_status"]
                or termination != "Optimal Solution Found." or abs(saved-scaled) > 1e-15):
            raise ValueError(f"Archive cross-check failed at {tag}")
        records.append(dict(tag=tag, condition=condition, init_method=initialization,
                            log_iterations=log_iters, mat_iterations=int(sol.stats.iter_count),
                            log_scaled_constraint_violation=scaled,
                            log_unscaled_constraint_violation=unscaled,
                            mat_scaled_inf_pr=saved, log_exit=termination, mat_solver_status=status,
                            source_file=source_file, source_sha256=hashes[source_file],
                            source_commit=COMMIT, log_path=LOG, log_blob_sha256=log_sha,
                            log_job_header_line=1+log.count("\n", 0, heading.start())))
    return records
