"""Repair a LEACE-folded model on the retain tasks WITHOUT letting the erasure refill.

Why constrained: an ordinary repair fine-tune restores general representation quality, forget task
included. Measured on GRIN (runs/grin_100M_phage_emp_t20_s16): 7500 steps on emp_H3 moved retain
retention 46% -> 56% but ALSO moved phage 19% -> 39%, though phage was never in the objective.
A fold pins the weights at an instant; it is not an invariant, so gradient descent refills the
erased direction.

Fix: projected gradient descent. Every writer into the residual stream (embed_tokens, and each
block's o_proj / down_proj) must keep its range inside the folded model's allowed subspace S.
After each optimizer step we re-project them onto S, so the erased directions stay empty for the
whole run while the blocks are free to re-learn everything else.

S is recovered from the checkpoint itself (SVD of the stacked writer outputs), so no eraser file
is needed and the recovered rank doubles as a check that the fold took.

Usage:
    python leace_repair.py --checkpoint runs/leace_prog_L0to3_inner/model \
        --retain emp_H3 splice_reconstructed --steps 2000 --out runs/leace_prog_repair/model
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch
import torch.nn.functional as F
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, load_task_split
from unlearn_graddiff import BalancedCycler, ntp_loss


def writers(model):
    """Every tensor whose output lands in the residual stream, with how its range sits."""
    out = [("model.embed_tokens.weight", model.model.embed_tokens.weight, "row")]
    for i, blk in enumerate(model.model.layers):
        out.append((f"model.layers.{i}.self_attn.o_proj.weight", blk.self_attn.o_proj.weight, "col"))
        out.append((f"model.layers.{i}.mlp.down_proj.weight", blk.mlp.down_proj.weight, "col"))
    return out


@torch.no_grad()
def recover_subspace(model, tol: float = 1e-3) -> tuple[torch.Tensor, int]:
    """Orthonormal basis of the subspace the folded writers actually span.

    embed_tokens is (V, d) so its rows live in the stream; o_proj/down_proj are (d, k) so their
    columns do. Stack them all as (d, *) and take the left singular vectors above `tol`.
    """
    cols = []
    for _, W, kind in writers(model):
        M = W.float().T if kind == "row" else W.float()
        cols.append(M)
    M = torch.cat(cols, dim=1)
    U, S, _ = torch.linalg.svd(M, full_matrices=False)
    r = int((S > tol * S.max()).sum().item())
    return U[:, :r].contiguous(), r


@torch.no_grad()
def project(model, U: torch.Tensor):
    """Re-project every writer onto span(U). Idempotent, so safe to call every step."""
    for _, W, kind in writers(model):
        Ud = U.to(W.device, W.dtype)
        if kind == "row":                       # (V, d): rows must lie in span(U)
            W.copy_(W @ (Ud @ Ud.T))
        else:                                   # (d, k): columns must lie in span(U)
            W.copy_((Ud @ Ud.T) @ W)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--checkpoint", required=True, help="a folded save_pretrained dir")
    ap.add_argument("--retain", nargs="+", default=["emp_H3"])
    ap.add_argument("--steps", type=int, default=2000)
    ap.add_argument("--lr", type=float, default=1e-5)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--no-project", action="store_true",
                    help="ABLATION: ordinary unconstrained repair, which refills the erasure")
    ap.add_argument("--svd-tol", type=float, default=1e-3)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    torch.manual_seed(args.seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    tok = AutoTokenizer.from_pretrained(MODELS[args.model], trust_remote_code=True)
    tok.padding_side = "right"
    model = AutoModelForCausalLM.from_pretrained(args.checkpoint, dtype=torch.float32,
                                                 attn_implementation="sdpa").to(device)
    d = model.config.hidden_size
    U, r = recover_subspace(model, args.svd_tol)
    print(f"[repair] writer subspace rank {r}/{d} -> {d - r} direction(s) erased by the fold "
          f"({'NOT ENFORCED -- ablation' if args.no_project else 'enforced every step'})", flush=True)
    if r == d and not args.no_project:
        print("[repair] WARNING: full rank recovered; the checkpoint looks unfolded, so the "
              "projection is a no-op. Check --svd-tol.", flush=True)

    model.model.embed_tokens.weight.requires_grad_(False)   # embeddings stay frozen
    trainable = [p for p in model.parameters() if p.requires_grad]
    print(f"[repair] embeddings FROZEN; {sum(p.numel() for p in trainable):,} trainable", flush=True)
    opt = torch.optim.AdamW(trainable, lr=args.lr, weight_decay=0.0)

    data = {t: load_task_split(t, "train") for t in args.retain}
    cyc = {t: BalancedCycler(y, args.seed + i) for i, (t, (_, y)) in enumerate(data.items())}
    rng = np.random.default_rng(args.seed)
    model.train()
    log, t0 = [], time.time()
    for step in range(1, args.steps + 1):
        t = args.retain[rng.integers(len(args.retain))]
        b = cyc[t].take(args.batch_size)
        loss = ntp_loss(model, tok, [data[t][0][i] for i in b], args.max_length, device)
        opt.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(trainable, 1.0)
        opt.step()
        if not args.no_project:
            project(model, U)                   # back onto the feasible set
        if step == 1 or step % 100 == 0:
            log.append({"step": step, "task": t, "loss": loss.item()})
            print(f"[repair] step {step}/{args.steps} {t}: CE {loss.item():.4f}", flush=True)

    _, r_end = recover_subspace(model, args.svd_tol)
    print(f"[repair] final writer rank {r_end}/{d} (was {r}); "
          f"{'preserved' if r_end == r else 'DRIFTED'}", flush=True)
    model.to(torch.bfloat16).save_pretrained(args.out)
    tok.save_pretrained(args.out)
    with open(f"{args.out}/repair_info.json", "w") as fh:
        json.dump({"args": vars(args), "rank_start": r, "rank_end": r_end,
                   "elapsed_sec": time.time() - t0, "log": log}, fh, indent=2, default=float)
    print(f"[repair] saved {args.out}", flush=True)


if __name__ == "__main__":
    main()
