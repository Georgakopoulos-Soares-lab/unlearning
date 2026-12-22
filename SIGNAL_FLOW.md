# Signal flow in GenomeOcean-100M (Mistral-style decoder)

Architecture from the checkpoint config: `model_type: mistral`, 12 blocks, hidden 768, MLP 3072, RMSNorm,
no biases, untied embeddings (`lm_head` separate). Features are `hidden_states[L]`, mean-pooled over non-pad tokens.

```mermaid
flowchart TD
    S["DNA sequence<br/>(tokenized)"] --> E["embed_tokens<br/>E: token -> 768-d<br/><i>edit point: E M^T (upstream)</i>"]
    E --> H0["hidden_states[0]<br/>token embeddings"]
    H0 --> B0

    subgraph B0["Block 0 (hidden_states[1] is its output)"]
        direction TB
        N1["input_layernorm (RMSNorm)"] --> ATT["self-attention<br/>q, k, v (RoPE), softmax over tokens"]
        ATT --> OP["o_proj<br/><i>edit point: M W_o (upstream)</i>"]
        OP --> R1(("+ residual"))
        R1 --> N2["post_attention_layernorm (RMSNorm)"]
        N2 --> MLP["SwiGLU MLP<br/>gate, up (3072) -> SiLU * up"]
        MLP --> DP["down_proj<br/><i>edit point: M W (upstream), or W' from ridge</i>"]
        DP --> R2(("+ residual"))
    end

    R2 --> H1["hidden_states[1]"]
    H1 --> BL["Blocks 1 ... 11<br/>same structure"]
    BL --> HL["hidden_states[L]<br/>output of block L-1"]
    HL --> POOL["mean over non-pad tokens<br/>-> 768-d sequence vector"]
    POOL --> PROBE["probes<br/>linear / 256-unit MLP<br/>phage label (forget) and retain tasks"]

    BL --> NF["final RMSNorm -> lm_head<br/>next-token logits (not used by probes)"]
```

The residual stream carries each block's output forward: the stream at `hidden_states[L]` is the sum of the
embeddings and every block's attention and MLP outputs below L. Editing block `L-1`'s `down_proj` changes only
`hidden_states[L]` and above, so a bottom-up ladder never disturbs the layers below.

## Where the edits act

| Edit | Acts on | Affects |
|---|---|---|
| Ladder (closed-form) | `down_proj` of block L-1 | `hidden_states[L]` and above |
| Upstream projection (layer 1) | `embed_tokens`, `o_proj`, `down_proj` of block 0 | `hidden_states[1]` and above |
| Gradient-based (layer 1) | `o_proj`, `down_proj` of block 0 | `hidden_states[1]` and above |

## Where the phage label already is

At `hidden_states[0]` (embeddings only, mean-pooled), the base model reads phage at 0.954 AUROC and an untrained
random-init model at 0.945. The label is largely in the input token composition, so the random-init floor
is not a no-information baseline.

## ASCII version

```
 sequence
    |
 embed_tokens (E) ----------------------------> hidden_states[0]
    |
 +--------------------- Block 0 ------------------------+
 | RMSNorm -> attention(q,k,v,softmax) -> o_proj (W_o)  |
 |                    + residual                        |
 | RMSNorm -> SwiGLU (gate, up) -> down_proj (W)        |
 |                    + residual                        |
 +------------------------------------------------------+
    |
 hidden_states[1]
    |
 Blocks 1..11 (same structure)
    |
 hidden_states[L]  (output of block L-1)
    |
 mean over non-pad tokens -> probes (phage label, retain tasks)
```
