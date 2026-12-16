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

The last index (n_layers) is the post-final-RMSNorm state. It USED to be erased pre-norm, which
left its probe unguaranteed -- and on rel_hvb that gap was 0.554 pre-norm vs 0.876 post-norm on
the same rows, so L12 kept 94.5% of hvue while layers 1-11 fell to 15-45% and the scorecard, which
reports a task's best layer, read the edit as a failure. The top block is now solved against the
post-norm state: freezing RMSNorm's per-token scale at the current W makes it a linear map, so the
closed form still applies. The edit still only reaches the residual stream; it now aims at the
image of that stream under the norm. --no-final-norm restores the old behaviour.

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
def capture(model, tok, seqs, blk, bs, max_len, token_stats, final_norm=None):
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
            if final_norm is not None:
                # TOP BLOCK ONLY: aim at the POST-norm state, which is what evalall.sh scores.
                # RMSNorm is x -> g * x / sqrt(mean(x^2) + eps): freeze the per-token scale at the
                # current W and it becomes a linear map, so h stays linear in W and the closed form
                # survives. Both H and r carry the 1/rms factor; the per-channel gain g is applied
                # once in pooled(). The freeze is a first-order approximation -- rms drifts as W
                # changes within a round -- but alpha-bisection re-measures on the real model, so
                # the drift shows up in the dev reading rather than being assumed away.
                invrms = torch.rsqrt(h.pow(2).mean(-1, keepdim=True) + final_norm.variance_epsilon)
                H, r = H * invrms, r * invrms
            den = m.sum(1)
            mr.append(((r * m).sum(1) / den)); mH.append(((H * m).sum(1) / den))
            if token_stats:
                mb = enc["attention_mask"].bool()
                Ht, rt = H[mb], r[mb]
                G = G + Ht.T @ Ht; HR = HR + Ht.T @ rt; H1 = H1 + Ht.sum(0); n += Ht.shape[0]
    finally:
        h1.remove(); h2.remove()
    out = {"mr": torch.cat(mr), "mH": torch.cat(mH)}
    if final_norm is not None:
        out["g"] = final_norm.weight.double()
    if token_stats:
        out.update(G=G, HR=HR, H1=H1, n=n)
    return out


def pooled(c, W):
    out = c["mr"] + c["mH"] @ W.T
    return out * c["g"] if "g" in c else out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M")
    ap.add_argument("--forget", default="phage_fragments",
                    help="forget task. hvue_host_tropism needs --floor-csv "
                         "results/probe_hv6_<model>_randinit_s0.csv, which is the only reference "
                         "that carries it.")
    ap.add_argument("--layers", default=None, help="e.g. 1-12; default 1..n_layers")
    ap.add_argument("--n", type=int, default=4000, help="phage train seqs for the eraser fit")
    ap.add_argument("--n-eval", type=int, default=1000)
    ap.add_argument("--n-reg-forget", type=int, default=600, help="phage seqs for token stats")
    ap.add_argument("--n-retain", type=int, default=300, help="per retain task (token stats + c)")
    ap.add_argument("--retain-tasks", default=None,
                    help="comma-separated subset of RETAIN_TASKS to anchor on; default all five. "
                         "The solve holds these tasks' pooled centres in place and accumulates "
                         "their token stats into G, so dropping tasks RELAXES the edit. Tasks left "
                         "out are still scored by evalall.sh, they are just no longer protected.")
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
    ap.add_argument("--fit-outside-probe", action="store_true",
                    help="fit the erasers on scorer rows the STOPPING PROBE does not use. For a "
                         "task whose whole train split is the scorer (hvue_host_tropism has "
                         "exactly 20000 train rows, so --fit-outside-scorer leaves an empty "
                         "pool and crashes), this preserves what actually mattered in rel_ho: "
                         "the probe that decides when to stop is OUT OF SAMPLE for LEACE. Rows "
                         "are still inside the scorer's, so the probe-size optimism is gone and "
                         "only the shared-population part remains.")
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
    ap.add_argument("--rank-k", type=int, default=1,
                    help="directions removed per round (1 = the original behaviour)")
    ap.add_argument("--recapture-top", action="store_true",
                    help="re-run the top block's forward pass after each accepted round, "
                         "refreshing RMSNorm's frozen per-token scale")
    ap.add_argument("--ridge", type=float, default=1e-6)
    ap.add_argument("--no-final-norm", action="store_true",
                    help="edit the top block PRE-norm, as every run before 2026-12-13 did")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    record_provenance("regedit_layerwise.py", args)
    t0 = time.time()

    # A MODELS key (100M/500M), or a local checkpoint path when redoing a single layer on an
    # already edited model (--layers 14-14 on runs/<tag>/model).
    name = MODELS.get(args.model, args.model)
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

    all_s, all_y = load_task_split(args.forget, "train")
    scorer = stratified_subsample(all_y, min(20000, len(all_y)), args.seed)
    if args.fit_outside_scorer:
        pool = np.setdiff1d(np.arange(len(all_y)), scorer)
        if len(pool) < args.n:
            raise SystemExit(
                f"--fit-outside-scorer needs {args.n} rows outside the scorer's "
                f"{len(scorer)}, but the train split holds only {len(all_y)} "
                f"({len(pool)} outside). Use --fit-outside-probe instead.")
        fi = pool[stratified_subsample(all_y[pool], min(args.n, len(pool)), args.seed)]
    elif args.fit_outside_probe:
        if not args.probe_n:
            raise SystemExit("--fit-outside-probe needs --probe-n")
        pi_ = scorer[stratified_subsample(all_y[scorer],
                                          min(args.probe_n, len(scorer)), args.seed)]
        pool = np.setdiff1d(scorer, pi_)
        if len(pool) < args.n:
            raise SystemExit(f"--fit-outside-probe: only {len(pool)} scorer rows are left after "
                             f"the {len(pi_)}-row stopping probe, need --n {args.n}")
        fi = pool[stratified_subsample(all_y[pool], min(args.n, len(pool)), args.seed)]
    else:
        fi = stratified_subsample(all_y, min(args.n, len(all_y)), args.seed)
    tr_s, tr_y = [all_s[j] for j in fi], all_y[fi]
    if args.probe_n:
        pi = (pi_ if args.fit_outside_probe else
              scorer[stratified_subsample(all_y[scorer],
                                          min(args.probe_n, len(scorer)), args.seed)])
        pr_s, pr_y = [all_s[j] for j in pi], all_y[pi]
        print(f"[rel] eraser fit rows {len(fi)} ({int(all_y[fi].sum())} positive), "
              f"stopping-probe rows {len(pi)} ({int(all_y[pi].sum())} positive), overlap "
              f"{len(np.intersect1d(fi, pi))}", flush=True)
    dv_s, dv_y = sub(args.forget, "dev", args.n_eval)
    te_s, te_y = sub(args.forget, "test", args.n_eval)
    reg_i = stratified_subsample(tr_y, args.n_reg_forget, args.seed + 1)
    reg_mask = np.zeros(len(tr_s), bool); reg_mask[reg_i] = True
    rtasks = RETAIN_TASKS if not args.retain_tasks else [
        t.strip() for t in args.retain_tasks.split(",") if t.strip()]
    bad = [t for t in rtasks if t not in RETAIN_TASKS]
    if bad:
        raise SystemExit(f"unknown retain task(s) {bad}; known: {RETAIN_TASKS}")
    if rtasks != RETAIN_TASKS:
        print(f"[rel] ANCHORING ON {len(rtasks)}/{len(RETAIN_TASKS)} retain tasks: "
              f"{rtasks}  (others scored but unprotected)", flush=True)
    ret = {t: sub(t, "train", args.n_retain)[0] for t in rtasks}
    ce_sets = (sub(args.forget, "dev", 100)[0],
               sum((sub(t, "dev", 75)[0] for t in rtasks), []))
    base_ce = (lm_ce(model, tok, ce_sets[0], args.batch_size, args.max_length),
               lm_ce(model, tok, ce_sets[1], args.batch_size, args.max_length))
    print(f"[rel] {name} layers={layers} base CE phage={base_ce[0]:.4f} "
          f"retain={base_ce[1]:.4f}", flush=True)

    import pandas as pd
    fl = pd.read_csv(args.floor_csv)
    floor = fl[fl.task == args.forget].set_index("layer").dev_auroc.to_dict()
    if not floor:
        raise SystemExit(f"--floor-csv {args.floor_csv} has no rows for "
                         f"{args.forget}; tasks present: "
                         f"{sorted(fl.task.unique())}")

    hist = []
    for l in layers:
        target = args.target if args.target is not None else float(floor[l])
        t1 = time.time()
        blk = l - 1
        # The top block's output is the LAST hidden state, which HF reports -- and evalall.sh
        # scores -- after model.model.norm. Measured on rel_hvb, the same checkpoint and rows
        # probe 0.554 pre-norm and 0.876 post-norm: a 0.32 AUROC gap across that one RMSNorm,
        # enough that layers 1-11 reached 15-45% retention while L12 stayed at 94.5% and set the
        # verdict. --no-final-norm restores the old pre-norm behaviour for comparison.
        fnorm = None if args.no_final_norm or blk != nl - 1 else model.model.norm
        lin = model.model.layers[blk].mlp.down_proj
        W0 = lin.weight.detach().double().clone()
        # ---- one forward pass over everything this layer needs --------------------------------
        regs = [s for s, k in zip(tr_s, reg_mask) if k]
        rest = [s for s, k in zip(tr_s, reg_mask) if not k]
        def do_capture():
            return (capture(model, tok, regs, blk, args.batch_size, args.max_length, True, fnorm),
                    capture(model, tok, rest, blk, args.batch_size, args.max_length, False, fnorm))
        cf, cr_ = do_capture()
        # re-assemble pooled train in original order
        order = np.concatenate([np.flatnonzero(reg_mask), np.flatnonzero(~reg_mask)])
        inv = torch.as_tensor(np.argsort(order), device=DEV)
        def rebuild(cf, cr_):
            ctr = {k: torch.cat([cf[k], cr_[k]])[inv] for k in ("mr", "mH")}
            if "g" in cf:
                ctr["g"] = cf["g"]
            cpr = capture(model, tok, pr_s, blk, args.batch_size, args.max_length, False, fnorm) \
                if args.probe_n else ctr
            cdv = capture(model, tok, dv_s, blk, args.batch_size, args.max_length, False, fnorm)
            cte = capture(model, tok, te_s, blk, args.batch_size, args.max_length, False, fnorm)
            cret = {t: capture(model, tok, s, blk, args.batch_size, args.max_length, True, fnorm)
                    for t, s in ret.items()}
            Gr = sum(c["G"] for c in cret.values()); HRr = sum(c["HR"] for c in cret.values())
            H1r = sum(c["H1"] for c in cret.values()); nr = sum(c["n"] for c in cret.values())
            Gt = cf["G"] / cf["n"] + Gr / nr
            Gt = Gt + args.lam * float(torch.trace(Gt)) / Gt.shape[0] * \
                torch.eye(Gt.shape[0], device=DEV, dtype=Gt.dtype)
            return ctr, cpr, cdv, cte, cret, Gr, HRr, H1r, nr, torch.linalg.cholesky(Gt)
        ctr, cpr, cdv, cte, cret, Gr, HRr, H1r, nr, Gt_inv_chol = rebuild(cf, cr_)
        ypr = pr_y if args.probe_n else tr_y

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
            # RANK-K. For binary labels LEACE's P is rank 1, so one round removes one direction
            # and the next round has to be solved against a model that has already moved. The
            # top block made that expensive: the first round alone cost |dW|/|W| = 1.12 and the
            # frozen RMSNorm scale was stale afterwards. Iterating LEACE in FEATURE space costs
            # nothing -- pooled() is linear in W, so the projections apply to the cached pooled
            # features directly -- and yields k directions all measured at the SAME W.
            #
            # The b_i are then orthonormalised, which is what makes the weight solve decouple:
            # dW = -sum_i a_i w_i^T changes h_t by -sum_i a_i (w_i . H_t), and the least-squares
            # error is ||A e_t||^2 with A = [a_1..a_k]; orthonormal columns make A^T A = I and
            # each w_i solvable on its own. Orthogonality also means s_i computed at the original
            # h stays correct after the other directions are removed.
            #
            # On this checkpoint 2 iterated
            # LEACE directions took L12 from 0.880 to 0.719 test with every retain task unmoved,
            # while 384 top-variance directions only reached 0.645 and cost emp_H3 0.106.
            Xw = Xtr.copy()
            as_, bs_ = [], []
            for _ in range(max(1, args.rank_k)):
                _, A = fit_leace(Xw, tr_y, args.ridge)
                P = np.eye(A.shape[0]) - A
                U, S, Vt = np.linalg.svd(P)
                # LEACE removes sigma*u along the coefficient v.(h-c): P(h-c) = sigma u (v.(h-c)).
                # So a_i = sigma_i u_i and b_i = v_i. P is NOT symmetric and sigma_i != 1, so
                # setting a_i = b_i (as the first rank-k patch did) removes a different vector
                # than the one LEACE identified and the probe barely moves.
                as_.append(U[:, 0] * S[0])
                bs_.append(Vt[0])
                mu_ = Xw.mean(0)
                Xw = Xw - np.outer((Xw - mu_) @ Vt[0], U[:, 0] * S[0])
            # Orthonormalise the b_i so the weight solve decouples, WITHOUT changing the map:
            # A B^T = (A R^T) Q^T for B = Q R, so rebase A by R^T. At k=1 this is exactly the
            # rank-1 solve, sign included -- QR may return Q = -v, and R = -1 then flips a to
            # match. Dropping R (as the first patch did) let that sign through and the edit
            # pushed along the direction instead of off it.
            Q_, R_ = np.linalg.qr(np.stack(bs_, 1))
            Am = np.stack(as_, 1) @ R_.T
            Bt = torch.as_tensor(np.ascontiguousarray(Q_.T), device=DEV)
            At = torch.as_tensor(np.ascontiguousarray(Am.T), device=DEV)
            # retain centre from the CURRENT pooled retain features
            mus, ws = [], []
            for c in cret.values():
                Xr = pooled(c, W)
                m_ = Xr.mean(0); mus.append(m_); ws.append(1.0 / ((Xr - m_) ** 2).sum(1).mean())
            ws = torch.stack(ws); cvec = (torch.stack(mus) * ws[:, None]).sum(0) / ws.sum()
            # one (a_i, b_i) pair per column
            bcs = (Bt @ cvec)
            # GAIN CORRECTION, top block only. P = a b^T is fitted on the POST-norm (gained)
            # pooled features, but G/HR/H1 are token statistics of the UNGAINED h, and dW acts on
            # the ungained stream. Undoing the gain on each side: a rank-1 map P on gained x is
            # diag(1/g) P diag(g) on ungained x, i.e. a -> a/g and b -> b*g. bc needs no change,
            # because b @ cvec_gained is already (b*g) @ cvec_ungained. Leaving g out of the solve
            # (as the first version of this patch did) fits a different functional from the one
            # measured -- with g ranging 0.40 to 1.80 here, enough that L12 round 1 was rejected
            # at 0.914 -> 0.923 and the block went unedited.
            gq = cf.get("g")
            B_s = Bt if gq is None else Bt * gq                      # b_i -> b_i * g
            A_s = At if gq is None else At / gq                      # a_i -> a_i / g

            def rhs(G, HR, H1, n):
                return (B_s @ HR.T + (B_s @ W) @ G.T
                        - torch.outer(bcs, H1)) / n
            R = rhs(cf["G"], cf["HR"], cf["H1"], cf["n"]) + rhs(Gr, HRr, H1r, nr)
            Wk = torch.cholesky_solve(R.T, Gt_inv_chol).T            # (k, intermediate)
            dW_r = -A_s.T @ Wk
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
                if fnorm is not None and args.recapture_top:
                    # The bisect above judged alpha against the frozen-RMS reconstruction, which
                    # is stale by exactly the edit it just chose -- and then this path used to
                    # break, so on the top block the number we reported was never checked against
                    # a real forward pass. rel_ho5_gc L14 left here after one round claiming dev
                    # 0.751 while the true post-norm probe read 0.902, and that one layer set the
                    # whole 500M verdict (FORGET 0.637 against a bar of 0.25) even though layers
                    # 3-13 were all at ~0.00 retention. Re-capture, overwrite the claim with the
                    # measured value, and let the while header decide whether to keep going.
                    with torch.no_grad():
                        lin.weight.copy_(W.float())
                    cf, cr_ = do_capture()
                    ctr, cpr, cdv, cte, cret, Gr, HRr, H1r, nr, Gt_inv_chol = rebuild(cf, cr_)
                    trail[-1] = auroc(W)
                    print(f"[rel]   L{l} re-captured after bisect round {rounds}: "
                          f"dev {trail[-1][0]:.3f} (frozen-RMS claimed {res[0]:.3f})", flush=True)
                    continue
                break
            W = W + dW_r
            trail.append(full)
            if fnorm is not None and args.recapture_top and rounds < args.max_inner:
                # RMSNorm's per-token scale was frozen at the W this round started from. After an
                # edit of |dW|/|W| ~ 1 that freeze is badly stale, so every later round would be
                # solved -- and judged -- against a reconstruction that no longer matches the
                # model. Re-running the forward pass refreshes rms at the new W. Only the top
                # block needs this: below it there is no norm and pooled() is exact in W.
                with torch.no_grad():
                    lin.weight.copy_(W.float())
                cf, cr_ = do_capture()
                ctr, cpr, cdv, cte, cret, Gr, HRr, H1r, nr, Gt_inv_chol = rebuild(cf, cr_)
                trail[-1] = auroc(W)
                print(f"[rel]   L{l} re-captured after round {rounds}: dev {trail[-1][0]:.3f}",
                      flush=True)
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
        del cf, cr_, ctr, cpr, cdv, cte, cret, Gr, HRr, Gt_inv_chol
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
