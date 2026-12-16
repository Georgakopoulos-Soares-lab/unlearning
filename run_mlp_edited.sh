#!/usr/bin/env bash
# Nonlinear leakage check on the edited checkpoints.
#
# Every retention number we have is linear-probe-vs-linear-floor, and LEACE guarantees only
# LINEAR erasure. This asks what a 1-hidden-layer MLP still recovers from the SAME cached
# features, so the forget numbers can be read against a nonlinear reader.
#
# CPU-only on purpose (CUDA_VISIBLE_DEVICES=""): rel_ho5_gc owns the GPU. Threads capped at 8
# of 16 so the 500M job's data loading keeps its headroom.
#
# Floors: the phage MLP floor is already in results/mlp_floor_phage.csv (that run also did the
# base model), so the phage arm here only needs the two edited tags. hvue and splice have no
# MLP floor yet, so randinit + base are included in those two arms and must be read from them.
set -u
cd "$(dirname "$0")"
export CUDA_VISIBLE_DEVICES=""
export OMP_NUM_THREADS=8 MKL_NUM_THREADS=8
PY=../.venv/bin/python
RI=GenomeOcean-100M_randinit_s0
BASE=GenomeOcean-100M

echo "[mlpe] start $(date '+%F %T')"

# --- A. phage forget, the two phage arms (floor+base already measured) -------------------
echo "[mlpe] A phage_fragments $(date '+%F %T')"
$PY mlp_probe_phage.py --task phage_fragments \
    --tags rel_ho_gc rel_ho_sp \
    --out mlp_edit_phage.csv

# --- B. hvue forget, the two hvue arms + its own floor and base --------------------------
echo "[mlpe] B hvue_big $(date '+%F %T')"
$PY mlp_probe_phage.py --task hvue_big \
    --tags "$RI" "$BASE" rel_hvb_gc rel_hvb_sp \
    --out mlp_edit_hvue.csv

# --- C. splice retain, all four arms + floor and base ------------------------------------
# The retain side matters as much as the forget side: if the MLP reads splice back above the
# linear number on the splice-only arms, the 0.90 bar was measured with the wrong reader.
echo "[mlpe] C splice_reconstructed $(date '+%F %T')"
$PY mlp_probe_phage.py --task splice_reconstructed \
    --tags "$RI" "$BASE" rel_ho_gc rel_ho_sp rel_hvb_gc rel_hvb_sp \
    --out mlp_edit_splice.csv

echo "[mlpe] DONE $(date '+%F %T')"
