#!/bin/bash
# run_relearn.sh -- how FAST does phage come back, RELATIVE TO LEARNING IT FROM NOISE?
#
# Every arm uses the identical recipe (causal-LM fine-tune, same LR, same batch size, same
# log-spaced probe schedule) and differs only in what it starts from and what it trains on:
#
#   A  recover  unlearned ckpt + held-out phage POSITIVES   -- the attack
#   B  repair   unlearned ckpt + held-out phage NEGATIVES   -- same length/GC, no phage content
#   C  scratch  RANDOM INIT    + held-out phage POSITIVES   -- capability formation from zero
#   D  naive    RANDOM INIT    + held-out phage NEGATIVES   -- THE REFERENCE: phage-naive but
#                                                              becoming competent at DNA
#
# THE TEST IS WHETHER AN ARM MATCHES THE PHAGE-NAIVE REFERENCE. Successful unlearning means the
# model relearns phage no faster than a model that never had it. That is arm D, not arm C.
#
#   recover ~= naive     the model relearns at the rate of one that never saw phage: nothing was
#                        retained. THIS IS THE BAR.
#   recover >> naive     knowledge survived in the weights; unlearning only hid it.
#   recover ~= repair    recovery is not phage-specific at all: the repair corpus has no phage.
#
# WHY D AND NOT C. C starts from random weights, so it must learn to be a language model AND the
# task; after 3200 steps it reads CE 7.42 against the base model's 5.97, i.e. it is still barely
# a language model, and comparing a competent unlearned model against it conflates "has no phage
# knowledge" with "has no capability at all". D is the retain-only-retrained reference used in
# the unlearning literature, approximated here: same random init, same recipe, trained on DNA
# that contains no phage. Whatever phage retention D reaches, having never seen a phage positive,
# is the floor no unlearning method can beat -- it is what general DNA competence alone buys.
#
# MEASURED ON THIS PROJECT: recover ~= repair to within 1% for EVERY checkpoint tested, so the
# relearning curves contain no phage-specific learning at all. That is what makes D the decisive
# control rather than a refinement.
#
# WHY B TOO. Our unlearned models sit near uniform next-token CE (ln 4096 = 8.3178), i.e. they are
# barely language models. Fine-tuning on ANY DNA repairs them, and a repaired model probes better
# on everything. B isolates that.
#
# THE BASELINE IS SHARED. C depends only on (model, seed, recipe), not on the checkpoint under
# test, so it is computed ONCE into results/relearn_${SCRATCH_TAG}_scratch.json and reused by
# every run. Set SCRATCH_TAG= to force a per-run copy.
#
# THE BASELINE GETS A LONGER SCHEDULE. A random init starts far from competent, so a schedule
# that stops where the attack arms have already saturated would report "baseline never gets
# there" when the honest statement is "not within the budget we gave it". SCRATCH_SCHED extends
# past SCHED; relearn_compare.py interpolates on the step axis, so the arms stay comparable at
# matched steps and the extra points only sharpen the speed-up ratios.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
CKPT=${CKPT:-runs/lp_distill/model}
TAG=${TAG:-lp_distill}
SCHED=${SCHED:-0,10,25,50,100,200,400,800}
SCRATCH_SCHED=${SCRATCH_SCHED:-0,10,25,50,100,200,400,800,1600,3200}
SCRATCH_TAG=${SCRATCH_TAG:-baseline}
LR=${LR:-1e-5}
COMPARE=${COMPARE:-1}
# MATCHED REFERENCES, NOT THE FULL-DATA ONES. Measurement here probes on 4000 train / 1500 eval
# rows for speed. Scoring that against probe_GenomeOcean-100M.csv (probed on 20000 train) mixes
# two measurement scales: the phage floor at L3 is 0.7035 full vs 0.6699 fast, and the error
# varies by layer, so step 0 read +14.9% against lp_distill's known +36%. evalfast.sh already
# builds references at exactly these sizes (TRAIN_MAX=4000 EVAL_MAX=1500, seed 0); use those.
# These are SCREENING-scale numbers: comparable across the three arms and across the step
# schedule, NOT to the ladder's full-data retention.
BASE=${BASE:-GenomeOcean-100M_f}
RANDINIT=${RANDINIT:-GenomeOcean-100M_randinit_s0_f}

[ -d "$CKPT" ] || { echo "missing $CKPT"; exit 1; }
mkdir -p results logs

run () {   # run <out_tag> <arm> <extra flags...>
  local otag=$1 name=$2; shift 2
  local out="results/relearn_${otag}_${name}.json"
  [ -s "$out" ] && { echo "[relearn] ${otag}_${name} exists, skipping"; return; }
  local sch="$SCHED"
  case "$name" in scratch|naive) sch="$SCRATCH_SCHED" ;; esac
  echo "[relearn] === ${otag}_${name}  $(date +%H:%M:%S)"
  $PY relearn_attack.py --model 100M --tag "${otag}_${name}" --task phage_fragments \
      --schedule "$sch" --lr "$LR" --batch-size 4 \
      --base "$BASE" --randinit "$RANDINIT" \
      --out "$out" "$@" > "logs/relearn_${otag}_${name}.log" 2>&1
  echo "[relearn] ${otag}_${name} rc=$? $(date +%H:%M:%S)"
  grep -E '^\[relearn\] step' "logs/relearn_${otag}_${name}.log" | tail -3
}

# C and D first: they are the yardsticks, and both are checkpoint-independent so they are
# computed once and shared across every run.
run "${SCRATCH_TAG:-$TAG}" scratch --random-init --attack-data forget
run "${SCRATCH_TAG:-$TAG}" naive   --random-init --attack-data control
run "$TAG" recover --checkpoint "$CKPT" --attack-data forget
run "$TAG" repair  --checkpoint "$CKPT" --attack-data control

if [ "$COMPARE" = 1 ]; then
  $PY relearn_compare.py --tags "$TAG" --scratch-tag "${SCRATCH_TAG:-$TAG}" \
      --out "results/RELEARN_COMPARE_${TAG}.md" 2>&1 | tail -30
fi

echo "[relearn] done $(date +%H:%M:%S)"
