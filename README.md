# Predictive sprint simulations

How does pelvic tilt at touchdown affect hamstring fiber length? How much speed can a simulated sprinter retain when the optimizer penalizes long hamstring fibers? This repository extends the sprint model of Haralabidis and colleagues to investigate both questions in a single athlete model. It includes the MATLAB optimization code, saved trajectories, and Python analyses of speed, fiber length, tendon force, and absorbed work.

## Watch the simulated strides

Both clips replay saved trajectories on the 3D musculoskeletal model in OpenSim 4.5. Each panel shows one right stride, from right touchdown to the next right touchdown. The panels advance together by percentage of stride. The time under each model is its own simulated time. Red paths identify the right hamstrings.

### Study 1 · Pelvic tilt at touchdown

From left to right, the model reaches touchdown with **2°, 8°, and 16° of anterior pelvic tilt** (rounded). These are three of the eight optimized conditions. Compare the pelvis and thigh at right touchdown, then follow the same leg through swing. [Watch the 1080p MP4](https://raw.githubusercontent.com/TaiseiIshii/Pred_Sim_Sprinting/main/media/touchdown-pelvic-tilt.mp4) · [Source trajectories by condition](data/imported/pred_sim_sprinting/raw_mat_recalculated_primary_N100.csv)

[![Three synchronized OpenSim models complete a stride with low, nominal, and high anterior pelvic tilt at touchdown.](media/touchdown-pelvic-tilt.gif)](https://raw.githubusercontent.com/TaiseiIshii/Pred_Sim_Sprinting/main/media/touchdown-pelvic-tilt.mp4)

### Study 2 · Adding a hamstring fiber-length penalty

The left panel shows the free-speed baseline (`w0000_F`, **11.835 m/s**). The right shows the free-speed solution with penalty weight 0.10 (`w0100_B`, **11.795 m/s**). At right touchdown, anterior pelvic tilt is about 8.0° on the left and 4.3° on the right. The speed was free to vary in both simulations. [Watch the 1080p MP4](https://raw.githubusercontent.com/TaiseiIshii/Pred_Sim_Sprinting/main/media/fiber-length-penalty.mp4) · [Source trajectories and muscle-specific results](reference/study2-solution-metrics.csv)

[![Two OpenSim models replay the baseline stride and the stride optimized with a hamstring fiber-length penalty.](media/fiber-length-penalty.gif)](https://raw.githubusercontent.com/TaiseiIshii/Pred_Sim_Sprinting/main/media/fiber-length-penalty.mp4)

## Reproduce the results from saved trajectories

Use Python 3.12 or 3.13. From the repository root, run the following in PowerShell. On macOS or Linux, use `.venv/bin/python` for the virtual environment’s Python executable. The three analysis commands can be run independently.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts/reproduce_university_primary.py --output reproduced/primary
.\.venv\Scripts\python.exe scripts/reproduce_sweep.py
.\.venv\Scripts\python.exe scripts/verify_speed_refinement.py
```

| Analysis | Inputs and comparison | Output |
| --- | --- | --- |
| Primary analyses | Eight touchdown conditions in Study 1, seven free-speed solutions in Study 2, and four fixed-speed attempts. Three fixed-speed attempts passed the checks, yielding one pair with the same initialization. | Nine CSV files and `summary.json` in `reproduced/primary/` |
| Additional free-speed sweep | Three starting trajectories × nine weights at 100 mesh intervals. At the December 9, 2026 cutoff, 18 solutions were available, yielding 12 positive-weight comparisons with a same-start zero-weight solution. | Decisions for all 27 conditions and paired changes in `reproduced/sweep/` |
| Post hoc fixed-speed sensitivity analysis | One rerun with a tighter solver tolerance, compared with the baseline from the same starting trajectory. | Trial summary and waveforms in `reproduced/refinement/` |

Study 1 reports the peak for each muscle over the full right stride. Study 2 finds the maximum normalized fiber length of each of the three biarticular right hamstrings in the final 25% of swing, then averages those three peaks. Speed is forward pelvic displacement divided by step duration.

## Inputs and reference data

| Location | Contents |
| --- | --- |
| [Model and original simulation series](Pred_Sim_Sprinting/) | MATLAB drivers, OpenSim model, CasADi external functions, starting solutions, and saved MAT files |
| [Four fixed-speed attempts](data/university-primary/fixed-speed/) and [post hoc rerun](data/refinement/) | Trajectories, initialization records, and solver exit status |
| [Additional free-speed sweep](data/sweep/) | A trajectory and a solver summary for each saved solution |
| [Reference tables](reference/) | Trial metrics and within-initialization comparisons. The [sweep inventory](reference/sweep-attempts.csv) identifies each MAT file in the `result_file` column. |
| [Analysis scripts](scripts/) | Stride-phase selection, muscle metrics, numerical acceptance checks, and comparisons against reference values |

## Run new optimizations

The original optimization environment used 64-bit Windows, MATLAB R2017b Update 9, CasADi 3.5.5, and the OpenSim 4.2 Java and native libraries. Use `--help` on each driver for executable and library paths.

```powershell
.\.venv\Scripts\python.exe scripts/run_weight_sweep.py --source Pred_Sim_Sprinting --output build/new-sweep --check
.\.venv\Scripts\python.exe scripts/run_speed_matched.py --source Pred_Sim_Sprinting --output build/new-fixed
```

The first command checks the model, starting trajectories, and runtime. Remove `--check` to launch the sweep. The second command starts the four fixed-speed optimizations in a new directory. The solution reached can depend on the computational environment.

## Sources and citation

Haralabidis and colleagues developed the original framework to study horizontal touchdown distance and inter-knee touchdown distance. This extension adds prescribed pelvic tilt at touchdown, a hamstring fiber-length penalty, fixed-speed controls, and trajectory reanalysis. When using these analyses, cite the original paper and code and record the commit of this extension.

- **Original simulation study.** Haralabidis N, Eaton AJ, Delp SL, Hicks JL (2025). *Simulations Reveal How Touchdown Kinematic Variables Affect Top Sprinting Speed: Implications for Coaching*. Medicine & Science in Sports & Exercise, 57(12), 2807–2815. [Published paper](https://doi.org/10.1249/MSS.0000000000003797) · [2024 preprint](https://doi.org/10.1101/2024.10.08.617292)
- **Original code and data.** [nicos1993/Pred_Sim_Sprinting](https://github.com/nicos1993/Pred_Sim_Sprinting)
- **Running model credited in the OpenSim file.** Hamner SR, Seth A, Delp SL (2010). *Muscle contributions to propulsion and support during running*. Journal of Biomechanics, 43(14), 2709–2716. [Published paper](https://doi.org/10.1016/j.jbiomech.2010.06.025)

## License and reuse

The upstream revision reviewed on December 9, 2026 contains no repository-wide license file. The published article states its own license. For code, models, and data, follow the notices in each file and confirm permission with the rights holder wherever modification or redistribution terms are unspecified. [Upstream revision reviewed](https://github.com/nicos1993/Pred_Sim_Sprinting/tree/faf146014535c599f3db4bb10a9e4a8849eb1477)

The bundled CasADi callback includes license terms, the MathWorks-derived filter functions include copyright notices, and the OpenSim model records its contributors and publications. [CasADi callback](Pred_Sim_Sprinting/UtilityFunctions/NlpCallback_forOCP.m) · [Example filter notice](Pred_Sim_Sprinting/UtilityFunctions/butter_edit.m) · [OpenSim model credits](Pred_Sim_Sprinting/OpenSimModel/Scaled_FullBody_HamnerModel_Muscle_withContact.osim)
