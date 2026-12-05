#!/bin/bash
# prep_500m.sh -- build the 500M reference points, the two things every later 500M run divides by.
#
# GenomeOcean-500M is 14 blocks x 1536 dims, NOT the 12 x 768 of the 100M, so hidden_states runs
# 0..14 and every --layers flag downstream is "1-14", never the scripts' "1-12" default.
#
# Produces, for base and for the seed-0 random-init floor, on all six tasks:
#     features/GenomeOcean-500M{,_randinit_s0}/<task>_{train,dev,test}.npz
#     results/probe_GenomeOcean-500M{,_randinit_s0}.csv
#
# The random-init model is built from the config in extract_features.py (--random-init --seed 0);
# there is no checkpoint to save. Its FEATURES are what matter: unlearn_randlabel.py reads them as
# the --forget-target randinit distillation target, and frontier_all.py divides by them.
#
# NOTE probe_layers.py writes probe_<tag>.csv per TAG, replacing whatever was there. The 100M refs
# were destroyed that way once already (section 12). Different tags here, so no clash -- but do not
# re-point this at an existing tag with a different task list.
set -euo pipefail
cd "$(dirname "$0")"
PY=${PY:-../.venv/bin/python}
T="phage_fragments emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3"

echo "[500M] base features $(date +%H:%M:%S)"
$PY extract_features.py --model 500M --tasks $T --overwrite > logs/500m_base_extract.log 2>&1

echo "[500M] random-init features $(date +%H:%M:%S)"
$PY extract_features.py --model 500M --random-init --seed 0 --tasks $T --overwrite \
    > logs/500m_ri_extract.log 2>&1

echo "[500M] probing both $(date +%H:%M:%S)"
$PY probe_layers.py --tags GenomeOcean-500M GenomeOcean-500M_randinit_s0 \
    --tasks $T --out PROBE_500m_refs.md --overwrite > logs/500m_refs_probe.log 2>&1

echo "[500M] done $(date +%H:%M:%S)"
grep '^\[probe\]' logs/500m_refs_probe.log
