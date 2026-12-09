# スプリント予測シミュレーションの再現実装

筋骨格モデルの保存軌道から、走速度、ハムストリングの筋線維長、腱張力、吸収仕事を再計算するためのコードと入力データです。解析対象は1選手モデルです。追加探索の収録時点は2026年12月9日です。

## 元文献・コードの引用

本実装は、Haralabidisらが接地時の足部位置と膝間距離を調べるために公開したスプリント予測シミュレーションを拡張したものです。本版では、接地時の骨盤傾斜を拘束する条件、ハムストリングの筋線維長に罰則を加える条件、速度固定対照、および保存軌道を再解析するPythonコードを追加しました。研究で利用する際は、原著論文と著者のコードを引用し、本版の追加解析には使用したコミットも併記してください。

| 引用対象 | 出典 |
| --- | --- |
| スプリント予測シミュレーションの原著 | Haralabidis N, Eaton AJ, Delp SL, Hicks JL (2025). *Simulations Reveal How Touchdown Kinematic Variables Affect Top Sprinting Speed: Implications for Coaching*. Medicine & Science in Sports & Exercise, 57(12), 2807–2815. [査読論文（DOI）](https://doi.org/10.1249/MSS.0000000000003797)・[プレプリント（2024年）](https://doi.org/10.1101/2024.10.08.617292) |
| 著者が公開したコード・データ | [nicos1993/Pred_Sim_Sprinting](https://github.com/nicos1993/Pred_Sim_Sprinting) |
| 同梱のOpenSimモデルが引用する走行モデル | Hamner SR, Seth A, Delp SL (2010). *Muscle contributions to propulsion and support during running*. Journal of Biomechanics, 43(14), 2709–2716. [原著論文（DOI）](https://doi.org/10.1016/j.jbiomech.2010.06.025) |

## ライセンスと再利用

2026年12月9日に確認した上流の公開版には、リポジトリ全体の利用条件を定めるライセンスファイルは見当たりませんでした。原著論文のライセンス表記は論文に対するものです。コード・モデル・データを改変・再配布する際は、各ファイルの権利表示に従い、許諾範囲が明示されていない部分は権利者に確認してください。[確認した上流の版](https://github.com/nicos1993/Pred_Sim_Sprinting/tree/faf146014535c599f3db4bb10a9e4a8849eb1477)

同梱ファイルでは、CasADi由来のコールバックにライセンス条項、MathWorks由来のフィルタ関数に著作権表示、OpenSimモデルに作成者と原著の記録があります。[CasADiコールバック](Pred_Sim_Sprinting/UtilityFunctions/NlpCallback_forOCP.m)・[フィルタ関数の表示例](Pred_Sim_Sprinting/UtilityFunctions/butter_edit.m)・[OpenSimモデルのクレジット](Pred_Sim_Sprinting/OpenSimModel/Scaled_FullBody_HamnerModel_Muscle_withContact.osim)

## 保存軌道から再計算する

Python 3.12または3.13を用意し、リポジトリを取得したディレクトリで実行します。以下はWindows PowerShellの例です。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe scripts/reproduce_university_primary.py --output reproduced/primary
.\.venv\Scripts\python.exe scripts/reproduce_sweep.py
.\.venv\Scripts\python.exe scripts/verify_speed_refinement.py
```

macOS・LinuxではPythonのパスを `.venv/bin/python` に読み替えてください。3つのコマンドは独立して実行できます。

| 解析 | 入力と比較単位 | 出力先 |
| --- | --- | --- |
| 主要解析 | 研究1の接地角8条件、研究2の自由速度7解、速度固定4試行。速度固定では採用3試行のうち、同じ初期軌道で比較できる1対を集計 | `reproduced/primary/` に9個のCSVと `summary.json` |
| 追加の自由速度探索 | 100区間、3初期軌道×9重み。保存18解から、同じ初期軌道の重みゼロ解を分母に12対を比較 | `reproduced/sweep/` に全27条件の採否と対応差 |
| 速度固定の事後感度解析 | 許容誤差を変更した1試行を、同じ初期軌道の基準解と比較 | `reproduced/refinement/` に試行表と波形 |

研究1の筋別ピークは右脚の1ストライド全体で求めます。研究2の平均ピーク長は、右遊脚の最後25%で三つの筋それぞれの最大正規化筋線維長を求め、平均した値です。速度は骨盤の前方変位をステップ時間で割って求めます。

## 入力と照合先

| 場所 | 内容 |
| --- | --- |
| [モデルと旧系列の軌道](Pred_Sim_Sprinting/) | MATLABドライバ、OpenSimモデル、CasADi外部関数、初期値と保存MAT |
| [速度固定4試行](data/university-primary/fixed-speed/)・[事後の1試行](data/refinement/) | 軌道、初期条件、終了状態 |
| [追加探索18解](data/sweep/) | 各条件の `trajectory.mat` と、残差・反復数・終了判定を照合するためのソルバー出力抜粋 |
| [照合用CSV](reference/) | 試行別の数値、同じ初期軌道内の対応差、基準表。追加探索の[試行表](reference/sweep-attempts.csv)では `result_file` から元MATを特定可能 |
| [解析コード](scripts/) | 位相の切り出し、筋別指標の計算、数値採否、基準値との照合 |

## 最適化から実行する

保存軌道の再解析とは別に、元の最適化には64ビットWindows、MATLAB R2017b Update 9、CasADi 3.5.5、OpenSim 4.2のJava・ネイティブ環境を使用します。実行ファイルとライブラリの場所は各コマンドの `--help` で確認できます。

```powershell
.\.venv\Scripts\python.exe scripts/run_weight_sweep.py --source Pred_Sim_Sprinting --output build/new-sweep --check
.\.venv\Scripts\python.exe scripts/run_speed_matched.py --source Pred_Sim_Sprinting --output build/new-fixed
```

1行目は追加探索のモデル・初期軌道・実行環境を照合します。`--check` を外すと探索を開始します。2行目は速度固定4試行を新しいディレクトリに作成します。計算環境によって収束先は変わり得ます。
