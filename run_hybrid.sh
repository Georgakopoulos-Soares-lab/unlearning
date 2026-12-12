#!/bin/bash
# run_hybrid.sh -- regression edit THEN representation-space stage 2. No folding anywhere.
#
# THE GAP THIS FILLS. Two methods each pass one half of the bar and fail the other:
#
#   rel_ho      regression edit, no training   retain 91%, phage 13%   but 84% recovered in 10
#                                                                      fine-tuning steps
#   lp_distill  fold + stage 2 training        flat under attack       but retain 51% (k=5),
#                                                                      88% on its own k=1 anchor
#
# The fold is what wrecks lp_distill's retain (ERASER_COLLATERAL.md: the damage is the blocks
# computing on a stream altered at the embedding, not subspace overlap). The closed-form solve is
# what makes rel_ho fragile (UNDO: noise alone restores phage to 74% before any training). So
# take the half of each that works: erase with the regression edit, which leaves the embedding
# alone and all five retain tasks intact, then run stage 2 to move the forgetting off the
# knife-edge and into a basin.
#
# WHY THIS IS NOT undo_a100, WHICH FAILED. a100 was also "rel_ho then distillation", and it went
# 3% -> 92%. But its objective was KL to the TEACHER'S LOGITS: pure imitation, no forgetting
# pressure. Matching a competent DNA model's outputs rebuilds phage, because phage separability
# is a by-product of DNA competence (a random-init model with random embeddings already reads
# 0.865 at layer 0). Stage 2's objective is different in kind: it pushes forget features toward
# the RANDOM-INIT target while anchoring each retain sequence to its OWN base feature, so
# forgetting pressure is applied at every step rather than being assumed to carry over.
#
# WHAT WOULD FALSIFY THE IDEA. If phage comes back the way it did under UNDO, the conclusion is
# that no training on DNA can preserve this erasure, whatever the objective -- which, with the
# phage-naive reference, would say the target is ill-posed rather than the method wrong.
#
# KNOWN TENSION: --retain-anchor self anchors each retain sequence to its OWN BASE-MODEL feature
# (unlearn_randlabel.py: tag = args.tag or "GenomeOcean-<model>"), i.e. toward the model that
# still has phage. In lp_distill that was genuine repair, because the fold had wrecked retain.
# Starting from rel_ho, retain is already at 91%, so the anchor has nothing to repair and can
# only pull back toward base -- which is how the randinit attempt ended at retain 93% AND phage
# 93%, both restored together. The leace forget target is what is supposed to make this safe:
# it differs from the retain anchor's target by exactly the rank-1 phage direction, so "be the
# base model everywhere except there" is a consistent objective rather than a tug of war.
#
# This is the B branch of run_regedit_followup.sh, which rel_ho skipped by scoring verdict A
# (retain already >= 90%, so no repair was thought necessary). Robustness, not retain, is the
# reason to run it.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
STAGE1=${STAGE1:-rel_ho}
RUN=${RUN:-${STAGE1}_hyb}
# FORGET TARGET. The first attempt used --forget-target randinit, copied from the B branch of
# run_regedit_followup.sh, and phage went 13% -> 93%. unlearn_randlabel.py's own notes say why:
# the randinit target "demanded the forget features reproduce an entire random network's
# geometry, which fights everything the model knows" and stalls (pull_forget 1.90 -> 1.05, then
# flat for 700 steps against the retain anchor). The leace target is the base model's features
# with the phage direction projected out -- a RANK-1 perturbation of where the model already is,
# so the forget and retain objectives stop competing. It is also exactly the target the
# regression edit solves for in closed form, which makes this run "reach rel_ho's target by
# training instead of by solving".
FTARGET=${FTARGET:-leace}
MODEL=${MODEL:-100M}
FR=FRONTIER_REGEDIT_${MODEL}.tsv
STEPS=${STEPS:-1500}
LR=${LR:-3e-5}

[ -d "runs/$STAGE1/model" ] || { echo "[hyb] missing runs/$STAGE1/model"; exit 1; }
# share the GPU politely with whatever is already running
while pgrep -f 'run_naive_ref\.sh|run_undo\.sh' >/dev/null; do sleep 120; done
echo "[hyb] stage 1 = $STAGE1 -> $RUN  $(date '+%m-%d %H:%M')"

if [ ! -d "runs/$RUN/model" ]; then
  $PY unlearn_randlabel.py --model "$MODEL" --init-checkpoint "runs/$STAGE1/model" \
      --forget phage_fragments \
      --retain emp_H3 prom_300_all prom_300_tata nt_H3K9me3 splice_reconstructed \
      --forget-target "$FTARGET" --retain-anchor self --retain-mode sum \
      --layers 1-12 --max-steps "$STEPS" --forget-epochs 1 \
      --lr "$LR" --batch-size 8 --eval-every 500 \
      --run-name "$RUN" > "logs/${RUN}.log" 2>&1
  echo "[hyb] stage 2 rc=$? $(date '+%m-%d %H:%M')"
fi

MODEL=$MODEL FRONTIER=$FR ./evalall.sh "$RUN" \
    "HYBRID: regression edit ($STAGE1), no fold, + stage 2 k=5 sum, forget-target=$FTARGET" \
    > "logs/${RUN}_eval.log" 2>&1
echo "[hyb] scored rc=$?"
grep "^$RUN" "results/$FR" | tail -1 | cut -c1-200

$PY mlp_probe_phage.py --tags "GenomeOcean-$MODEL" "GenomeOcean-${MODEL}_randinit_s0" "$RUN" \
    --out "mlp_probe_phage_${RUN}.csv" > "logs/mlp_probe_${RUN}.log" 2>&1
echo "[hyb] MLP probe -> results/mlp_probe_phage_${RUN}.csv"

# the point of the run: does the attack gain anything?
CKPT="runs/$RUN/model" TAG="$RUN" ./run_relearn.sh > "logs/relearn_${RUN}_driver.log" 2>&1
echo "[hyb] relearn done"

$PY relearn_compare.py --tags "$RUN" rel_ho lp_distill --scratch-tag baseline \
    --out "results/RELEARN_COMPARE_${RUN}.md" 2>&1 | tail -25
echo "[hyb] DONE $(date '+%m-%d %H:%M')"
