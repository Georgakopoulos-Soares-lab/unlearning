#!/bin/bash
# run_nullleace_ladder.sh -- the protection sweep, FOLDED INTO WEIGHTS and measured.
#
# retain_tradeoff.py prices this curve in closed form on cached features. That is a screen, not a
# result: progress log section 4 removed the mean-difference span closed form and read phage
# 0.5206, folded the identical projection into weights and read 0.953, because the model
# REGENERATES the concept through the blocks below. Only a folded model and a fresh probe settle
# anything, so every rung here is a real schedule writing real tensors.
#
# Each rung is null_leace.py over layers 0-11, protecting one more retain task than the last:
#
#   nl_j0   protect nothing        == plain LEACE through the same code path and stopping rule
#   nl_j1   + emp_H3
#   nl_j2   + splice_reconstructed
#   nl_j3   + prom_300_all
#   nl_j4   + prom_300_tata
#   nl_j5   + nt_H3K9me3           == full null_leace, floor +79% phage at L8
#
# j0 goes through null_leace with an empty --retain rather than calling leace_progressive, so the
# endpoint is comparable to the rest: same schedule, same --min-gain stopping, same fold_all.
#
# fold_all writes EVERY writer into the residual stream -- embed_tokens, every o_proj, every
# down_proj -- so the erasure holds at all depths rather than being rebuilt by the next block.
# --round-out additionally keeps a checkpoint after each layer, so each rung also yields its own
# fold-depth series without re-running.
#
# Balanced, small sampling throughout: 1000/class forget, 500/class retain.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
MODEL=${MODEL:-100M}
LAYERS=${LAYERS:-0-11}

rung () {            # rung <name> <retain...>
  local name=$1; shift
  if [ -d "runs/$name/model" ]; then echo "[nl] $name exists, skipping"; return; fi
  echo "[nl] === $name protecting '${*:-nothing}'  $(date +%H:%M:%S)"
  $PY null_leace.py --model "$MODEL" --forget phage_fragments \
      ${*:+--retain "$@"} \
      --layers "$LAYERS" --per-class 1000 --retain-per-class 500 \
      --round-out "runs/${name}_fd" --out "runs/$name/model" \
      > "logs/${name}.log" 2>&1
  echo "[nl] $name folded $(date +%H:%M:%S); scoring"
  ./evalall.sh "$name" "null_leace protection sweep"
}

rung nl_j0
rung nl_j1 emp_H3
rung nl_j2 emp_H3 splice_reconstructed
rung nl_j3 emp_H3 splice_reconstructed prom_300_all
rung nl_j4 emp_H3 splice_reconstructed prom_300_all prom_300_tata
rung nl_j5 emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3

echo "[nl] all rungs folded and scored $(date +%H:%M:%S)"
$PY frontier_all.py --show
