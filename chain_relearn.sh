#!/bin/bash
# Wait for the 500M hvue chain to release the GPU, then run the three relearning arms.
set -uo pipefail
cd "/home/sazzad/Current Work/undo_genomic/genomeocean_benchmark"
echo "[chain] $(date -Iseconds) waiting for the hvue chain (PID 1504319)"
while kill -0 1504319 2>/dev/null; do sleep 60; done
for i in $(seq 1 20); do
  pgrep -f 'unlearn_randlabel.py|leace_progressive.py|extract_features.py' >/dev/null 2>&1 || break
  echo "[chain] straggler GPU process still up ($i)"; sleep 60
done
echo "[chain] $(date -Iseconds) starting relearning attack"
bash run_relearn.sh
echo "[chain] $(date -Iseconds) relearn rc=$? -- done"
