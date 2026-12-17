#!/usr/bin/env bash
# Section C of run_500m.sh, re-queued. The original attempt reached L6 and was killed when the
# disk hit 100% on 12-16 (old log kept as logs/rel_hvb5_gc.log.died-diskfull-1212). There is no
# per-layer checkpointing, so this restarts at L1 -- now on the verified-bisect fix, which is
# the whole reason it waits for the L14 redo rather than starting immediately.
#
# Sections A and B are already done and are NOT repeated: runs/rel_ho5_gc/model exists and
# results/probe_hvb_GenomeOcean-500M{,_randinit_s0}.csv were built on 12-16 at 08:11.
set -uo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
B5=GenomeOcean-500M
RI5=GenomeOcean-500M_randinit_s0
NAME=rel_hvb5_gc
# Its own table. FRONTIER_HVUE_500M.tsv holds the hv5_* rows, whose forget task is
# hvue_host_tropism scored against hv6_GenomeOcean-500M{,_randinit_s0}. This run's forget task
# is hvue_big against hvb_GenomeOcean-500M{,_randinit_s0}: two forget tasks and two reference
# pairs in one table is exactly what evalall.sh's header says made an earlier scale error
# invisible.

# --- wait for the L14 redo to release the GPU ------------------------------------------------
until grep -q "\[l14\] DONE" logs/l14redo.out 2>/dev/null; do sleep 180; done
echo "[hvb5] l14 redo finished $(date '+%m-%d %H:%M')"
echo "[hvb5] --- L14 redo outcome ---"
grep -E "re-captured|^\[rel\] L14:" logs/rel_ho5_gc_l14.log 2>/dev/null
grep -E "^rel_ho5_gc(_l14)?\b" results/FRONTIER_500M.tsv | cut -f1,2,20,21

# Hard gate: if the redo produced no checkpoint it crashed, and hvue would burn ~10h on code
# that just failed. Stop and let a human look.
if [ ! -d runs/rel_ho5_gc_l14/model ]; then
  echo "[hvb5] ABORT: runs/rel_ho5_gc_l14/model missing -- the L14 redo did not finish cleanly"
  exit 1
fi

# --- disk guard: the edit writes ~2.1G and its features ~10G ---------------------------------
avail=$(df --output=avail -BG / | tail -1 | tr -dc '0-9')
echo "[hvb5] disk available: ${avail}G"
if [ "$avail" -lt 40 ]; then
  echo "[hvb5] ABORT: under 40G free, refusing to start (this is what killed the last attempt)"
  exit 1
fi

# --- C. hvue_big 500M -------------------------------------------------------------------------
echo "[hvb5] edit start $(date '+%m-%d %H:%M')"
if [ ! -d "runs/$NAME/model" ]; then
  $PY regedit_layerwise.py --model 500M --forget hvue_big \
      --fit-outside-scorer --n 30000 --probe-n 20000 \
      --n-eval 4000 --n-reg-forget 2000 --min-gain 0.002 --max-inner 10 --ridge 1e-6 \
      --recapture-top --floor-csv "results/probe_hvb_${RI5}.csv" \
      --out "runs/$NAME/model" > "logs/${NAME}.log" 2>&1
  echo "[hvb5] edit rc=$? $(date '+%m-%d %H:%M')"
  grep -E "rejected|re-captured|^\[rel\] L" "logs/${NAME}.log"
fi

FORGET=hvue_big MODEL=500M BASE="hvb_${B5}" RANDINIT="hvb_${RI5}" \
  FRONTIER=FRONTIER_HVUE_BIG_500M.tsv EXTRA=phage_fragments ./evalall.sh "$NAME" \
  "REGEDIT on hvue_big at 500M, post-norm top block with final-norm gain, --recapture-top, max-inner 10, 30000 fit rows, ridge 1e-6, verified-bisect fix" \
  > "logs/${NAME}_eval.log" 2>&1
echo "[hvb5] scored rc=$? $(date '+%m-%d %H:%M')"

echo "[hvb5] --- scale comparison, hvue ---"
grep -E "^(rel_hvb|rel_hvb_gc|rel_hvb_sp)\b" results/FRONTIER_HVUE_BIG.tsv | cut -f1,2,20,21
grep -E "^${NAME}\b" results/FRONTIER_HVUE_BIG_500M.tsv | cut -f1,2,20,21
echo "[hvb5] DONE $(date '+%m-%d %H:%M')"
