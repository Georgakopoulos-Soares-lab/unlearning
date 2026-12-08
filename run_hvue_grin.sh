#!/bin/bash
# run_hvue_grin.sh -- hvue via saliency noise + lp_distill's distillation.
#
#   stage 1'  task-saliency-targeted weight noise, sigma = 1.0 x each tensor's rms
#             (noise variance equals weight variance), swept over HOW MANY parameters:
#             0% (baseline), 1%, 5%, 10%, 15%, 20%
#   stage 2   UNCHANGED from lp_distill: unlearn_randlabel.py, --forget-target randinit
#             --retain-anchor self, layers 1-12, 1500 steps, lr 3e-5, batch 8
#
# The 0% rung is a deliberate addition to the requested 1..20% sweep. It is stage 2 run from the
# untouched base model, i.e. distillation with no forgetting operator at all. Without it the
# sweep cannot attribute anything to the noise: for phage, stage 2 alone already reached
# +86..94%, and if hvue's noised rungs land there too then the noise contributed nothing.
#
# WHY NOISE FOR HVUE. LEACE removes rank 1 per fit on a binary task; hvue's fold accumulated only
# rank 3 per layer (phage reached 8) and barely forgot. Noise makes no low-rank assumption.
#
# READ CE BEFORE READING RETENTION AT EVERY RUNG. At sigma=1 on 20% of parameters the model is
# very likely destroyed, and a destroyed model reads as excellent forgetting because linear
# probes are scale-invariant. grin_noise_sweep.py prints CE after noising; evalall gives CE after
# stage 2. Uniform is 8.3178. A rung above it is not a result.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
FORGET=hvue_host_tropism
RETAIN=${RETAIN:-emp_H3}
PREFIX=${PREFIX:-runs/hvn}
TOPKS=${TOPKS:-0,0.01,0.05,0.10,0.15,0.20}
BASE=hv6_GenomeOcean-100M
RANDINIT=hv6_GenomeOcean-100M_randinit_s0
FRONTIER=FRONTIER_HVUE_GRIN.tsv

for f in "data/$FORGET/train.csv" "results/probe_${BASE}.csv" "results/probe_${RANDINIT}.csv"; do
  [ -e "$f" ] || { echo "MISSING $f"; exit 1; }
done
mkdir -p logs results

# ---- stage 1': saliency once, then one noised checkpoint per level --------------------------
if [ ! -s "${PREFIX}_noise.json" ]; then
  echo "[grin] stage 1' noise sweep  $(date +%H:%M:%S)"
  $PY grin_noise_sweep.py --model 100M --forget "$FORGET" --retain "$RETAIN" \
      --prefix "$PREFIX" --topks "$TOPKS" --sigma 1.0 \
      > logs/hvn_stage1.log 2>&1
  rc=$?; echo "[grin] stage 1' rc=$rc"
  [ $rc -ne 0 ] && { echo "[grin] stage 1' failed; stopping"; tail -20 logs/hvn_stage1.log; exit 1; }
fi
grep -E '^\[grin\] (===|runs/)' logs/hvn_stage1.log | tail -12

# ---- stage 2 + scoring, per level ------------------------------------------------------------
for d in ${PREFIX}_t*/; do
  [ -d "$d" ] || continue
  lvl=$(basename "$d")                      # hvn_t05
  name="${lvl}_d"                           # hvn_t05_d  (d = distilled)
  if [ -d "runs/$name/model" ]; then echo "[grin] $name exists, skipping"; continue; fi
  echo "[grin] === $name  stage2 from $d  $(date +%H:%M:%S)"
  $PY unlearn_randlabel.py --model 100M \
      --init-checkpoint "${d}model" \
      --forget "$FORGET" --retain $RETAIN \
      --forget-target randinit --retain-anchor self --retain-mode sum \
      --layers 1-12 --max-steps 1500 --forget-epochs 1 \
      --lr 3e-5 --batch-size 8 --eval-every 500 \
      --run-name "$name" > "logs/${name}.log" 2>&1
  rc=$?; echo "[grin] $name stage2 rc=$rc $(date +%H:%M:%S)"
  [ $rc -ne 0 ] && { echo "[grin] $name FAILED"; tail -5 "logs/${name}.log"; continue; }
  grep -E 'eval step 1500' "logs/${name}.log" | tail -1
  # Scored on ALL FIVE retain tasks, not just the anchored one: stage 2 anchors emp_H3 only
  # (k=1, matching lp_distill), so the other four are collateral and are exactly where a
  # noise-based operator would be expected to do indiscriminate damage.
  FORGET="$FORGET" MODEL=100M BASE="$BASE" RANDINIT="$RANDINIT" FRONTIER="$FRONTIER" \
    EXTRA=phage_fragments ./evalall.sh "$name" "hvue saliency-noise + distill"
done

echo "[grin] done $(date +%H:%M:%S)"
$PY frontier_all.py --show --out "$FRONTIER"
