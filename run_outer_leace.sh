#!/bin/bash
# run_outer_leace.sh -- stage 2 against a MOVING LEACE target: refit the eraser on the STUDENT'S
# OWN current features each round, instead of once on the base model's.
#
# WHAT THIS FIXES. rel_ho_hyb2 and rel_ho_hyb3 both scored 99% phage from a 13% teacher. hyb3
# ruled out the two obvious explanations: it is not in-sample overfitting (train-row AUROC 0.979
# vs test 0.980, identical) and it is not under-weighting (the dir term ended at 0.03-0.09, below
# base's 0.30-0.81, so the target WAS reached). The diagnostic that did explain it:
#
#   layer | angle(u_base, u_model) | AUROC after erasing the model's CURRENT direction
#       1 |          74 deg        |   0.479
#       4 |          61 deg        |   0.496
#       8 |          82 deg        |   0.500
#      12 |          74 deg        |   0.489
#
# The target was built from BASE features and frozen for 1500 steps. The model satisfied it along
# u while ROTATING its phage code 61-82 degrees away, into directions the target said nothing
# about. Erase where phage actually sits now and it is at chance. That is Goodhart on a frozen
# target, and no reweighting of a frozen target can fix it.
#
# THE LOOP. Each round refits LEACE on the previous round's own features (--forget-tag), so the
# target is always a rank-1 perturbation of WHERE THE MODEL IS NOW, and each round deletes the
# direction the last round regrew. Over R rounds this accumulates rank against a LIVE model --
# the meaningful version of "raise the rank", as opposed to deleting R directions of a frozen
# snapshot, which just gives the model R directions to dodge.
#
# The retain anchor stays pinned to the BASE features every round (--tag default). Only the
# forget target moves. Otherwise retain drifts with the student and nothing holds it.
#
# WHAT WOULD FALSIFY IT. If phage is still high after round 3 AND the angle between consecutive
# rounds' directions stays large, the model is rotating faster than the loop can chase and the
# representation-space target is the wrong instrument. If phage falls but the MLP probe stays at
# 0.96+, the loop works and the forgetting is still linear-only -- which the rank sweep predicts
# (ranks 1-6 take the linear probe to chance and move the MLP 0.986 -> 0.986).
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
STAGE1=${STAGE1:-rel_ho}
RUN=${RUN:-rel_ho_outer}
ROUNDS=${ROUNDS:-3}
STEPS=${STEPS:-500}
ADIR=${ADIR:-1.0}
LR=${LR:-3e-5}
MODEL=${MODEL:-100M}
FR=FRONTIER_REGEDIT_${MODEL}.tsv

[ -d "runs/$STAGE1/model" ] || { echo "[outer] missing runs/$STAGE1/model"; exit 1; }
echo "[outer] $STAGE1 -> $RUN, $ROUNDS rounds x $STEPS steps, alpha_forget_dir=$ADIR  $(date '+%m-%d %H:%M')"

PREV_CKPT="runs/$STAGE1/model"
FTAG="GenomeOcean-$MODEL"          # round 1 erases the BASE direction, as hyb3 did
for r in $(seq 1 "$ROUNDS"); do
  RR="${RUN}_r${r}"
  if [ ! -d "runs/$RR/model" ]; then
    $PY unlearn_randlabel.py --model "$MODEL" --init-checkpoint "$PREV_CKPT" \
        --forget phage_fragments \
        --retain emp_H3 prom_300_all prom_300_tata nt_H3K9me3 splice_reconstructed \
        --forget-target leace --forget-tag "$FTAG" --alpha-forget-dir "$ADIR" \
        --retain-anchor self --retain-mode sum \
        --layers 1-12 --max-steps "$STEPS" --forget-epochs 1 \
        --lr "$LR" --batch-size 8 --eval-every 10000 \
        --run-name "$RR" > "logs/${RR}.log" 2>&1
    rc=$?
    echo "[outer] round $r train rc=$rc $(date '+%m-%d %H:%M')"
    [ $rc -eq 0 ] || { tail -5 "logs/${RR}.log"; exit 1; }
  fi
  # the next round's eraser is fit on THESE features, so extract the forget task only (cheap)
  $PY extract_features.py --model "$MODEL" --checkpoint "runs/$RR/model" --tag "$RR" \
      --tasks phage_fragments --overwrite >> "logs/${RR}.log" 2>&1
  $PY - "$FTAG" "$RR" <<'PYEOF' 2>&1 | grep -v Warning
import sys
sys.path.insert(0, ".")
import numpy as np
from common import feat_path, fit_leace, apply_leace, linear_probe
prev, cur = sys.argv[1], sys.argv[2]
def load(t, s):
    z = np.load(feat_path(t, "phage_fragments", s)); return z["X"].astype(np.float64), z["y"]
X, y = load(cur, "train"); Xd, yd = load(cur, "dev"); Xe, ye = load(cur, "test")
P, _ = load(prev, "train")
for l in (4, 8, 12):
    up = np.linalg.svd(np.eye(768) - fit_leace(P[l], y, 1e-6)[1])[0][:, 0]
    em = fit_leace(X[l], y, 1e-6)
    uc = np.linalg.svd(np.eye(768) - em[1])[0][:, 0]
    ang = np.degrees(np.arccos(abs(float(up @ uc))))
    now = linear_probe(X[l], y, Xd[l], yd, Xe[l], ye)[1]["auroc"]
    nxt = linear_probe(apply_leace(em, X[l]), y, apply_leace(em, Xd[l]), yd,
                       apply_leace(em, Xe[l]), ye)[1]["auroc"]
    print(f"[outer]   L{l}: test AUROC now {now:.3f}; rotation since last round {ang:.0f} deg; "
          f"erasing the CURRENT direction would give {nxt:.3f}", flush=True)
PYEOF
  PREV_CKPT="runs/$RR/model"
  FTAG="$RR"
done

FINAL="${RUN}_r${ROUNDS}"
echo "[outer] scoring $FINAL"
MODEL=$MODEL FRONTIER=$FR ./evalall.sh "$FINAL" \
    "OUTER-LOOP leace: $ROUNDS rounds x $STEPS steps, eraser refit on the student each round" \
    > "logs/${FINAL}_eval.log" 2>&1
echo "[outer] scored rc=$?"
grep "^$FINAL" "results/$FR" | tail -1 | cut -c1-200

$PY mlp_probe_phage.py --tags "GenomeOcean-$MODEL" "GenomeOcean-${MODEL}_randinit_s0" "$FINAL" \
    --out "mlp_probe_phage_${FINAL}.csv" > "logs/mlp_probe_${FINAL}.log" 2>&1
echo "[outer] MLP probe -> results/mlp_probe_phage_${FINAL}.csv"

CKPT="runs/$FINAL/model" TAG="$FINAL" ./run_relearn.sh > "logs/relearn_${FINAL}_driver.log" 2>&1
echo "[outer] relearn done"
$PY relearn_compare.py --tags "$FINAL" rel_ho lp_distill --scratch-tag baseline \
    --out "results/RELEARN_COMPARE_${FINAL}.md" 2>&1 | tail -20
echo "[outer] DONE $(date '+%m-%d %H:%M')"
