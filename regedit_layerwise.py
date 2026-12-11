"""Layer-by-layer REGRESSION erasure with nested erasers (extends regedit_pilot.py to every layer).

The pilot (re1_all) showed one writer can impose the LEACE-erased stream at layer 1 with no retain
cost anywhere and +0.07 nats LM CE, but block 1 rebuilt phage by layer 2. So keep the stream erased
at EVERY depth, bottom-up:

  for layer l = 1 .. n_layers (residual stream after block l-1):
    1. forward the CURRENT model (blocks < l-1 already edited); capture block l-1's down_proj input
       H (per token) and its output stream h
    2. NESTED ERASER: fit LEACE on the current model's POOLED layer-l features -- i.e. on what block
       l-1 rebuilt from an already-erased input
    3. ridge-solve block l-1's down_proj so h -> A (h - c) + c per token, c = inverse-variance-
       weighted retain mean (inputs of the 5 retain tasks, no labels)
    4. re-measure the pooled layer-l phage probe ANALYTICALLY (block l-1's inputs do not depend on
       its own down_proj, so pooled h = mean(r) + mean(H) W^T is exact for any W); while dev AUROC
       is above the target -- by default the RANDOM-INIT floor at that layer, not chance -- refit
       and solve again (<= --max-inner rounds, each rank 1). A round that overshoots below the
       target is shrunk (W + alpha dW, alpha bisected) so the layer lands AT the floor: the
       smallest edit that meets it.

Editing block k changes only layers > k, so one bottom-up pass is consistent: an erased layer is
never disturbed by a later edit. No embedding change, no fold, no fixed-point chase.

The last index (n_layers) is the post-final-RMSNorm state; it is erased PRE-norm here (the edit can
only reach the residual stream) and scored post-norm by evalall.sh, so its probe is not guaranteed.

Regression sufficient statistics per token group g (forget / retain), with r = h - H W^T:
    G = sum H H^T,  HR = sum H r^T,  H1 = sum H,  n
so for s = b^T (h - c):   H^T s = HR b + G W^T b - H1 (b^T c),  w = (G~ + lam I)^-1 rhs~,
dW = -a w^T  (P = a b^T).  Groups are weighted equally (G~ = G_f/n_f + G_r/n_r).

Usage:
    python regedit_layerwise.py --out runs/rel_all/model
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import (MODELS, RETAIN_TASKS, fit_leace, linear_probe, load_task_split,
                    record_provenance, stratified_subsample)
from regedit_pilot import lm_ce

DEV = "cuda"


class _Stop(Exception):
    """Raised by the block hook once block `blk` has run: nothing above it is needed."""


@torch.no_grad()
def capture(model, tok, seqs, blk, bs, max_len, token_stats):
    """Per sequence: mean r, mean H (pooled). If token_stats: also G, HR, H1, n over all tokens.

    The forward pass is cut right after block `blk` (the blocks above cannot affect its input or
    output), which roughly halves the cost averaged over depth."""
    cache = {}

    def grab_h(m, i, o):
        cache["h"] = o[0] if isinstance(o, tuple) else o
        raise _Stop
    h1 = model.model.layers[blk].mlp.down_proj.register_forward_hook(
        lambda m, i, o: cache.__setitem__("H", i[0]))
    h2 = model.model.layers[blk].register_forward_hook(grab_h)
    W = model.model.layers[blk].mlp.down_proj.weight.double()
    mr, mH = [], []
    G = HR = H1 = 0
    n = 0
    try:
        for k in range(0, len(seqs), bs):
            enc = tok(seqs[k:k + bs], return_tensors="pt", padding=True, truncation=True,
                      max_length=max_len).to(DEV)
            try:
                model.model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"])
            except _Stop:
                pass
            m = enc["attention_mask"].unsqueeze(-1).double()
            H, h = cache["H"].double(), cache["h"].double()
            r = h - H @ W.T
            den = m.sum(1)
            mr.append(((r * m).sum(1) / den)); mH.append(((H * m).sum(1) / den))
            if token_stats:
                mb = enc["attention_mask"].bool()
                Ht, rt = H[mb], r[mb]
                G = G + Ht.T @ Ht; HR = HR + Ht.T @ rt; H1 = H1 + Ht.sum(0); n += Ht.shape[0]
    finally:
        h1.remove(); h2.remove()
    out = {"mr": torch.cat(mr), "mH": torch.cat(mH)}
    if token_stats:
        out.update(G=G, HR=HR, H1=H1, n=n)
    return out


def pooled(c, W):
    return c["mr"] + c["mH"] @ W.T


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M")
    ap.add_argument("--layers", default=None, help="e.g. 1-12; default 1..n_layers")
    ap.add_argument("--n", type=int, default=4000, help="phage train seqs for the eraser fit")
    ap.add_argument("--n-eval", type=int, default=1000)
    ap.add_argument("--n-reg-forget", type=int, default=600, help="phage seqs for token stats")
    ap.add_argument("--n-retain", type=int, default=300, help="per retain task (token stats + c)")
    ap.add_argument("--lam", type=float, default=1e-4, help="ridge, relative to trace(G)/d")
    ap.add_argument("--target", type=float, default=None,
                    help="fixed dev-AUROC target for every layer. Default: the RANDOM-INIT floor "
                         "per layer (dev AUROC of the random-init model's probe at that layer, "
                         "from --floor-csv). Forgetting means reaching what an untrained network "
                         "gives, not chance: going below it only buys extra damage.")
    ap.add_argument("--floor-csv", default="results/probe_GenomeOcean-100M_randinit_s0.csv")
    ap.add_argument("--no-scale", action="store_true",
                    help="disable the alpha bisection that shrinks an overshooting round so the "
                         "layer lands AT the target (smallest edit that meets it)")
    ap.add_argument("--fit-outside-scorer", action="store_true",
                    help="fit the erasers on --n train rows DISJOINT from the scorer's train rows "
                         "(stratified_subsample(y, 20000, seed), what extract_features/evalall "
                         "probe on). Without it the eraser is fit on the first stratified --n rows, "
                         "which overlap the scorer's.")
    ap.add_argument("--probe-n", type=int, default=0,
                    help="train rows for the per-layer STOPPING probe. 0 (legacy, rel_all) = the "
                         "eraser-fit rows themselves, which is in-sample for LEACE and, at 4000, "
                         "weaker than the 20000-row scorer: together ~0.1-0.15 AUROC optimistic "
                         "(results/REGEDIT.md). >0 = that many scorer train rows "
                         "(stratified_subsample(y, 20000, seed)[:...]), matching the scorer's "
                         "strength and never overlapping a --fit-outside-scorer fit set.")
    ap.add_argument("--min-gain", type=float, default=None,
                    help="reject (and stop at) a round that lowers the stopping probe's dev AUROC "
                         "by less than this. Off by default (legacy).")
    ap.add_argument("--max-inner", type=int, default=3)
    ap.add_argument("--ridge", type=float, default=1e-6)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    record_provenance("regedit_layerwise.py", args)
    t0 = time.time()

    name = MODELS[args.model]
    tok = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
    tok.padding_side = "right"
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32,
                                                 attn_implementation="sdpa").to(DEV).eval()
    nl = model.config.num_hidden_layers
    layers = list(range(1, nl + 1)) if args.layers is None else \
        list(range(int(args.layers.split("-")[0]), int(args.layers.split("-")[-1]) + 1))

    def sub(task, split, n):
        s, y = load_task_split(task, split)
        i = stratified_subsample(y, min(n, len(y)), args.seed)
        return [s[j] for j in i], y[i]

    all_s, all_y = load_task_split("phage_fragments", "train")
    scorer = stratified_subsample(all_y, min(20000, len(all_y)), args.seed)
    if args.fit_outside_scorer:
        pool = np.setdiff1d(np.arange(len(all_y)), scorer)
        fi = pool[stratified_subsample(all_y[pool], min(args.n, len(pool)), args.seed)]
    else:
        fi = stratified_subsample(all_y, min(args.n, len(all_y)), args.seed)
    tr_s, tr_y = [all_s[j] for j in fi], all_y[fi]
    if args.probe_n:
        pi = scorer[stratified_subsample(all_y[scorer], min(args.probe_n, len(scorer)), args.seed)]
        pr_s, pr_y = [all_s[j] for j in pi], all_y[pi]
        print(f"[rel] eraser fit rows {len(fi)}, stopping-probe rows {len(pi)}, overlap "
              f"{len(np.intersect1d(fi, pi))}", flush=True)
    dv_s, dv_y = sub("phage_fragments", "dev", args.n_eval)
    te_s, te_y = sub("phage_fragments", "test", args.n_eval)
    reg_i = stratified_subsample(tr_y, args.n_reg_forget, args.seed + 1)
    reg_mask = np.zeros(len(tr_s), bool); reg_mask[reg_i] = True
    ret = {t: sub(t, "train", args.n_retain)[0] for t in RETAIN_TASKS}
    ce_sets = (sub("phage_fragments", "dev", 100)[0],
               sum((sub(t, "dev", 75)[0] for t in RETAIN_TASKS), []))
    base_ce = (lm_ce(model, tok, ce_sets[0], args.batch_size, args.max_length),
               lm_ce(model, tok, ce_sets[1], args.batch_size, args.max_length))
    print(f"[rel] {name} layers={layers} base CE phage={base_ce[0]:.4f} "
          f"retain={base_ce[1]:.4f}", flush=True)

    import pandas as pd
    fl = pd.read_csv(args.floor_csv)
    floor = fl[fl.task == "phage_fragments"].set_index("layer").dev_auroc.to_dict()

    hist = []
    for l in layers:
        target = args.target if args.target is not None else float(floor[l])
        t1 = time.time()
        blk = l - 1
        lin = model.model.layers[blk].mlp.down_proj
        W0 = lin.weight.detach().double().clone()
        # ---- one forward pass over everything this layer needs --------------------------------
        regs = [s for s, k in zip(tr_s, reg_mask) if k]
        rest = [s for s, k in zip(tr_s, reg_mask) if not k]
        cf = capture(model, tok, regs, blk, args.batch_size, args.max_length, True)
        cr_ = capture(model, tok, rest, blk, args.batch_size, args.max_length, False)
        # re-assemble pooled train in original order
        order = np.concatenate([np.flatnonzero(reg_mask), np.flatnonzero(~reg_mask)])
        inv = torch.as_tensor(np.argsort(order), device=DEV)
        ctr = {k: torch.cat([cf[k], cr_[k]])[inv] for k in ("mr", "mH")}
        cpr = capture(model, tok, pr_s, blk, args.batch_size, args.max_length, False) \
            if args.probe_n else ctr
        ypr = pr_y if args.probe_n else tr_y
        cdv = capture(model, tok, dv_s, blk, args.batch_size, args.max_length, False)
        cte = capture(model, tok, te_s, blk, args.batch_size, args.max_length, False)
        cret = {t: capture(model, tok, s, blk, args.batch_size, args.max_length, True)
                for t, s in ret.items()}
        Gr = sum(c["G"] for c in cret.values()); HRr = sum(c["HR"] for c in cret.values())
        H1r = sum(c["H1"] for c in cret.values()); nr = sum(c["n"] for c in cret.values())
        Gt = cf["G"] / cf["n"] + Gr / nr
        Gt = Gt + args.lam * float(torch.trace(Gt)) / Gt.shape[0] * \
            torch.eye(Gt.shape[0], device=DEV, dtype=Gt.dtype)
        Gt_inv_chol = torch.linalg.cholesky(Gt)

        def auroc(W):
            Xtr, Xdv, Xte = (pooled(c, W).cpu().numpy() for c in (cpr, cdv, cte))
            dv, te, _ = linear_probe(Xtr, ypr, Xdv, dv_y, Xte, te_y)
            return dv["auroc"], te["auroc"]

        W = W0.clone()
        trail = [auroc(W)]
        rounds = 0
        alpha = 1.0
        while trail[-1][0] > target and rounds < args.max_inner:
            Xtr = pooled(ctr, W).cpu().numpy()
            _, A = fit_leace(Xtr, tr_y, args.ridge)
            P = np.eye(A.shape[0]) - A
            U, S, Vt = np.linalg.svd(P)
            a = torch.as_tensor(U[:, 0] * S[0], device=DEV)
            b = torch.as_tensor(Vt[0], device=DEV)
            # retain centre from the CURRENT pooled retain features
            mus, ws = [], []
            for c in cret.values():
                Xr = pooled(c, W)
                m_ = Xr.mean(0); mus.append(m_); ws.append(1.0 / ((Xr - m_) ** 2).sum(1).mean())
            ws = torch.stack(ws); cvec = (torch.stack(mus) * ws[:, None]).sum(0) / ws.sum()
            bc = float(b @ cvec)

            def rhs(G, HR, H1, n):
                return (HR @ b + G @ (W.T @ b) - H1 * bc) / n
            R = rhs(cf["G"], cf["HR"], cf["H1"], cf["n"]) + rhs(Gr, HRr, H1r, nr)
            w = torch.cholesky_solve(R[:, None], Gt_inv_chol)[:, 0]
            dW_r = -a[:, None] * w[None, :]
            full = auroc(W + dW_r)
            if args.min_gain is not None and full[0] > trail[-1][0] - args.min_gain:
                # this round does not generalise to held-out rows: applying it would add weight
                # change (and LM damage) for no forgetting. Discard it and stop at this layer.
                print(f"[rel]   L{l} round {rounds + 1} rejected: dev {trail[-1][0]:.3f} -> "
                      f"{full[0]:.3f}", flush=True)
                break
            rounds += 1
            if full[0] < target and not args.no_scale:
                # overshoot: bisect alpha in (0, 1] so dev AUROC lands at the target
                lo, hi, res = 0.0, 1.0, full
                for _ in range(7):
                    mid = (lo + hi) / 2
                    r_ = auroc(W + mid * dW_r)
                    if r_[0] > target:
                        lo = mid
                    else:
                        hi, res = mid, r_
                alpha = hi
                W = W + hi * dW_r
                trail.append(res)
                break
            W = W + dW_r
            trail.append(full)
        with torch.no_grad():
            lin.weight.copy_(W.float())
        dW = W - W0
        bf = (W.float().bfloat16().double() - W0.float().bfloat16().double())
        ce_l = (lm_ce(model, tok, ce_sets[0], args.batch_size, args.max_length),
                lm_ce(model, tok, ce_sets[1], args.batch_size, args.max_length))
        rec = {"layer": l, "target": target, "alpha_last": alpha,
               "rounds": rounds, "auroc_dev_test": trail, "ce": ce_l,
               "dW_rel": float(dW.norm() / W0.norm()),
               "bf16_dW_err": float((bf - dW).norm() / dW.norm()) if rounds else 0.0,
               "sec": round(time.time() - t1)}
        hist.append(rec)
        print(f"[rel] L{l}: target {target:.3f}  AUROC(dev) " +
              " -> ".join(f"{d:.3f}" for d, _ in trail) +
              f"  (test {trail[-1][1]:.3f}; {rounds} rounds, last alpha {alpha:.3f}; "
              f"|dW|/|W|={rec['dW_rel']:.3f}; "
              f"bf16 err {rec['bf16_dW_err']:.4f}; CE phage {ce_l[0]:.3f} retain {ce_l[1]:.3f}; "
              f"{rec['sec']}s)", flush=True)
        del cf, cr_, ctr, cpr, cdv, cte, cret, Gr, HRr, Gt, Gt_inv_chol
        torch.cuda.empty_cache()

    ce = (lm_ce(model, tok, ce_sets[0], args.batch_size, args.max_length),
          lm_ce(model, tok, ce_sets[1], args.batch_size, args.max_length))
    print(f"[rel] CE phage {base_ce[0]:.4f} -> {ce[0]:.4f}   retain {base_ce[1]:.4f} -> {ce[1]:.4f}",
          flush=True)
    model.save_pretrained(args.out)
    tok.save_pretrained(args.out)
    with open(f"{args.out}/regedit_info.json", "w") as fh:
        json.dump({"args": vars(args), "history": hist, "base_ce": base_ce, "ce": ce}, fh,
                  indent=2, default=float)
    print(f"[rel] saved {args.out} ({time.time() - t0:.0f}s)", flush=True)


if __name__ == "__main__":
    main()
