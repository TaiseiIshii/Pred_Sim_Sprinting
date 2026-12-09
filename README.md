# スプリント予測シミュレーションの再現実装

筋骨格モデルの保存軌道から、走速度、ハムストリングの筋線維長、腱張力、吸収仕事を再計算するためのコードと入力データです。解析対象は1選手モデルです。追加探索の収録時点は2026年12月9日です。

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
