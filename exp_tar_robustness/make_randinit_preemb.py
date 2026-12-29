"""Create a random-initialized GenomeOcean checkpoint with pretrained embed_tokens.

Copies model.embed_tokens.weight from the pretrained base model and randomly initializes
all remaining parameters (transformer layers, final RMSNorm, and untied lm_head).
"""
import argparse
import sys
from pathlib import Path

import torch
from transformers import AutoConfig, AutoModelForCausalLM

HERE = Path(__file__).resolve().parent
BENCH = HERE.parent
sys.path.insert(0, str(BENCH))
from common import MODELS


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="100M", choices=list(MODELS.keys()))
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    out_dir = Path(args.out) if args.out else HERE / "runs" / f"randinit_{args.model}_preemb" / "model"
    out_dir.mkdir(parents=True, exist_ok=True)

    model_id = MODELS[args.model]
    print(f"[preemb] Loading config & pretrained weights for {model_id}...")
    cfg = AutoConfig.from_pretrained(model_id)
    base = AutoModelForCausalLM.from_pretrained(model_id, dtype=torch.float32)

    torch.manual_seed(args.seed)
    rand_model = AutoModelForCausalLM.from_config(cfg).to(torch.float32)

    # Copy ONLY input token embeddings from pretrained base model
    with torch.no_grad():
        rand_model.model.embed_tokens.weight.copy_(base.model.embed_tokens.weight)

    # Sanity checks
    emb_diff = (rand_model.model.embed_tokens.weight - base.model.embed_tokens.weight).abs().max().item()
    head_diff = (rand_model.lm_head.weight - base.lm_head.weight).abs().max().item()
    l0_diff = (rand_model.model.layers[0].self_attn.q_proj.weight - base.model.layers[0].self_attn.q_proj.weight).abs().max().item()
    print(f"[preemb] tie_word_embeddings={getattr(cfg, 'tie_word_embeddings', None)}")
    print(f"[preemb] max|diff| embed_tokens={emb_diff:.3e} (expected 0), lm_head={head_diff:.3e}, L0.q_proj={l0_diff:.3e}")
    assert emb_diff == 0.0, "embed_tokens copy failed!"
    assert head_diff > 0.0 and l0_diff > 0.0, "non-embedding layers should be random-initialized!"

    rand_model.save_pretrained(out_dir)
    print(f"[preemb] Saved checkpoint to {out_dir}")


if __name__ == "__main__":
    main()
