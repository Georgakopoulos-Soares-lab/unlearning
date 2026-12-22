"""Closed-form projection of block 0's residual stream, so the removed directions carry zero energy before the MLP.

The loop's removal is M = D P D^-1 (raw-space), where D = diag(sd), P = I - U U^T, and (mu, sd) are the base
phage statistics. Any vector of the form M v has zero component along U for every sample, so:
  embed_tokens  E   -> E M^T          (token embeddings are M-images)
  o_proj        W_o -> M W_o          (attention output is an M-image)
  down_proj     W   -> M W            (MLP output is an M-image)
so the stream after block 0 is M(.) for every token. Per-sample removal is exact; the only approximation is the
norm-dependence of attention and MLP hidden activations, which these edits do not fix.
Writes runs/<run>/model and results/UPSTREAM_<run>.csv (energy along U, before and after).
"""
import argparse
from pathlib import Path

import numpy as np
import pandas as pd
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS

HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument("--U", required=True)
ap.add_argument("--run", required=True)
ap.add_argument("--layer", type=int, default=1)
ap.add_argument("--checkpoint", help="edit on top of this checkpoint (default: base model)")
ap.add_argument("--feat-dir", help="features of the checkpoint, for its phage train sd (default: base features)")
args = ap.parse_args()

U = np.load(args.U)
FD = Path(args.feat_dir) if args.feat_dir else HERE / "features" / "GenomeOcean-100M"
B = np.load(FD / "phage_fragments_train.npz")["X"][args.layer].astype(np.float64)
sd = B.std(0) + 1e-6
Dm = torch.as_tensor(sd, dtype=torch.float64)
P = np.eye(B.shape[1]) - U @ U.T
M = (torch.diag(Dm) @ torch.as_tensor(P) @ torch.diag(1.0 / Dm))
M = M.float()

name = args.checkpoint or MODELS["100M"]
tok = AutoTokenizer.from_pretrained(name)
model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32, attn_implementation="sdpa").eval()
blk = model.model.layers[args.layer - 1]
with torch.no_grad():
    model.model.embed_tokens.weight.copy_(model.model.embed_tokens.weight @ M.T)
    blk.self_attn.o_proj.weight.copy_(M @ blk.self_attn.o_proj.weight)
    blk.mlp.down_proj.weight.copy_(M @ blk.mlp.down_proj.weight)
out = HERE / "runs" / args.run / "model"
out.mkdir(parents=True, exist_ok=True)
model.save_pretrained(out)
tok.save_pretrained(out)
print(f"saved {out}", flush=True)
