"""Collapse the forget set's class-mean separation directly, while anchoring the retain set.

Everything tried before this moved individual features to hand-made targets -- class means of a
scrambled label, another sequence's feature, a random network's feature -- and each failed for its
own reason (a label swap is an information-preserving bijection; a random bijection is
unreachable; a class-mean pull is capped by how far apart the means are, which at layer 1 is 3.8%
of the spread, smaller than the residual the optimiser settled at).

This attacks the evaluation metric itself. A logistic probe separates two classes using the
difference of their means; if the class-conditional means coincide, no linear probe can do better
than chance, whatever else the representation does. So minimise the separation directly:

    L_sep(l) = || mu_1(l) - mu_0(l) ||^2 / scale(l)          -> 0

normalised by the base model's spread at that layer, which is also what makes layers comparable
(raw scale varies ~100x across depth).

The trivial solution is collapse: send every feature to one point and the means coincide. Two
things block it. The retain term anchors each retain sequence to its OWN base feature, so the
representation cannot collapse globally. And an explicit variance term holds the forget set's own
spread at the base model's value:

    L_var(l) = ( var_f(l) / scale(l) - 1 )^2

So the forget features must stay as spread out as they were, while losing the direction that told
the classes apart -- which is LEACE's criterion, imposed as a training objective instead of a
weight fold, so the model LEARNS not to encode the concept rather than having it projected out and
recomputed one layer later.

--match-cov adds class-conditional covariance matching, || Sigma_1 - Sigma_0 ||_F^2, estimated in
the top-k PCs of the base features (a full 768x768 estimate from one batch is rank-deficient
noise). Equal means already defeat a LINEAR probe; equal covariances additionally defeat a
quadratic/nonlinear one, which is what common.py's unused mlp_probe would measure.

Class means need a class-balanced batch big enough to estimate them: --forget-batch-size defaults
to 32 (16 per class) rather than the 8 used elsewhere.

Usage:
    python unlearn_moment.py --run-name mom_L1_12 --retain emp_H3 --layers 1-12 --steps 1500
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, feat_path, load_task_split
from unlearn_graddiff import RUNS_DIR, BalancedCycler, eval_ntp, ntp_loss
from unlearn_randlabel import pooled_layers


def parse_layers(spec, n):
    out = []
    for p in spec.split(","):
        a, b = p.split("-") if "-" in p else (p, p)
        out += list(range(int(a), int(b) + 1))
    if any(not 0 <= l < n for l in out):
        raise SystemExit(f"--layers outside 0..{n-1}")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--tag", default=None)
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--retain", nargs="+", default=["emp_H3"])
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--init-checkpoint", default=None)
    ap.add_argument("--layers", default="1-12")
    ap.add_argument("--steps", type=int, default=1500)
    ap.add_argument("--lr", type=float, default=1e-5)
    ap.add_argument("--alpha-sep", type=float, default=1.0, help="weight on class-mean collapse")
    ap.add_argument("--alpha-var", type=float, default=1.0, help="weight on spread preservation")
    ap.add_argument("--alpha-retain", type=float, default=1.0)
    ap.add_argument("--alpha-ntp", type=float, default=0.0)
    ap.add_argument("--match-cov", type=float, default=0.0,
                    help="weight on class-conditional covariance matching in the top-k PCs")
    ap.add_argument("--cov-k", type=int, default=32)
    ap.add_argument("--forget-batch-size", type=int, default=32)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--eval-batch-size", type=int, default=16)
    ap.add_argument("--eval-n", type=int, default=256)
    ap.add_argument("--eval-every", type=int, default=250)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    name = MODELS[args.model]
    tag = args.tag or f"GenomeOcean-{args.model}"
    tok = AutoTokenizer.from_pretrained(name)
    tok.padding_side = "right"
    model = AutoModelForCausalLM.from_pretrained(args.init_checkpoint or name,
                                                 dtype=torch.float32,
                                                 attn_implementation="sdpa").to(device)
    model.train()
    layers = parse_layers(args.layers, model.config.num_hidden_layers + 1)

    # base statistics: per-layer spread (the normaliser) and the starting class separation
    zf = np.load(feat_path(tag, args.forget, "train"))
    Xf = zf["X"].astype(np.float64)
    yf = zf["y"]
    gm = Xf.mean(1, keepdims=True)
    scale_all = ((Xf - gm) ** 2).sum(-1).mean(-1)
    sep0 = np.array([((Xf[l][yf == 1].mean(0) - Xf[l][yf == 0].mean(0)) ** 2).sum() / scale_all[l]
                     for l in range(Xf.shape[0])])
    scale = torch.tensor(scale_all[layers], dtype=torch.float32, device=device)
    print(f"[MOM] base class separation / spread per target layer: " +
          " ".join(f"{sep0[l]:.4f}" for l in layers), flush=True)
    fseqs_all, _ = load_task_split(args.forget, "train")
    fseqs = [fseqs_all[i] for i in zf["idx"]]
    cyc_f = BalancedCycler(yf, args.seed)

    # top-k PCs of the base forget features, for the optional covariance term
    V = None
    if args.match_cov > 0:
        V = []
        for l in layers:
            C = np.cov((Xf[l] - Xf[l].mean(0)).T)
            w, U = np.linalg.eigh(C)
            V.append(U[:, -args.cov_k:])
        V = torch.tensor(np.stack(V), dtype=torch.float32, device=device)   # (L, d, k)
        print(f"[MOM] covariance matching in top-{args.cov_k} PCs, weight {args.match_cov}",
              flush=True)

    # retain: anchor every sequence to its OWN base feature (non-contractive)
    R = {}
    for t in args.retain:
        z = np.load(feat_path(tag, t, "train"))
        s_all, _ = load_task_split(t, "train")
        gmr = z["X"].astype(np.float64).mean(1, keepdims=True)
        R[t] = {"T": torch.tensor(z["X"][layers].astype(np.float32)),          # CPU (L, N, d)
                "seqs": [s_all[i] for i in z["idx"]],
                "scale": torch.tensor((((z["X"].astype(np.float64) - gmr) ** 2).sum(-1).mean(-1))
                                      [layers], dtype=torch.float32, device=device),
                "n": len(z["y"])}
    r_pos = {t: 0 for t in args.retain}
    r_ord = {t: rng.permutation(R[t]["n"]) for t in args.retain}

    model.model.embed_tokens.weight.requires_grad_(False)
    trainable = [p for p in model.parameters() if p.requires_grad]
    print(f"[MOM] embeddings FROZEN; layers={layers}; forget_bs={args.forget_batch_size}; "
          f"steps={args.steps}; lr={args.lr}", flush=True)
    opt = torch.optim.AdamW(trainable, lr=args.lr, weight_decay=0.0)

    tasks = [args.forget] + args.retain
    before = eval_ntp(model, tok, tasks, args, device)
    print("[MOM] before dev CE: " + " ".join(f"{k}={v:.4f}" for k, v in before.items()), flush=True)

    log, evals, t0 = [], [{"step": 0, **before}], time.time()
    for step in range(1, args.steps + 1):
        opt.zero_grad(set_to_none=True)
        fb = cyc_f.take(args.forget_batch_size)
        yb = torch.as_tensor(yf[fb], device=device)
        P = pooled_layers(model, tok, [fseqs[i] for i in fb], layers, args.max_length, device)
        m0 = P[:, yb == 0].mean(1)                       # (L, d)
        m1 = P[:, yb == 1].mean(1)
        # UNBIASED class separation. E||mu1_hat - mu0_hat||^2 = ||mu1-mu0||^2 + (1/n0+1/n1)tr(Sw),
        # and with a handful of samples per class that second term DOMINATES: measured 0.987 at
        # batch 8 where the true separation is 0.0377, a 26x overestimate. Minimising the biased
        # version is therefore mostly an instruction to shrink tr(Sw) -- i.e. to collapse, the
        # failure mode this objective exists to avoid. Subtracting the noise term removes the bias
        # and, as a bonus, its gradient pushes within-class variance UP, which is anti-collapse
        # pressure in its own right (bounded by the L_var term below).
        n0 = int((yb == 0).sum()); n1 = int((yb == 1).sum())
        W = ((P[:, yb == 0] - m0[:, None]) ** 2).sum(-1).sum(-1) \
            + ((P[:, yb == 1] - m1[:, None]) ** 2).sum(-1).sum(-1)      # (L,) within scatter
        trSw = W / max(n0 + n1 - 2, 1)
        L_sep = ((((m1 - m0) ** 2).sum(-1) - (1.0 / max(n0, 1) + 1.0 / max(n1, 1)) * trSw)
                 / scale).mean()
        var_now = ((P - P.mean(1, keepdim=True)) ** 2).sum(-1).mean(-1)      # (L,)
        L_var = ((var_now / scale - 1.0) ** 2).mean()
        L_cov = torch.zeros((), device=device)
        if args.match_cov > 0:
            for li in range(len(layers)):
                A = (P[li, yb == 0] @ V[li]); B = (P[li, yb == 1] @ V[li])   # (n_c, k)
                CA = torch.cov(A.T); CB = torch.cov(B.T)
                L_cov = L_cov + ((CA - CB) ** 2).sum() / (scale[li] ** 2)
            L_cov = L_cov / len(layers)

        t = args.retain[rng.integers(len(args.retain))]
        if r_pos[t] + args.batch_size > R[t]["n"]:
            r_ord[t] = rng.permutation(R[t]["n"]); r_pos[t] = 0
        rb = r_ord[t][r_pos[t]: r_pos[t] + args.batch_size]; r_pos[t] += args.batch_size
        Pr = pooled_layers(model, tok, [R[t]["seqs"][i] for i in rb], layers, args.max_length, device)
        Tr = R[t]["T"][:, torch.as_tensor(rb), :].to(device)
        L_ret = ((((Pr - Tr) ** 2).sum(-1).mean(-1)) / R[t]["scale"]).mean()

        loss = args.alpha_sep * L_sep + args.alpha_var * L_var + args.alpha_retain * L_ret \
            + args.match_cov * L_cov
        L_ntp = None
        if args.alpha_ntp > 0:
            L_ntp = ntp_loss(model, tok, [R[t]["seqs"][i] for i in rb], args.max_length, device)
            loss = loss + args.alpha_ntp * L_ntp
        loss.backward()
        if args.grad_clip > 0:
            torch.nn.utils.clip_grad_norm_(trainable, args.grad_clip)
        opt.step()

        if step == 1 or step % 50 == 0:
            log.append({"step": step, "sep": L_sep.item(), "var": L_var.item(),
                        "retain": L_ret.item(), "cov": L_cov.item()})
            print(f"[MOM] step {step}/{args.steps}: sep={L_sep.item():.5f} var={L_var.item():.4f} "
                  f"retain({t})={L_ret.item():.4f}"
                  + (f" cov={L_cov.item():.4f}" if args.match_cov > 0 else ""), flush=True)
        if step % args.eval_every == 0 or step == args.steps:
            e = eval_ntp(model, tok, tasks, args, device)
            evals.append({"step": step, **e})
            print(f"[MOM] eval {step}: " + " ".join(f"{k}={v:.4f}" for k, v in e.items()), flush=True)

    run_dir = RUNS_DIR / args.run_name
    (run_dir / "model").mkdir(parents=True, exist_ok=True)
    model.to(torch.bfloat16).save_pretrained(run_dir / "model")
    tok.save_pretrained(run_dir / "model")
    (run_dir / "result.json").write_text(json.dumps(
        {"args": vars(args), "elapsed_sec": time.time() - t0, "base_sep": sep0.tolist(),
         "before": before, "evals": evals, "log": log}, indent=2, default=float) + "\n")
    print(f"[MOM] done in {time.time() - t0:.0f}s; saved {run_dir}", flush=True)


if __name__ == "__main__":
    main()
