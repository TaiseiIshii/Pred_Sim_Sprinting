"""Recalculate all available N100 sweep cells and their same-start contrasts."""
from analyze_weight_sweep import PRIMARY_JOBS, inspect_result, match_baselines
from analyze_muscle_mechanics import muscle_parameters
from reproduce_university_primary import compare_values
from run_speed_matched import digest
from verify_primary_results import BIARTICULAR, ROOT, rows
from verify_speed_matched import write_csv

SECONDARY = ("anterior_tilt_deg", "hip_flexion_r_deg", *(f"{m}_ts_{outcome}" for m in BIARTICULAR
             for outcome in ("peak_fiber_length", "peak_tendon_force_n", "tendon_force_at_peak_length_n",
                             "active_absorbed_work_j")))

def paired_outcomes(attempts):
    baselines = {r["seed"]: r for r in attempts if r["weight"] == 0 and r["accepted"] == 1}
    result = []
    for r in attempts:
        data = {k: r[k] for k in ("weight", "seed", "state", "decision")}
        is_pair = r["weight"] > 0 and r["candidate"] != ""
        base = baselines.get(r["seed"])
        data.update(accepted_zero_available=int(base is not None), positive_pair_evaluable=int(is_pair),
                    result_sha256=r.get("result_sha256", ""), reference_sha256=base["result_sha256"] if base else "")
        for key in ("speed_change_pct", "length_change_pct"):
            data[key] = r[key] if is_pair else ""
        for key in SECONDARY:
            data["delta_" + key] = r[key] - base[key] if is_pair else ""
        result.append(data)
    return result



def main():
    reference = rows(ROOT / "reference/sweep-attempts.csv")
    if [(float(r["weight"]), r["seed"]) for r in reference] != PRIMARY_JOBS:
        raise ValueError("Unexpected sweep design or order")
    seeds = {r["tag"]: r for r in rows(ROOT / "reference/study2-solution-metrics.csv")}
    parameters = muscle_parameters()
    results = []
    for expected in reference:
        weight, seed = float(expected["weight"]), expected["seed"]
        row = dict(mesh=100, weight=weight, seed=seed, accepted="", candidate="", state="no saved trajectory")
        init = seeds[seed]
        start = ROOT / "Pred_Sim_Sprinting/Results" / init["source_file"]
        if digest(start) != expected["planned_seed_sha256"]:
            raise ValueError(f"Starting trajectory differs for {seed}")
        if expected["result_file"]:
            mat = ROOT / expected["result_file"]
            row.update(result_file=expected["result_file"], result_sha256=digest(mat), state="ended")
            inspect_result(row, mat, 100, weight, parameters)
        results.append(row)
    match_baselines(results)
    for row in results:
        if row["accepted"] != 1:
            row["decision"] = "no saved trajectory"
        elif row["weight"] == 0:
            row["decision"] = "reference"
        else:
            row["decision"] = {1: "met both criteria", 0: "missed criteria",
                               "": "no same-start reference"}[row["candidate"]]
    compare_values(results, reference)
    contrasts = paired_outcomes(results)
    compare_values(contrasts, rows(ROOT / "reference/sweep-pairs.csv"))
    out = ROOT / "reproduced/sweep"
    write_csv(out / "attempts.csv", results, dict.fromkeys(key for r in results for key in r))
    write_csv(out / "pairs.csv", contrasts)
    print("Verified 27 design cells, 18 trajectories and 12 same-start pairs.")


if __name__ == "__main__":
    main()
