#!/bin/bash
# run_emb_stage2.sh -- stage 2 from rel_ho with the EMBEDDING TRAINABLE and layer 0 pulled.
#
# ONE VARIABLE vs rel_ho_hyb3 (99% phage): hyb3 was --layers 1-12 with embeddings FROZEN; this is
# --layers 0-12 --train-embeddings. Target, anchor, lr, steps, dir term all identical, so a
# difference in outcome is attributable to the embedding.
#
# WHY THE TARGET IS LEACE AND NOT RANDINIT. The proposal was "make phage embeddings like random
# init". REGEDIT.md already prices that: at layer 0 the base model reads phage 0.889 and a
# random-init model WITH RANDOM EMBEDDINGS reads 0.865. So a random-embedding target moves layer 0
# by at most 0.024 AUROC -- there is almost no learned phage in the table to remove. The signal is
# TOKEN COMPOSITION: pooled layer 0 is a weighted mean of token vectors, so different k-mer
# histograms give different pooled vectors whatever the vectors are. Randomising the table does
# not equalise the histograms. The embedding is also per-TOKEN, and both classes draw on the same
# 4096 tokens, so there is no "phage embedding" to randomise in the first place.
#
# WHAT IS WORTH TESTING. Not layer 0's own number -- its base-floor gap is 0.024 against 0.22-0.34
# at the scored layers 2-12. The hypothesis is INDIRECT: every run so far froze the embedding, so
# the blocks were always fed a clean phage signal and could re-encode it. hyb2/hyb3 rotated their
# phage code 61-82 deg and the outer loop's rotation GREW each round (48->61, 67->81, 69->84 deg).
# Letting the embedding move is the one lever not yet pulled on that.
#
# WHAT WOULD FALSIFY IT. Phage still ~99% with the embedding having moved -> the rotation is
# driven by the blocks, not by what they are fed, and the embedding is a dead end. Phage still
# ~99% with the embedding barely moved -> the objective gives layer 0 no gradient worth the name
# (its spread is ~0.002, the smallest of any layer), and it needs its own weight before the
# question is even asked.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
STAGE1=${STAGE1:-rel_ho}
RUN=${RUN:-rel_ho_emb}
MODEL=${MODEL:-100M}
FR=FRONTIER_REGEDIT_${MODEL}.tsv
STEPS=${STEPS:-1500}
LR=${LR:-3e-5}
ADIR=${ADIR:-1.0}

[ -d "runs/$STAGE1/model" ] || { echo "[emb] missing runs/$STAGE1/model"; exit 1; }
echo "[emb] $STAGE1 -> $RUN, embeddings TRAINABLE, layers 0-12  $(date '+%m-%d %H:%M')"

if [ ! -d "runs/$RUN/model" ]; then
  $PY unlearn_randlabel.py --model "$MODEL" --init-checkpoint "runs/$STAGE1/model" \
      --forget phage_fragments \
      --retain emp_H3 prom_300_all prom_300_tata nt_H3K9me3 splice_reconstructed \
      --forget-target leace --alpha-forget-dir "$ADIR" \
      --retain-anchor self --retain-mode sum --train-embeddings \
      --layers 0-12 --max-steps "$STEPS" --forget-epochs 1 \
      --lr "$LR" --batch-size 8 --eval-every 500 \
      --run-name "$RUN" > "logs/${RUN}.log" 2>&1
  rc=$?
  echo "[emb] stage 2 rc=$rc $(date '+%m-%d %H:%M')"
  [ $rc -eq 0 ] || { tail -8 "logs/${RUN}.log"; exit 1; }
fi

# DID THE EMBEDDING ACTUALLY MOVE? The falsification above turns on this.
$PY - "$STAGE1" "$RUN" <<'PYEOF'
import sys, torch
from transformers import AutoModelForCausalLM
a, b = (AutoModelForCausalLM.from_pretrained(f"runs/{n}/model", dtype=torch.float32)
        .model.embed_tokens.weight.detach() for n in sys.argv[1:3])
d = (b - a).norm() / a.norm()
print(f"[emb] embedding moved |dE|/|E| = {d:.4g}  "
      f"({'moved' if d > 1e-3 else 'ESSENTIALLY FROZEN -- see falsification note'})", flush=True)
PYEOF

MODEL=$MODEL FRONTIER=$FR ./evalall.sh "$RUN" \
    "stage 2 from $STAGE1, EMBEDDING TRAINABLE, layers 0-12, leace target, dir alpha=$ADIR" \
    > "logs/${RUN}_eval.log" 2>&1
echo "[emb] scored rc=$?"
grep "^$RUN" "results/$FR" | tail -1 | cut -c1-200

$PY mlp_probe_phage.py --tags "GenomeOcean-$MODEL" "GenomeOcean-${MODEL}_randinit_s0" "$RUN" \
    --out "mlp_probe_phage_${RUN}.csv" > "logs/mlp_probe_${RUN}.log" 2>&1
echo "[emb] MLP probe done"
CKPT="runs/$RUN/model" TAG="$RUN" ./run_relearn.sh > "logs/relearn_${RUN}_driver.log" 2>&1
$PY relearn_compare.py --tags "$RUN" rel_ho lp_distill --scratch-tag baseline \
    --out "results/RELEARN_COMPARE_${RUN}.md" 2>&1 | tail -20
echo "[emb] DONE $(date '+%m-%d %H:%M')"
