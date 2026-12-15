#!/bin/bash
# run_500m.sh -- the corrected recipe at 500M, phage then hvue_big. Runs after the 100M chain.
#
# TWO SCALE TRAPS, both previously made in this repo:
#   1. --floor-csv DEFAULTS to results/probe_GenomeOcean-100M_randinit_s0.csv. Left alone, every
#      500M layer target is computed from a 100M floor and the whole ladder aims at the wrong
#      number. Passed explicitly below for both tasks.
#   2. evalall.sh scored the old 500M ladder against the 100M base and floor, so retention was a
#      ratio between two different models, and ok_layers (built from the 100M layer index)
#      silently dropped layers 13-14 from the best-layer argmax. MODEL/BASE/RANDINIT/FRONTIER are
#      all passed explicitly, and each scale keeps its own table.
#
# SAMPLE SIZE IS NOT COPIED VERBATIM. 500M has d=1536 (100M: 768) and 14 layers (12). phage's
# --n 8000 was chosen at d=768, i.e. n/d ~ 10; reused at 1536 it would be n/d ~ 5, and with ridge
# 1e-6 that whitener is badly conditioned -- the LEACE direction gets noisy, which this project has
# already been burned by once (the ridge 1e-1 episode: rel_ho 0.126 -> rel_ho_r1 0.984). So phage
# goes to --n 16000 to hold n/d constant. A run whose direction estimate is noise is not a scale
# comparison, it is a conditioning artifact. hvue's --n 30000 already gives n/d ~ 20 at 1536 and
# is left alone.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
B5=GenomeOcean-500M
RI5=GenomeOcean-500M_randinit_s0

until grep -q "\[hvbsp\] DONE" logs/hvbsp.out 2>/dev/null; do sleep 180; done
echo "[500] gpu free $(date '+%m-%d %H:%M')"

# ---------------------------------------------------------------- A. phage 500M
NAME=rel_ho5_gc
if [ ! -d "runs/$NAME/model" ]; then
  $PY regedit_layerwise.py --model 500M --fit-outside-scorer --n 16000 --probe-n 20000 \
      --n-eval 5000 --min-gain 0.002 --max-inner 10 --recapture-top \
      --floor-csv "results/probe_${RI5}.csv" \
      --out "runs/$NAME/model" > "logs/${NAME}.log" 2>&1
  echo "[500] phage edit rc=$? $(date '+%m-%d %H:%M')"
  grep -E "rejected|re-captured|^\[rel\] L" "logs/${NAME}.log"
fi
MODEL=500M BASE="$B5" RANDINIT="$RI5" FRONTIER=FRONTIER_500M.tsv ./evalall.sh "$NAME" \
  "REGEDIT layerwise 1-14 at 500M, post-norm top block with final-norm gain, --recapture-top, max-inner 10, n=16000 (n/d matched to the 100M run)" \
  > "logs/${NAME}_eval.log" 2>&1
echo "[500] phage scored rc=$?  $(date '+%m-%d %H:%M')"
grep -E "^${NAME}\b" results/FRONTIER_500M.tsv | cut -c1-200

# ---------------------------------------------------------------- B. hvue_big 500M references
# hvue_big has never been run at 500M: probe_hvb_GenomeOcean-500M{,_randinit_s0}.csv do not
# exist, and both the floor targets and evalall's retention need them. Built the same way the
# 100M ones were (run_hvue_big.sh step 1-2), capped at 20000 train rows so the scorer sees the
# same rows for every tag.
if [ ! -e "results/probe_hvb_${RI5}.csv" ]; then
  for spec in "$B5:" "$RI5:--random-init"; do
    tag=${spec%%:*}; flag=${spec#*:}
    # tag is the PLAIN model tag: probe_hvue_refs.py reads features/<tag>/hvue_big_*.npz, and
    # the 100M build put hvue_big inside features/GenomeOcean-100M/. The hvb_ prefix belongs only
    # on the output probe filename, which --prefix handles.
    $PY extract_features.py --model 500M $flag --tag "$tag" --tasks hvue_big \
        --train-max 20000 --eval-max 0 >> logs/hvb500_extract.log 2>&1
    echo "[500] features $tag rc=$? $(date '+%H:%M')"
  done
  $PY probe_hvue_refs.py --tags "$B5" "$RI5" --task hvue_big --prefix hvb \
      >> logs/hvb500_refs.log 2>&1
  echo "[500] hvue refs rc=$?"
fi

# ---------------------------------------------------------------- C. hvue_big 500M
NAME=rel_hvb5_gc
if [ ! -d "runs/$NAME/model" ]; then
  $PY regedit_layerwise.py --model 500M --forget hvue_big \
      --fit-outside-scorer --n 30000 --probe-n 20000 \
      --n-eval 4000 --n-reg-forget 2000 --min-gain 0.002 --max-inner 10 --ridge 1e-6 \
      --recapture-top --floor-csv "results/probe_hvb_${RI5}.csv" \
      --out "runs/$NAME/model" > "logs/${NAME}.log" 2>&1
  echo "[500] hvue edit rc=$? $(date '+%m-%d %H:%M')"
  grep -E "rejected|re-captured|^\[rel\] L" "logs/${NAME}.log"
fi
FORGET=hvue_big MODEL=500M BASE="hvb_${B5}" RANDINIT="hvb_${RI5}" \
  FRONTIER=FRONTIER_HVUE_500M.tsv EXTRA=phage_fragments ./evalall.sh "$NAME" \
  "REGEDIT on hvue_big at 500M, post-norm top block with final-norm gain, --recapture-top, max-inner 10, 30000 fit rows, ridge 1e-6" \
  > "logs/${NAME}_eval.log" 2>&1
echo "[500] hvue scored rc=$?  $(date '+%m-%d %H:%M')"
grep -E "^${NAME}\b" results/FRONTIER_HVUE_500M.tsv | cut -c1-200

echo "[500] --- scale comparison ---"
echo "phage:"; grep -E "^(rel_ho|rel_ho_gc)\b" results/FRONTIER_REGEDIT_100M.tsv | cut -f1,2,3,20,21
grep -E "^rel_ho5_gc\b" results/FRONTIER_500M.tsv | cut -f1,2,3,20,21
echo "hvue:";  grep -E "^(rel_hvb|rel_hvb_gc)\b" results/FRONTIER_HVUE_BIG.tsv | cut -f1,2,3,20,21
grep -E "^rel_hvb5_gc\b" results/FRONTIER_HVUE_500M.tsv | cut -f1,2,3,20,21
echo "[500] DONE $(date '+%m-%d %H:%M')"
