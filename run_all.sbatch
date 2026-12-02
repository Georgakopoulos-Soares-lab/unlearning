#!/bin/bash
#SBATCH --job-name=go_leace
#SBATCH --partition=gpu
#SBATCH --gres=gpu:h200:1
#SBATCH --cpus-per-task=16
#SBATCH --mem=128G
#SBATCH --time=08:00:00
#SBATCH --output=logs/go_leace_%j.out
#SBATCH --error=logs/go_leace_%j.err
# On the cluster: set PY to the env's python, e.g.
#   sbatch --export=ALL,PY=python,MODELS="4B" run_all.sbatch
set -euo pipefail
cd "${SLURM_SUBMIT_DIR}"
module load cuda/12.8.0 2>/dev/null || true
export PY=${PY:-python}
bash run_all.sh
