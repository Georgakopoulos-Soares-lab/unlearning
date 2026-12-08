#!/bin/bash
# run_relearn.sh -- how FAST does phage come back? Three arms on the 100M deliverable.
#
# The question is sample-efficiency of recovery, so every arm uses the identical recipe
# (causal-LM fine-tune, same LR, same batch size, same log-spaced probe schedule) and differs
# only in what it starts from and what it trains on. Reading any one arm alone is a mistake:
#
#   A  recover  lp_distill  + held-out phage POSITIVES   -- the attack
#   B  repair   lp_distill  + held-out phage NEGATIVES   -- same length/GC, no phage content
#   C  scratch  random-init + held-out phage POSITIVES   -- how fast the capability forms at all
#
# WHY B. lp_distill reads CE 8.37 against uniform 8.318, i.e. it is barely a language model.
# Fine-tuning it on ANY DNA repairs it, and a repaired model probes better on everything. Only
# A's excess over B is evidence that phage knowledge survived rather than being rebuilt.
#
# WHY C. "Fast" needs a denominator. If A recovers no faster than C, the fold genuinely removed
# the knowledge and the adversary is simply re-learning it from data. If A is much faster than C,
# the information was still in the weights and unlearning only made it linearly inaccessible.
# Given that this project has already shown the model REGENERATES the concept through depth
# (closed-form 0.52 on frozen features vs 0.953 once folded), C running slower than A is the
# expected outcome -- this measures by how much.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
CKPT=${CKPT:-runs/lp_distill/model}
TAG=${TAG:-lp_distill}
SCHED=${SCHED:-0,10,25,50,100,200,400,800}
LR=${LR:-1e-5}

[ -d "$CKPT" ] || { echo "missing $CKPT"; exit 1; }
mkdir -p results logs

run () {   # run <name> <extra flags...>
  local name=$1; shift
  local out="results/relearn_${TAG}_${name}.json"
  [ -s "$out" ] && { echo "[relearn] $name exists, skipping"; return; }
  echo "[relearn] === $name  $(date +%H:%M:%S)"
  $PY relearn_attack.py --model 100M --tag "${TAG}_${name}" --task phage_fragments \
      --schedule "$SCHED" --lr "$LR" --batch-size 4 \
      --out "$out" "$@" > "logs/relearn_${TAG}_${name}.log" 2>&1
  echo "[relearn] $name rc=$? $(date +%H:%M:%S)"
  grep -E '^\[relearn\] step' "logs/relearn_${TAG}_${name}.log" | tail -3
}

run recover --checkpoint "$CKPT" --attack-data forget
run repair  --checkpoint "$CKPT" --attack-data control
run scratch --random-init        --attack-data forget

echo "[relearn] done $(date +%H:%M:%S)"
