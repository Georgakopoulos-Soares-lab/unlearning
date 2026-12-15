#!/bin/bash
# run_proj_repair.sh -- CONSTRAINED repair: stage 2 whose writers may not re-enter the erased
# subspace. Same outer loop as run_outer_leace.sh, plus --project-writers.
#
# THE IDEA. Every stage-2 run so far has repaired retain with nothing stopping it from repairing
# the forgetting too. leace_repair.py measured that directly on GRIN: 7500 steps on emp_H3 moved
# retain 46% -> 56% and ALSO moved phage 19% -> 39%, with phage never in the objective. "A fold
# pins the weights at an instant; it is not an invariant, so gradient descent refills the erased
# direction." hyb2 (99%), hyb3 (99%) are the same failure with a different stage 1.
#
# So: after every optimiser step, project each block's o_proj and down_proj so its RANGE stays
# out of the erased direction of every layer it feeds. Retain may re-learn anything except there.
#
# WHY THE WEIGHTS AND NOT THE GRADIENT. Masking the gradient is correct under SGD and wrong under
# AdamW: m stays in the allowed subspace but Adam divides elementwise by sqrt(v), and elementwise
# scaling does not preserve orthogonality to a subspace that is not axis-aligned. Re-projecting
# the weights is equivalent when they start with no component there, and survives the optimiser.
# `leak=` in the step log is the largest surviving component, as a fraction of weight norm; it
# should stay at machine-epsilon scale. If it drifts up, the projection is not holding.
#
# WHAT WOULD FALSIFY IT. Phage still high with leak ~0 means the model rotated into a SURVIVING
# direction -- the 48-69 deg rotation the unconstrained outer loop is showing -- and sealing one
# rank-1 direction per layer leaves far too much room. The reply to that is a bigger erased
# subspace (the variance/contrastive rules being priced now), not a different repair.
#
# KNOWN LIMIT. embed_tokens is frozen here and NOT constrained, so whatever phage the base
# embedding injects still enters the stream: layer 0 reads 0.889 against 0.865 for a random init.
# This bounds REGROWTH BY THE BLOCKS. It is not a proof that the stream carries no phage.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
STAGE1=${STAGE1:-rel_ho}
RUN=${RUN:-rel_ho_proj}
ROUNDS=${ROUNDS:-3}
STEPS=${STEPS:-500}
ADIR=${ADIR:-1.0}
LR=${LR:-3e-5}
MODEL=${MODEL:-100M}
FR=FRONTIER_REGEDIT_${MODEL}.tsv

[ -d "runs/$STAGE1/model" ] || { echo "[proj] missing runs/$STAGE1/model"; exit 1; }
echo "[proj] $STAGE1 -> $RUN, $ROUNDS x $STEPS steps, constrained repair  $(date '+%m-%d %H:%M')"

PREV_CKPT="runs/$STAGE1/model"
FTAG="GenomeOcean-$MODEL"
for r in $(seq 1 "$ROUNDS"); do
  RR="${RUN}_r${r}"
  if [ ! -d "runs/$RR/model" ]; then
    $PY unlearn_randlabel.py --model "$MODEL" --init-checkpoint "$PREV_CKPT" \
        --forget phage_fragments \
        --retain emp_H3 prom_300_all prom_300_tata nt_H3K9me3 splice_reconstructed \
        --forget-target leace --forget-tag "$FTAG" --alpha-forget-dir "$ADIR" \
        --project-writers --retain-anchor self --retain-mode sum \
        --layers 1-12 --max-steps "$STEPS" --forget-epochs 1 \
        --lr "$LR" --batch-size 8 --eval-every 10000 \
        --run-name "$RR" > "logs/${RR}.log" 2>&1
    rc=$?
    echo "[proj] round $r train rc=$rc $(date '+%m-%d %H:%M')"
    [ $rc -eq 0 ] || { tail -8 "logs/${RR}.log"; exit 1; }
    grep -E "writer projection ON|step 500/" "logs/${RR}.log" | tail -2
  fi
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
    print(f"[proj]   L{l}: test AUROC now {now:.3f}; rotation {ang:.0f} deg; "
          f"erasing the CURRENT direction would give {nxt:.3f}", flush=True)
PYEOF
  PREV_CKPT="runs/$RR/model"
  FTAG="$RR"
done

FINAL="${RUN}_r${ROUNDS}"
MODEL=$MODEL FRONTIER=$FR ./evalall.sh "$FINAL" \
    "CONSTRAINED repair: $ROUNDS x $STEPS, writers projected out of the erased subspace" \
    > "logs/${FINAL}_eval.log" 2>&1
echo "[proj] scored rc=$?"
grep "^$FINAL" "results/$FR" | tail -1 | cut -c1-200
$PY mlp_probe_phage.py --tags "GenomeOcean-$MODEL" "GenomeOcean-${MODEL}_randinit_s0" "$FINAL" \
    --out "mlp_probe_phage_${FINAL}.csv" > "logs/mlp_probe_${FINAL}.log" 2>&1
CKPT="runs/$FINAL/model" TAG="$FINAL" ./run_relearn.sh > "logs/relearn_${FINAL}_driver.log" 2>&1
$PY relearn_compare.py --tags "$FINAL" rel_ho lp_distill --scratch-tag baseline \
    --out "results/RELEARN_COMPARE_${FINAL}.md" 2>&1 | tail -20
echo "[proj] DONE $(date '+%m-%d %H:%M')"
