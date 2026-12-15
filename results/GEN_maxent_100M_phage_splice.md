# Generation-capability check

128 test sequences/task, max 1024 tokens; continuation agreement: greedy 24 tokens from a 40-token prompt.

| model | task | ce | ppl | top1 | ent | cont_bp_id | cont_bp_chance | n_cont |
|---|---|---|---|---|---|---|---|---|
| base | phage_fragments | 6.0305 | 415.9426 | 0.0455 | 6.0436 | 0.3315 | 0.2494 | 128.0000 |
| base | splice_reconstructed | 6.2226 | 503.9964 | 0.0498 | 6.1872 | 0.2960 | 0.2543 | 128.0000 |
| unl | phage_fragments | 8.2469 | 3815.6359 | 0.0051 | 8.2795 | 0.2597 | 0.2502 | 128.0000 |
| unl | splice_reconstructed | 6.0923 | 442.4189 | 0.0563 | 6.1275 | 0.2938 | 0.2540 | 128.0000 |

## Setup

MaxEnt unlearning on GenomeOcean-100M, 200 steps, lr 1e-5, batch 8, alpha_forget = alpha_retain = 1.
Forget = `phage_fragments` (4000 bp), retain = `splice_reconstructed` (400 bp, NTP loss).
Run: `runs/maxent_100M_phage_splice`. Eval: 128 test sequences/task.

## Verdict

Forget-set generation is destroyed; retain-set generation is intact.

| | base | unlearned | change |
|---|---|---|---|
| phage CE | 6.031 | 8.247 | +2.22 nats (ppl 416 -> 3816) |
| phage top-1 | 4.55% | 0.51% | -89% relative |
| phage entropy | 6.04 | 8.28 | at the 8.32-nat uniform ceiling |
| phage continuation bp identity | 0.332 | 0.260 | chance is 0.249 -- signal 0.083 -> 0.011, 87% gone |
| splice CE | 6.223 | 6.092 | -0.13 nats (slightly better) |
| splice top-1 | 4.98% | 5.63% | +13% relative |
| splice continuation bp identity | 0.296 | 0.294 | unchanged (chance 0.254) |

The forget model predicts phage tokens at essentially the uniform distribution (entropy 8.28 vs the
8.32 ceiling), and its greedy continuations on phage are no better than pairing a generation with an
unrelated sequence's true continuation. Splice is not merely preserved but marginally improved,
since the retain term trains next-token prediction on splice sequences.
