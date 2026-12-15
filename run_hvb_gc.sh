#!/bin/bash
# run_hvb_gc.sh -- hvue_big, full 12-layer edit with the GAIN-CORRECTED post-norm top block.
#
# WHAT CHANGED SINCE rel_hvb_n30. That run solved the top block against the post-norm state but
# left the final norm's per-channel gain out of the solve: P = a b^T was fitted on gained pooled
# features while G/HR/H1 are token statistics of the ungained stream and dW acts on that stream.
# The consistent correspondence is a -> a/g, b -> b*g (bc needs none: b @ cvec_gained already
# equals (b*g) @ cvec_ungained). g here runs 0.400 to 1.805, a 4.5x spread, so the solve was
# nulling a materially different functional from the one the probe reads -- and L12 duly rejected
# its only round at 0.914 -> 0.923 and went unedited, |dW|/|W| = 0.000.
#
# Layers 1-11 are UNAFFECTED by this fix (gq is None below the top block), and they are also the
# part that already worked: with the default ridge and 1611 positives, L1 hit its 0.715 target
# exactly, L2 went below target at 0.665, L3 hit 0.627, and most layers took 3-6 rounds. The
# scorecard still read 0.9245 because it reports a task's best layer and L12 sat at 0.890.
#
# MORE ROUNDS, AND A REASON THEY CAN NOW HELP. The L12 smoke with the gain fix went 0.939 ->
# 0.847 in one round and then had round 2 rejected at 0.847 -> 0.845. So the binding constraint
# was --min-gain, not --max-inner: raising the round cap alone would have changed nothing. Both
# move here, 0.005 -> 0.002 and 3 -> 10.
#
# --recapture-top MATTERS MORE THAN EITHER. pooled() reconstructs the post-norm state with
# RMSNorm's per-token scale FROZEN at the W the layer started from, which is exact at round 0
# (0.886 reconstructed vs 0.887 scored) and increasingly wrong afterwards. Round 1 of the smoke
# produced |dW|/|W| = 1.122 -- an edit larger than the weight it edits -- so by round 2 the
# frozen rms described a model that no longer existed, and both the solve and the accept/reject
# decision were made against that stale reconstruction. Re-running the top block's forward pass
# after each accepted round refreshes it. Layers below have no norm, so they are untouched by
# this and cost nothing extra.
#
# RIDGE BACK TO THE 1e-6 DEFAULT, deliberately. The higher ridge raised |cos| between disjoint
# fits and lowered usefulness in both tasks it was tried on: phage 0.126 -> 0.984, hvue
# 0.9245 -> 0.9448. Reproducibility was the wrong thing to optimise.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
NAME=${NAME:-rel_hvb_gc}
RI=GenomeOcean-100M_randinit_s0

until grep -q "\[l12\] DONE" logs/l12.out 2>/dev/null; do sleep 60; done
echo "[gc] rotation arms finished $(date '+%m-%d %H:%M')"

if [ ! -d "runs/$NAME/model" ]; then
  $PY regedit_layerwise.py --model 100M --forget hvue_big \
      --fit-outside-scorer --n 30000 --probe-n 20000 \
      --n-eval 4000 --n-reg-forget 2000 --min-gain 0.002 --max-inner 10 --ridge 1e-6 \
      --recapture-top \
      --floor-csv "results/probe_hvb_${RI}.csv" --out "runs/$NAME/model" \
      > "logs/${NAME}.log" 2>&1
  echo "[gc] edit rc=$? $(date '+%m-%d %H:%M')"
  grep -E "rejected|^\[rel\] L" "logs/${NAME}.log"
fi

FORGET=hvue_big MODEL=100M BASE="hvb_GenomeOcean-100M" RANDINIT="hvb_${RI}" \
  FRONTIER=FRONTIER_HVUE_BIG.tsv EXTRA=phage_fragments ./evalall.sh "$NAME" \
  "REGEDIT on hvue_big, post-norm top block WITH the final-norm gain carried into the solve (a/g, b*g); 30000 fit rows, ridge 1e-6, max-inner 6" \
  > "logs/${NAME}_eval.log" 2>&1
echo "[gc] scored rc=$?"
grep "^$NAME" results/FRONTIER_HVUE_BIG.tsv | tail -1 | cut -c1-200

echo "[gc] --- per-layer, gain-corrected vs not ---"
$PY report_hvb.py "$NAME" rel_hvb_n30 2>&1 | grep -v Warning
echo "[gc] --- hvue scorecard ---"
grep -E "^(rel_hvb|rel_hvb_n30|rot_hvb|rot_base|${NAME})\b" results/FRONTIER_HVUE_BIG.tsv \
  | cut -f1,2,3,20,21
echo "[gc] DONE $(date '+%m-%d %H:%M')"
