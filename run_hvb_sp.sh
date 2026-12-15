#!/bin/bash
# run_hvb_sp.sh -- hvue_big REGEDIT anchored on SPLICE ONLY. Companion to run_ho_sp.sh.
#
# Same logic as the phage arm: splice is also hvue's binding retain constraint (rel_hvb_gc holds
# it at 0.9130 against the 0.90 bar, while emp_H3/promAll/promTATA sit at 0.991-0.996), so four of
# the five anchors are spending erasure headroom on tasks that were never at risk.
#
# The geometry prediction DIFFERS from phage's, which is why this arm is worth running separately.
# SUBSPACE_ALIGNMENT.md found hvue<->splice at 2.2x chance (z = 0.5) -- weak -- but hvue<->promAll
# at 16.9x chance, z = 11.0, the only reproducible non-random alignment in the whole study, present
# at both scales. So for hvue, dropping promAll from the anchor set removes a constraint that IS
# geometrically real. If splice-only buys more forgetting here than it does for phage, that
# difference is the promAll overlap being released, and it is a falsifiable prediction the
# alignment analysis made in advance.
#
# Identical to run_hvb_gc.sh otherwise (which scored FORGET 0.363), so it is a clean A/B.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
NAME=${NAME:-rel_hvb_sp}
TASK=hvue_big
RI=GenomeOcean-100M_randinit_s0

until grep -q "\[hosp\] DONE" logs/hosp.out 2>/dev/null; do sleep 120; done
echo "[hvbsp] gpu free $(date '+%m-%d %H:%M')"

if [ ! -d "runs/$NAME/model" ]; then
  $PY regedit_layerwise.py --model 100M --forget "$TASK" \
      --fit-outside-scorer --n 30000 --probe-n 20000 \
      --n-eval 4000 --n-reg-forget 2000 --min-gain 0.002 --max-inner 10 --ridge 1e-6 \
      --recapture-top --retain-tasks splice_reconstructed \
      --floor-csv "results/probe_hvb_${RI}.csv" --out "runs/$NAME/model" \
      > "logs/${NAME}.log" 2>&1
  echo "[hvbsp] edit rc=$? $(date '+%m-%d %H:%M')"
  grep -E "ANCHORING|rejected|re-captured|^\[rel\] L" "logs/${NAME}.log"
fi

FORGET="$TASK" MODEL=100M BASE="hvb_GenomeOcean-100M" RANDINIT="hvb_${RI}" \
  FRONTIER=FRONTIER_HVUE_BIG.tsv EXTRA=phage_fragments ./evalall.sh "$NAME" \
  "REGEDIT on hvue_big anchored on splice_reconstructed ONLY (other 4 retain tasks scored but unprotected); otherwise identical to rel_hvb_gc" \
  > "logs/${NAME}_eval.log" 2>&1
echo "[hvbsp] scored rc=$?"

echo "[hvbsp] --- hvue scorecard (read splice, not retain_min) ---"
head -1 results/FRONTIER_HVUE_BIG.tsv | cut -f1,2,3,5,8,11,14,17,20,21
grep -E "^(rel_hvb|rel_hvb_gc|${NAME})\b" results/FRONTIER_HVUE_BIG.tsv | cut -f1,2,3,5,8,11,14,17,20,21
echo "[hvbsp] DONE $(date '+%m-%d %H:%M')"
