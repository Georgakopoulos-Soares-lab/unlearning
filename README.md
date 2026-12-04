# GenomeOcean LEACE unlearning benchmark

Feature-space LEACE concept erasure on GenomeOcean (Mistral-architecture causal DNA LMs),
using the same protocol as the DNA-BERT-2 / Evo2 work. The eraser is fit per layer on the
forget set only, the retain sets are passed through the same erasers, and linear probes
are re-trained on the erased features.

## Setup

| | |
|---|---|
| Models | `pGenomeOcean/GenomeOcean-100M` (12 L × 768), `-500M` (14 L × 1536), `-4B` (24 L × 3072). Run 100M and 500M first. |
| Random-init control | Same config, weights from `from_config` (seed 0). Cross-checks that forget-set signal comes from pretraining. |
| Forget sets | `phage_fragments` (GUE, binary, 4000 bp). The second forget set is TBD: add with `prepare_data.py --add NAME=PATH`, then put NAME in `FORGET_TASKS` in `common.py`. |
| Retain sets | `emp_H3`, `splice_reconstructed` (3-class), `prom_300_all` (kept); `prom_300_tata` (replaces prom_core_all); `nt_H3K9me3` (NT-revised H3K9me3, replaces human_tf_0). `mouse_0` is removed. |
| Features | Mean over non-pad tokens of every HF `hidden_states` entry, i.e. the residual stream AFTER the residual additions. HF appends the stream before each block, so index 0 is the embeddings and index i (1..n-1) is the INPUT to block i = the output of block i-1; the last index is RMSNorm(output of the final block), and that block's raw output never appears. Verified by per-token RMS (0.01-0.19 for indices 0-11 vs 1.20 at index 12). bf16 forward, fp16 storage. |
| Train cap | Stratified 20k rows per task train split (`--train-max`). Dev and test are used in full. |
| NT H3K9me3 | Has only train/test upstream, so a stratified 10% of train (seed 0) becomes dev: 24,694 / 2,744 / 850. |
| Erasure | Closed-form LEACE (float64, ridge 1e-6), iterated up to 5 rounds until forget dev acc ≤ majority + 0.02. |
| Probes | L2 logistic regression (LBFGS on GPU), λ ∈ {1e-5 … 1e-1} picked by dev macro-F1. Optional 1-hidden-layer MLP on the forget set to measure nonlinear leakage. |
| Metrics | acc, macro-F1, MCC, AUROC, AUPRC on test. Multiclass uses macro one-vs-rest. |

## Files

| File | Purpose |
|---|---|
| `common.py` | Task/model registry, LEACE, probes, metrics |
| `prepare_data.py` | Builds `data/<task>/{train,dev,test}.csv` |
| `extract_features.py` | Writes `features/<tag>/<task>_<split>.npz` |
| `run_leace.py` | Per-layer erasure. Writes `results/<tag>__<forget>.csv` and `erasers/<tag>__<forget>/L*.npz` |
| `summarize.py` | Writes `results/SUMMARY.md` |
| `run_all.sh` / `run_all.sbatch` | End-to-end runs (locally / on SLURM) |

## Run

```bash
bash run_all.sh                                        # 100M + 500M, pretrained + random init
MODELS="4B" EXTRACT_ARGS="--batch-size 4 --layers 0,4,8,12,16,20,24" bash run_all.sh
FORGETS="phage_fragments <second_set>" bash run_all.sh  # once the 2nd forget set is added
```

Feature extraction skips files that already exist, so reruns only compute what is missing.
On a 16 GB A4000, 100M takes about 1 s per 100 phage sequences. Use the sbatch for 4B.
