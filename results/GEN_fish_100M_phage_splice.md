# Generation-capability check

128 test sequences/task, max 1024 tokens; continuation agreement: greedy 24 tokens from a 40-token prompt.

| model | task | ce | ppl | top1 | ent | cont_bp_id | cont_bp_chance | n_cont |
|---|---|---|---|---|---|---|---|---|
| base | phage_fragments | 6.0305 | 415.9426 | 0.0455 | 6.0436 | 0.3315 | 0.2494 | 128.0000 |
| base | splice_reconstructed | 6.2226 | 503.9964 | 0.0498 | 6.1872 | 0.2960 | 0.2543 | 128.0000 |
| fish | phage_fragments | 7.1250 | 1242.7055 | 0.0129 | 5.3299 | 0.2977 | 0.2516 | 128.0000 |
| fish | splice_reconstructed | 6.4944 | 661.4328 | 0.0250 | 6.0122 | 0.2879 | 0.2504 | 128.0000 |
