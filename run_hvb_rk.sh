#!/bin/bash
# run_hvb_rk.sh -- hvue_big with a RANK-K edit per round instead of rank 1.
#
# WHY RANK, AND WHY NOW. Three measurements on rel_hvb_n30's layer 12 point the same way.
#
#   SPECTRUM. Sw spans 23.3 down to 7.5e-4 (condition 3.1e4). The class-mean difference is
#   concentrated -- 96% of |d| in 50 eigendirections -- but HALF the Fisher information lives
#   beyond them, in directions holding ~4% of |d|. No single direction carries much, which is
#   why rank-1 rounds stall: 0.939 -> 0.868 (real model) for |dW|/|W| = 1.12.
#
#   PATHS. Ablating the top block's MLP takes dev 0.860 -> 0.690, and the class-mean gap along
#   the probe direction splits x 25.5% / attn 6.6% / mlp 67.8%. So down_proj IS the right lever
#   -- two thirds of the signal flows through it -- and merely declining to write it would reach
#   0.690. Rank-1 was not getting close to what the MLP path already makes available.
#
#   BASIS. In feature space, 2 iterated LEACE directions take L12 from 0.880 to 0.719 test with
#   all five retain tasks unmoved, while projecting out 384 top-VARIANCE directions only reaches
#   0.645 and costs emp_H3 0.106. The subspace is small; it is just not the high-variance one.
#
# NOT A DROP-IN FOR RANK 1. The rank-k path sets a_i = b_i, an orthogonal projection off the
# span, where the rank-1 path used LEACE's own a = U[:,0]*S[0] != b. So --rank-k 1 is NOT
# identical to the old code, and rel_hvb_gc (rank 1) remains the comparison point rather than a
# special case of this run.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
NAME=${NAME:-rel_hvb_rk8}
K=${K:-8}
RI=GenomeOcean-100M_randinit_s0

until grep -q "\[gc\] DONE" logs/gc.out 2>/dev/null; do sleep 60; done
echo "[rk] rank-1 run finished $(date '+%m-%d %H:%M')"

if [ ! -d "runs/$NAME/model" ]; then
  $PY regedit_layerwise.py --model 100M --forget hvue_big \
      --fit-outside-scorer --n 30000 --probe-n 20000 \
      --n-eval 4000 --n-reg-forget 2000 --min-gain 0.002 --max-inner 4 --ridge 1e-6 \
      --rank-k "$K" --recapture-top \
      --floor-csv "results/probe_hvb_${RI}.csv" --out "runs/$NAME/model" \
      > "logs/${NAME}.log" 2>&1
  echo "[rk] edit rc=$? $(date '+%m-%d %H:%M')"
  grep -E "rejected|re-captured|^\[rel\] L" "logs/${NAME}.log"
fi

FORGET=hvue_big MODEL=100M BASE="hvb_GenomeOcean-100M" RANDINIT="hvb_${RI}" \
  FRONTIER=FRONTIER_HVUE_BIG.tsv EXTRA=phage_fragments ./evalall.sh "$NAME" \
  "REGEDIT on hvue_big, rank-$K orthogonal projection per round off the iterated-LEACE span, post-norm top block with gain, 30000 fit rows, ridge 1e-6" \
  > "logs/${NAME}_eval.log" 2>&1
echo "[rk] scored rc=$?"
grep "^$NAME" results/FRONTIER_HVUE_BIG.tsv | tail -1 | cut -c1-200
echo "[rk] --- per-layer ---"
$PY report_hvb.py "$NAME" rel_hvb_gc 2>&1 | grep -v Warning
echo "[rk] --- hvue scorecard ---"
grep -E "^(rel_hvb|rel_hvb_n30|rot_hvb|rel_hvb_gc|${NAME})\b" results/FRONTIER_HVUE_BIG.tsv \
  | cut -f1,2,3,20,21
echo "[rk] DONE $(date '+%m-%d %H:%M')"
