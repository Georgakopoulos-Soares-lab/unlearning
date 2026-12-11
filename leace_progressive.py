"""Progressive (cascading) weight-level LEACE: erase layer by layer, each on the modified model.

Motivation: a single fold at layer L is undone immediately. Erasing the phage direction from the
embedding table drives the layer-0 probe to chance (0.505) but block 0 rebuilds it to 0.919 by
layer 1 -- the concept is COMPUTABLE from the surviving 767 dimensions, not stored in the removed
direction. See results/PROBE_AUROC_leace_fold_L0.md.

Fix: fold A into EVERY writer into the residual stream, not only those below L:

    embed_tokens.weight <- embed_tokens.weight @ A.T
    o_proj_i.weight     <- A @ o_proj_i.weight       for ALL blocks i
    down_proj_i.weight  <- A @ down_proj_i.weight    for ALL blocks i

Then h_l lies in range(A) at every depth l and no block can write into the erased direction.
This is exact and stable because LEACE's P is idempotent (P = W^-1 U U^T W with U^T U = I, so
P^2 = P): the residual skip carries an already-erased stream, and re-projecting it is a no-op.

Progressive schedule: fit A_0 at layer 0 on the base model, fold everywhere; re-extract at layer
1 FROM THE MODIFIED MODEL, fit A_1, fold everywhere; ... Each round strips one more direction, so
after k rounds the stream is confined to an intersection of co-rank <= k. Because A_1 A_0 is not
itself a projection, the layer-0 constraint can drift; --sweeps > 1 repeats the pass (alternating
projections) to converge.

Cost note: the fold is 25 matmuls; all the time goes on re-extracting features each round.

Usage:
    python leace_progressive.py --layers 0-12 --out runs/leace_prog/model
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, fit_leace, linear_probe, load_task_split, stratified_subsample


@torch.no_grad()
def pooled_all(model, tok, seqs, device, max_length=2048, batch_size=8):
    """Mean-pooled hidden states for EVERY layer in one forward pass.

    `pooled` runs a full forward and keeps one layer; the other 12 are already computed. Measuring
    all of them costs nothing extra and is the only way to see whether an erasure at layer l
    survives the folds performed at deeper layers (A_j A_i is not a projection, so it may not).
    """
    outs = None
    for i in range(0, len(seqs), batch_size):
        enc = tok(seqs[i:i + batch_size], return_tensors="pt", padding=True,
                  truncation=True, max_length=max_length).to(device)
        hs = model.model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                         output_hidden_states=True).hidden_states
        m = enc["attention_mask"].unsqueeze(-1).float()
        den = m.sum(1).clamp(min=1.0)
        if outs is None:
            outs = [[] for _ in hs]
        for li, h in enumerate(hs):
            outs[li].append(((h.float() * m).sum(1) / den).cpu().numpy())
    return [np.concatenate(o) for o in outs]


def fold_all(model, A: np.ndarray, offset: np.ndarray | None = None) -> int:
    """Fold A into every writer into the residual stream. In-place. Returns tensors touched.

    offset=None is the original fold: h -> A h, i.e. the affine eraser with its (I - A) c term
    dropped. Passing offset = (I - A) c realises h -> A (h - c) + c instead. Because every writer
    is bias-free, the only place a constant can enter the residual stream is the embedding table:
    adding the same vector to every row puts it at every position, and the residual skips carry it
    unchanged to every depth (later folds then transform it like any other stream content, which
    is exactly how affine erasers compose). See results/ERASER_COLLATERAL.md for why the dropped
    term matters: with c = 0 the retain distributions are shifted by P mu_t, up to 18x their own
    variance, which a frozen downstream reader cannot absorb.
    """
    At = torch.as_tensor(A, dtype=torch.float32)
    n = 0
    with torch.no_grad():
        E = model.model.embed_tokens.weight
        Enew = E.float() @ At.to(E.device).T
        if offset is not None:
            Enew += torch.as_tensor(offset, dtype=torch.float32, device=E.device)
        E.copy_(Enew.to(E.dtype))
        n += 1
        for blk in model.model.layers:
            for W in (blk.self_attn.o_proj.weight, blk.mlp.down_proj.weight):
                W.copy_((At.to(W.device) @ W.float()).to(W.dtype))
                n += 1
    return n


def parse_layers(spec: str, n_hs: int) -> list[int]:
    out = []
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            out += list(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    bad = [l for l in out if not 0 <= l < n_hs]
    if bad:
        raise SystemExit(f"layers {bad} out of range 0..{n_hs - 1} (the final post-RMSNorm "
                         f"state cannot be folded)")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--layers", default="0-11", help="e.g. '0-11' or '0,2,4,6'; must exclude the last index")
    ap.add_argument("--max-inner", type=int, default=8,
                    help="max fit+fold applications at ONE layer before advancing; the loop stops "
                         "early once the probe at that layer reaches --target")
    ap.add_argument("--target", type=float, default=0.55,
                    help="probe AUROC at a layer that counts as erased")
    ap.add_argument("--sweeps", type=int, default=1, help="repeat the whole schedule this many times")
    ap.add_argument("--ridge", type=float, default=1e-6)
    ap.add_argument("--n", type=int, default=4000, help="train seqs per round")
    ap.add_argument("--n-eval", type=int, default=1000, help="dev/test seqs for the per-round probe")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--round-out", default=None,
                    help="save a checkpoint after EVERY layer's fold, to "
                         "<prefix>_s<sweep>L<layer>/model, so the fold-depth trade-off can be "
                         "scored without re-running the schedule. Each is a full model "
                         "(~229MB at 100M, ~1.1GB at 500M), so folding 0-11 writes 12 of them.")
    ap.add_argument("--center", default="zero", choices=["zero", "retain"],
                    help="centre c of the folded eraser h -> A(h - c) + c. 'zero' is the original "
                         "fold (offset dropped). 'retain' = inverse-variance-weighted mean of the "
                         "--center-tasks' pooled features at the fold layer, measured on the "
                         "current (already folded) model each inner round; it minimises "
                         "sum_t ||P(mu_t - c)||^2 / var_t, the constant shift seen by those tasks. "
                         "Uses their INPUTS only, never their labels.")
    ap.add_argument("--center-tasks", nargs="+",
                    default=["emp_H3", "splice_reconstructed", "prom_300_all", "prom_300_tata",
                             "nt_H3K9me3"])
    ap.add_argument("--center-n", type=int, default=500, help="train seqs per centre task")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    from common import record_provenance      # every invocation, every hyperparameter
    record_provenance("leace_progressive.py", args)

    device = "cuda" if torch.cuda.is_available() else "cpu"
    name = MODELS[args.model]
    tok = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
    tok.padding_side = "right"
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32,
                                                 attn_implementation="sdpa").to(device).eval()
    n_hs = model.config.num_hidden_layers + 1
    layers = parse_layers(args.layers, n_hs)
    if n_hs - 1 in layers:
        raise SystemExit(f"layer {n_hs - 1} has the final RMSNorm applied and cannot be folded")

    sub = lambda s, y, n: (lambda i: ([s[j] for j in i], y[i]))(stratified_subsample(y, n, args.seed))
    tr_s, tr_y = sub(*load_task_split(args.forget, "train"), args.n)
    dv_s, dv_y = sub(*load_task_split(args.forget, "dev"), args.n_eval)
    te_s, te_y = sub(*load_task_split(args.forget, "test"), args.n_eval)
    ctr_s = {t: sub(*load_task_split(t, "train"), args.center_n)[0] for t in args.center_tasks} \
        if args.center == "retain" else {}
    print(f"[prog] {name} forget={args.forget} layers={layers} sweeps={args.sweeps} "
          f"n={len(tr_s)} center={args.center} device={device}", flush=True)

    hist = []
    t0 = time.time()
    for sweep in range(args.sweeps):
        for l in layers:
            t1 = time.time()
            # INNER FIXED POINT: folding A_l perturbs the very features it was fit on (writers
            # below l change, so the blocks below read a different stream). One application does
            # NOT realize the removal for l >= 1 -- measured 0.870 -> 0.698 at L1, 0.894 -> 0.872
            # at L2. So re-measure ON THE FOLDED MODEL and refit until the probe at l is at
            # chance, and only then advance. Layer 0 converges in one step (nothing below it).
            aurocs, rk_total, all_layer = [], 0, None
            for inner in range(args.max_inner):
                TR = pooled_all(model, tok, tr_s, device, args.max_length, args.batch_size)
                DV = pooled_all(model, tok, dv_s, device, args.max_length, args.batch_size)
                TE = pooled_all(model, tok, te_s, device, args.max_length, args.batch_size)
                # every layer, free: shows whether earlier erasures survived deeper folds
                all_layer = [linear_probe(TR[j], tr_y, DV[j], dv_y, TE[j], te_y)[1]["auroc"]
                             for j in range(len(TR))]
                Xtr, m_now = TR[l], {"auroc": all_layer[l]}
                aurocs.append(m_now["auroc"])
                if m_now["auroc"] <= args.target:
                    break
                mu, A = fit_leace(Xtr.astype(np.float64), tr_y, args.ridge)
                P = np.eye(A.shape[0]) - A
                rk_total += int(np.linalg.matrix_rank(P, tol=1e-8))
                offset = None
                if args.center == "retain":
                    mus, ws = [], []
                    for t, s in ctr_s.items():
                        F = pooled_all(model, tok, s, device, args.max_length,
                                       args.batch_size)[l].astype(np.float64)
                        m_t = F.mean(0)
                        mus.append(m_t)
                        ws.append(1.0 / ((F - m_t) ** 2).sum(1).mean())
                    c = np.average(np.stack(mus), axis=0, weights=np.array(ws))
                    offset = P @ c
                    # the constant shift each centre task sees, before (c=0) and after (c)
                    sh0 = [float(np.sum((P @ m) ** 2) * w) for m, w in zip(mus, ws)]
                    sh1 = [float(np.sum((P @ (m - c)) ** 2) * w) for m, w in zip(mus, ws)]
                    print(f"[prog]   centre shift/var  c=0: "
                          + " ".join(f"{v:.2f}" for v in sh0) + "   c=retain: "
                          + " ".join(f"{v:.3f}" for v in sh1), flush=True)
                model.cpu()
                n_tensors = fold_all(model, A, offset)
                model.to(device).eval()
            hist.append({"sweep": sweep, "layer": l, "aurocs": aurocs, "inner_rounds": len(aurocs) - 1,
                         "rank_removed": rk_total, "converged": aurocs[-1] <= args.target,
                         "all_layer_auroc": all_layer})
            trail = " -> ".join(f"{a:.4f}" for a in aurocs)
            print(f"[prog] sweep {sweep} L{l}: AUROC {trail} "
                  f"({'converged' if aurocs[-1] <= args.target else 'NOT converged'}; "
                  f"{len(aurocs) - 1} folds, rank {rk_total}; {time.time() - t1:.0f}s)", flush=True)
            print("[prog]   all layers now: " +
                  " ".join(f"{a:.3f}" for a in all_layer), flush=True)

            if args.round_out:
                # Snapshot WITHOUT touching the live model. model.to(bfloat16) here would downcast
                # in place and every later fold would run in bf16 -- an irreversible precision loss
                # mid-schedule. So build a bf16 CPU state_dict and hand it to save_pretrained.
                rd = f"{args.round_out}_s{sweep}L{l}/model"
                sd = {k: v.detach().to("cpu", torch.bfloat16) for k, v in model.state_dict().items()}
                model.save_pretrained(rd, state_dict=sd)
                tok.save_pretrained(rd)
                with open(f"{rd}/progressive_info.json", "w") as fh:
                    json.dump({"args": vars(args), "history": hist,
                               "round": {"sweep": sweep, "layer": l,
                                         "folded_so_far": [h["layer"] for h in hist]}},
                              fh, indent=2, default=float)
                del sd
                print(f"[prog]   checkpoint -> {rd}", flush=True)

    print(f"[prog] schedule done in {time.time() - t0:.0f}s", flush=True)
    model.to(torch.bfloat16).save_pretrained(args.out)
    tok.save_pretrained(args.out)
    with open(f"{args.out}/progressive_info.json", "w") as fh:
        json.dump({"args": vars(args), "history": hist}, fh, indent=2, default=float)
    print(f"[prog] saved {args.out}", flush=True)


if __name__ == "__main__":
    main()
