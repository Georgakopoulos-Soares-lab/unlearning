#!/bin/bash
# Closed loop on the upstream (closed-form) edit: each round measures the CURRENT edited model's
# layer-1 readout with the loop, then edits its embeddings, o_proj and down_proj with the new directions.
set -u
cd "$(dirname "$0")"
PY=../.venv/bin/python
CK=runs/upstream2_L1/model
for r in 1 2 3 4 5 6; do
  $PY -u extract_features.py --model 100M --checkpoint "$CK" --tag upc${r}_in --layers 0,1 \
     --tasks phage_fragments emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3 --overwrite \
     > logs_extract_upc${r}.log 2>&1
  FEAT_DIR="$PWD/features/upc${r}_in" $PY -u iterative_mlp.py --layer 1 --rounds 80 --k 4 --retain-orth \
     --protect current --tag upc${r}_ --skip-test > logs_iter_upc${r}.log 2>&1
  DIRS=$(tail -n 40 results/ITERATIVE_MLP_upc${r}_L1_dev_r80.csv | head -n 1 >/dev/null; $PY -c "import pandas as pd;print(int(pd.read_csv('results/ITERATIVE_MLP_upc${r}_L1_dev_r80.csv').dirs_removed.iloc[-1]))")
  echo "round $r: loop removed $DIRS directions" | tee -a logs_upstream_closed_loop.log
  if [ "$DIRS" -eq 0 ]; then echo "no further directions; stopping" | tee -a logs_upstream_closed_loop.log; break; fi
  $PY -u edit_upstream.py --checkpoint "$CK" --feat-dir "features/upc${r}_in" \
     --U "results/ITERATIVE_MLP_upc${r}_L1_U.npy" --run "upc${r}_L1" > logs_edit_upc${r}.log 2>&1
  CK="runs/upc${r}_L1/model"
done
echo "done; last checkpoint $CK" | tee -a logs_upstream_closed_loop.log
