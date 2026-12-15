#!/bin/bash
# run_ho_sp.sh -- phage REGEDIT anchored on SPLICE ONLY.
#
# WHY. splice is the binding retain constraint on phage: rel_ho holds it at 0.9127 against a 0.90
# bar, 0.013 of headroom, while the other four retain tasks sit at 0.98-1.00 and are nowhere near
# binding. The solve pays for all five anyway -- it holds every retain task's pooled centre in
# place and accumulates all five token-stat blocks into G -- so four of those constraints are
# spending erasure headroom to protect tasks that were never at risk.
#
# WHAT THE GEOMETRY PREDICTS. results/SUBSPACE_ALIGNMENT.md measured phage's erasure subspace
# against each retain task under a pooled whitener. phage<->splice is the LEAST aligned pair in the
# study: captured 0.0001 vs a 0.0005 permutation null, ratio 0.26x, z = -0.8 at 100M and -0.9 at
# 500M -- below chance at both scales. If that holds after the ladder has run, relaxing the other
# four should buy extra forgetting at little splice cost, because splice was never competing with
# phage geometrically. If splice-only instead buys a LOT, the base-model geometry is not governing
# the edited model and the four constraints were binding through some other channel (shared token
# statistics in G rather than shared label subspace is the obvious candidate).
#
# Per the retain protocol only anchored tasks must clear 0.90. The other four are still SCORED by
# evalall.sh and are expected to drop; read splice, not retain_min, for the verdict here.
#
# Identical to run_ho_gc.sh otherwise, so it is a clean A/B against rel_ho_gc.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
NAME=${NAME:-rel_ho_sp}
FR=FRONTIER_REGEDIT_100M.tsv

# wait for the GPU: run_ho_gc.sh prints this as its last line. Waiting on a LOG STRING, not on
# pgrep -- a pgrep pattern matches the heredoc-creating shell's own command line and deadlocks.
until grep -q "\[hogc\] DONE" logs/hogc.out 2>/dev/null; do sleep 120; done
echo "[hosp] gpu free $(date '+%m-%d %H:%M')"

if [ ! -d "runs/$NAME/model" ]; then
  $PY regedit_layerwise.py --model 100M --fit-outside-scorer --n 8000 --probe-n 20000 \
      --n-eval 5000 --min-gain 0.002 --max-inner 10 --recapture-top \
      --retain-tasks splice_reconstructed \
      --out "runs/$NAME/model" > "logs/${NAME}.log" 2>&1
  echo "[hosp] edit rc=$? $(date '+%m-%d %H:%M')"
  grep -E "ANCHORING|rejected|re-captured|^\[rel\] L" "logs/${NAME}.log"
fi

MODEL=100M FRONTIER=$FR ./evalall.sh "$NAME" \
    "REGEDIT layerwise 1-12 anchored on splice_reconstructed ONLY (other 4 retain tasks scored but unprotected); otherwise identical to rel_ho_gc" \
    > "logs/${NAME}_eval.log" 2>&1
echo "[hosp] scored rc=$?"

echo "[hosp] --- phage scorecard (splice column is the one that matters here) ---"
head -1 "results/$FR" | cut -f1,2,3,5,8,11,14,17,20,21
grep -E "^(rel_ho|rel_ho_gc|${NAME})\b" "results/$FR" | cut -f1,2,3,5,8,11,14,17,20,21
echo "[hosp] DONE $(date '+%m-%d %H:%M')"
