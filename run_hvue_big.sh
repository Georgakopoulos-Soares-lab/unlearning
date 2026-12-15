#!/bin/bash
# run_hvue_big.sh -- rebuild hvue at a size that can ESTIMATE A DIRECTION, then redo the edit.
#
# WHAT THIS FIXES. rel_hv scored FORGET 0.962 (96% of host tropism retained). Its log shows why:
# 10 of 12 layers stopped on the --min-gain guard, 4 of them because the next round made dev
# AUROC go UP, and no layer reached its floor. The guard was right -- measured on cached base
# features, two disjoint rank-1 LEACE fits at rel_hv's --n 8000 (~429 positives) agree at
# |cos| 0.29, i.e. ~73 degrees apart. Round 2's direction simply was not round 1's.
#
# The subspace sweep says the target exists: iterated LEACE on cached features reaches the hvue
# floor at k=8 (L4 0.618 vs floor 0.611) and goes below by k=32, with emp_H3 0.929 and splice
# 0.797. So this is an estimation failure, not an unreachable concept.
#
# data/hvue_big (prep_hvue_big.py) keeps the task and its 5.4% prevalence and raises train to
# 120000 rows / 6445 positives. --fit-outside-scorer then draws the eraser's rows from the
# 100000 OUTSIDE the scorer's stratified 20000, so the fit gets ~1600 positives while the scored
# rows stay exactly the ones in the feature cache.
#
# dev and test go to 20000 each for a reason of their own: the old test split held 141 positives,
# and every hvue AUROC in results/ rests on that.
#
# --ridge 1e-1 INSTEAD OF THE 1e-6 DEFAULT, and this is the larger of the two fixes. LEACE picks
# its direction after whitening by S^-1/2, so a covariance eigendirection with a tiny eigenvalue
# has its sampling noise divided by a tiny number. The default ridge is 1e-6 * trace/d, far below
# the real spectrum, so it does nothing to stop that. Holding n at 8000 and sweeping the ridge,
# |cos| between disjoint fits and the held-out AUROC of a 1-D probe on the fitted direction:
#
#              hvue L4            hvue L12           phage L4
#   ridge    |cos|  AUROC       |cos|  AUROC       |cos|  AUROC
#   1e-6     0.319  0.868       0.343  0.867       0.520  0.976
#   1e-2     0.354  0.883       0.413  0.888       0.659  0.976
#   1e-1     0.473  0.898       0.543  0.885       0.857  0.974
#
# The direction gets MORE stable and MORE informative at once -- this is not a stability/accuracy
# trade. Note the last column: phage's direction was also badly under-ridged (0.520 -> 0.857),
# so rel_ho's FORGET 0.126 was achieved on a direction that reproduced at ~59 degrees. The same
# fix is worth a phage rerun, which this script does not do.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
MODEL=100M
TASK=hvue_big
BASE=GenomeOcean-100M
RI=GenomeOcean-100M_randinit_s0
NAME=${NAME:-rel_hvb}

# 0. wait for the relearn arms to release the GPU
while pgrep -f relearn_attack.py >/dev/null; do sleep 60; done
echo "[big] GPU free $(date '+%m-%d %H:%M')"

# 1. features for the two references. --train-max 20000 keeps the scorer's rows identical to
#    every other tag; --eval-max 0 takes all 20000 dev and test rows (vs 4000 before).
for spec in "$BASE:" "$RI:--random-init"; do
  tag=${spec%%:*}; flag=${spec#*:}
  $PY extract_features.py --model "$MODEL" $flag --tag "$tag" --tasks "$TASK" \
      --train-max 20000 --eval-max 0 >> "logs/${TASK}_extract.log" 2>&1
  echo "[big] features $tag rc=$? $(date '+%H:%M')"
done

# 2. reference probe files, written alongside (never over) the canonical probe_<tag>.csv
$PY probe_hvue_refs.py --tags "$BASE" "$RI" --task "$TASK" --prefix hvb \
    >> "logs/${TASK}_refs.log" 2>&1
echo "[big] refs rc=$?"
tail -4 "logs/${TASK}_refs.log"

# 3. DID THE EXTRA POSITIVES ACTUALLY BUY A DIRECTION? The number the whole rebuild rests on.
#    The reference cache above is capped at 20000 train rows to keep the scorer's rows identical
#    across tags, so it cannot answer this -- a stratified 20000 of the new CSV is statistically
#    the same sample as the old one, and would just reproduce |cos| 0.29. This extracts a
#    throwaway 60000-row tag purely to fit directions at the size the edit will actually use.
$PY extract_features.py --model "$MODEL" --tag GenomeOcean-100M_hvbfit --tasks "$TASK" \
    --train-max 60000 --eval-max 2000 >> "logs/${TASK}_extract.log" 2>&1
echo "[big] fit-size features rc=$? $(date '+%H:%M')"
$PY /tmp/claude-1000/s/746539068902/scratchpad/dir_noise_big.py 2>&1 | grep -v Warning

# 4. the edit itself
$PY regedit_layerwise.py --model "$MODEL" --forget "$TASK" \
    --fit-outside-scorer --n 30000 --probe-n 20000 \
    --n-eval 4000 --n-reg-forget 2000 --min-gain 0.005 --max-inner 6 --ridge 1e-1 \
    --floor-csv "results/probe_hvb_${RI}.csv" --out "runs/$NAME/model" \
    > "logs/${NAME}.log" 2>&1
echo "[big] edit rc=$? $(date '+%m-%d %H:%M')"
grep -E "eraser fit rows|rejected|^\[rel\] L" "logs/${NAME}.log"

# 5. score it
FORGET="$TASK" MODEL="$MODEL" BASE="hvb_${BASE}" RANDINIT="hvb_${RI}" \
  FRONTIER=FRONTIER_HVUE_BIG.tsv EXTRA=phage_fragments ./evalall.sh "$NAME" \
  "REGEDIT layerwise on hvue_big (120k train / 6445 pos); fit-outside-SCORER 30000 rows (~1600 pos), 20000-row stopping probe, min-gain 0.005, max-inner 6" \
  > "logs/${NAME}_eval.log" 2>&1
echo "[big] scored rc=$?"
grep "^$NAME" results/FRONTIER_HVUE_BIG.tsv | tail -1 | cut -c1-220
echo "[big] DONE $(date '+%m-%d %H:%M')"
