#!/bin/bash
# chain_hvue_both.sh -- 100M hvue ladder (already running) THEN the 500M one.
#
# Pipeline, in order:
#   1. wait for the running run_hvue_100m.sh to exit
#   2. record what the 100M produced
#   3. extract hvue_host_tropism features for the 500M base and random-init references
#   4. build results/probe_hv6_GenomeOcean-500M{,_randinit_s0}.csv
#   5. MODEL=500M ./run_hvue.sh
#
# No `set -e`: a failure in the 100M ladder must not silently cancel the 500M, and vice versa.
# They are independent experiments that happen to share a GPU, so each stage is checked
# explicitly and the chain reports rather than dies.
set -uo pipefail
cd "/home/sazzad/Current Work/undo_genomic/genomeocean_benchmark"
PY=../.venv/bin/python
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
say () { echo "[chain] $(date -Iseconds) $*"; }

# ---- 1. wait for the 100M -------------------------------------------------------------------
if pgrep -f 'run_hvue_100m.sh' >/dev/null 2>&1; then
  say "waiting for the 100M hvue ladder to finish"
  while pgrep -f 'run_hvue_100m.sh' >/dev/null 2>&1; do sleep 60; done
fi
say "100M hvue ladder no longer running"
for r in hv_sum1 hv_sum2 hv_sum3 hv_sum4 hv_sum5; do
  say "  100M $r: $([ -d runs/$r/model ] && echo present || echo MISSING)"
done

# GPU must be clear before the 500M starts; a leftover process would OOM it.
for i in $(seq 1 30); do
  pgrep -f 'unlearn_randlabel.py|leace_progressive.py|extract_features.py' >/dev/null 2>&1 || break
  say "  waiting for a straggler GPU process to exit ($i)"; sleep 60
done

# ---- 2. 500M hvue reference features --------------------------------------------------------
say "extracting hvue features for the 500M references"
$PY extract_features.py --model 500M --tasks hvue_host_tropism \
    >> logs/hvue500_base_extract.log 2>&1
rc1=$?
$PY extract_features.py --model 500M --random-init --seed 0 --tasks hvue_host_tropism \
    >> logs/hvue500_ri_extract.log 2>&1
rc2=$?
say "extract rc: base=$rc1 randinit=$rc2"
if [ $rc1 -ne 0 ] || [ $rc2 -ne 0 ]; then
  say "FATAL: 500M hvue feature extraction failed; stopping before the ladder"; exit 1
fi

# ---- 3. merged reference CSVs ---------------------------------------------------------------
# probe_hvue_refs.py writes probe_hv6_<tag>.csv and never rewrites probe_<tag>.csv -- probing the
# base model through probe_layers.py would destroy its six-task reference file.
say "building probe_hv6_GenomeOcean-500M references"
$PY probe_hvue_refs.py --tags GenomeOcean-500M GenomeOcean-500M_randinit_s0 \
    >> logs/hvue500_refs.log 2>&1
rc3=$?
say "probe_hvue_refs rc=$rc3"
for f in results/probe_hv6_GenomeOcean-500M.csv results/probe_hv6_GenomeOcean-500M_randinit_s0.csv; do
  [ -e "$f" ] || { say "FATAL: missing $f; stopping before the ladder"; exit 1; }
done

# ---- 4. the 500M ladder ---------------------------------------------------------------------
say "starting the 500M hvue ladder"
MODEL=500M bash run_hvue.sh
say "500M hvue ladder exited rc=$?"
say "chain complete"
