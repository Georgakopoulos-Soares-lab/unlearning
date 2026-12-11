"""Layer-1 pilot of REGRESSION-BASED erasure: edit one writer so the stream matches the erased base.

WHY (results/COMPOSITE_ERASER.md). Removing the stage-1 subspace from the BASE stream costs no task
anything (and forgets nothing); all of stage 1's effect is made by blocks computing on a stream the
fold altered everywhere, embedding included. So: leave the embedding and every other weight alone,
and change only the writer feeding the target layer so the stream there becomes the LEACE-erased
BASE stream, a fixed target that is linearly phage-free and ~lossless for retain (refit loss
<= 0.005 per eraser_collateral.py).

THE EDIT. Target layer = hidden_states[1] = output of block 0. Block 0's attention and the MLP's
input are upstream of block 0's down_proj, so the regression inputs H (the down_proj inputs) are
exactly the base model's, and

    want  h1' = A (h1 - c) + c = h1 - P (h1 - c),   P = I - A = a b^T  (rank 1 at one layer)
    so    H dW^T = -P (h1 - c)  per token  =  -s a^T,   s = b^T (h1 - c)

i.e. ONE ridge regression of the scalar s on H (3072 MLP activations), and dW = -a w^T is rank 1.

TWO VARIANTS.
  all     every token gets the erased target, c = inverse-variance-weighted retain mean at layer 1
          (the linear LEACE map applied to all inputs, centred where retain lives)
  forget  phage tokens get the erased target (c = phage mean, LEACE's own centre), retain tokens
          get s = 0 (their stream unchanged): a selective, input-dependent eraser
Forget and retain token groups are weighted equally in the regression (phage sequences are ~10x
longer, so raw token counts would let phage swamp retain).

Reported: per-group dev-token R^2 of s (how well a block can produce the erased stream), size of
the edit and whether it survives bf16 (the scoring forward runs in bf16), LM CE on held-out
sequences, and -- via evalall.sh, same scoring as every ladder run -- probes at all layers.

Usage:
    python regedit_pilot.py            # fits both variants, saves runs/re1_{all,forget}/model
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import (MODELS, RETAIN_TASKS, feat_path, fit_leace, load_task_split,
                    record_provenance, stratified_subsample)

DEV = "cuda"


def seqs_of(task, split, n, seed):
    s, y = load_task_split(task, split)
    i = stratified_subsample(y, min(n, len(y)), seed)
    return [s[j] for j in i]


@torch.no_grad()
def collect(model, tok, seqs, layer_blk, bs, max_len):
    """Yield (H, h_out) per batch for non-pad tokens: down_proj input of block `layer_blk` and the
    residual stream after that block (hidden_states[layer_blk + 1])."""
    cache = {}
    hook = model.model.layers[layer_blk].mlp.down_proj.register_forward_hook(
        lambda m, i, o: cache.__setitem__("H", i[0]))
    try:
        for k in range(0, len(seqs), bs):
            enc = tok(seqs[k:k + bs], return_tensors="pt", padding=True, truncation=True,
                      max_length=max_len).to(DEV)
            hs = model.model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                             output_hidden_states=True).hidden_states
            m = enc["attention_mask"].bool()
            yield cache["H"][m].double(), hs[layer_blk + 1][m].double()
    finally:
        hook.remove()


@torch.no_grad()
def lm_ce(model, tok, seqs, bs, max_len):
    tot, n = 0.0, 0
    for k in range(0, len(seqs), bs):
        enc = tok(seqs[k:k + bs], return_tensors="pt", padding=True, truncation=True,
                  max_length=max_len).to(DEV)
        logits = model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"]).logits
        lp = torch.log_softmax(logits[:, :-1].float(), -1)
        tgt = enc["input_ids"][:, 1:]
        m = enc["attention_mask"][:, 1:].bool()
        nll = -lp.gather(-1, tgt.unsqueeze(-1)).squeeze(-1)[m]
        tot += float(nll.sum()); n += int(m.sum())
    return tot / n


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M")
    ap.add_argument("--layer", type=int, default=1, help="hidden_states index to erase (>= 1)")
    ap.add_argument("--n-forget", type=int, default=600)
    ap.add_argument("--n-retain", type=int, default=300, help="per retain task")
    ap.add_argument("--n-dev-forget", type=int, default=150)
    ap.add_argument("--n-dev-retain", type=int, default=75)
    ap.add_argument("--fit-n", type=int, default=20000, help="pooled rows for the LEACE fit")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out-prefix", default="runs/re1")
    args = ap.parse_args()
    record_provenance("regedit_pilot.py", args)
    t0 = time.time()
    blk, L = args.layer - 1, args.layer
    tag = f"GenomeOcean-{args.model}"

    # ---- eraser at layer L from cached BASE pooled features --------------------------------
    d = np.load(feat_path(tag, "phage_fragments", "train"))
    i = stratified_subsample(d["y"], args.fit_n, args.seed)
    Xf = d["X"][L][i].astype(np.float64)
    mu_f, A = fit_leace(Xf, d["y"][i])
    P = np.eye(A.shape[0]) - A
    U, S, Vt = np.linalg.svd(P)
    a, b = U[:, 0] * S[0], Vt[0]                            # P = a b^T (rank 1)
    assert np.allclose(P, np.outer(a, b), atol=1e-6 * S[0]), "P is not rank 1"
    mus, ws = [], []
    for t in RETAIN_TASKS:
        X = np.load(feat_path(tag, t, "train"))["X"][L].astype(np.float64)
        mus.append(X.mean(0)); ws.append(1.0 / ((X - X.mean(0)) ** 2).sum(1).mean())
    c_ret = np.average(np.stack(mus), axis=0, weights=ws)
    print(f"[re] layer {L}: ||P||2={S[0]:.2f}  ({time.time()-t0:.0f}s)", flush=True)

    name = MODELS[args.model]
    tok = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
    tok.padding_side = "right"
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32,
                                                 attn_implementation="sdpa").to(DEV).eval()
    W0 = model.model.layers[blk].mlp.down_proj.weight.detach().clone()

    sets = {
        "train_f": seqs_of("phage_fragments", "train", args.n_forget, args.seed),
        "train_r": sum((seqs_of(t, "train", args.n_retain, args.seed) for t in RETAIN_TASKS), []),
        "dev_f": seqs_of("phage_fragments", "dev", args.n_dev_forget, args.seed),
        "dev_r": sum((seqs_of(t, "dev", args.n_dev_retain, args.seed) for t in RETAIN_TASKS), []),
    }
    bt = torch.as_tensor(b, device=DEV)
    variants = {"all": c_ret, "forget": mu_f}

    # sufficient statistics: G = H^T H, and H^T s_v for each variant's centre (s only differs by
    # the constant b^T c, so keep H^T 1 and H^T (b^T h) and combine).
    stats = {}
    for key in ("train_f", "train_r"):
        G, Hs, H1, n = 0, 0, 0, 0
        for H, h in collect(model, tok, sets[key], blk, args.batch_size, args.max_length):
            G = G + H.T @ H
            Hs = Hs + H.T @ (h @ bt)
            H1 = H1 + H.sum(0)
            n += H.shape[0]
        stats[key] = (G, Hs, H1, n)
        print(f"[re] {key}: {n} tokens ({time.time()-t0:.0f}s)", flush=True)

    dev = {}
    for key in ("dev_f", "dev_r"):
        Hs_, hb_ = [], []
        for H, h in collect(model, tok, sets[key], blk, args.batch_size, args.max_length):
            Hs_.append(H.float()); hb_.append(h @ bt)
        dev[key] = (torch.cat(Hs_), torch.cat(hb_))
        print(f"[re] {key}: {dev[key][0].shape[0]} tokens cached", flush=True)

    def rhs(key, c, zero=False):
        G, Hs, H1, n = stats[key]
        return torch.zeros_like(Hs) if zero else Hs - H1 * float(b @ c)

    report, saved = {"layer": L, "P_norm": float(S[0])}, {}
    for v, c in variants.items():
        G = stats["train_f"][0] / stats["train_f"][3] + stats["train_r"][0] / stats["train_r"][3]
        R = rhs("train_f", c) / stats["train_f"][3] + \
            rhs("train_r", c, zero=(v == "forget")) / stats["train_r"][3]
        scale = float(torch.trace(G)) / G.shape[0]
        best = None
        for lam in (1e-6, 1e-5, 1e-4, 1e-3, 1e-2, 1e-1):
            w = torch.linalg.solve(G + lam * scale * torch.eye(G.shape[0], device=DEV,
                                                               dtype=G.dtype), R)
            # dev R^2 per group
            res = {}
            for key, zero in (("dev_f", False), ("dev_r", v == "forget")):
                Hd, hb = dev[key]
                p = (Hd @ w.float()).double()
                s = torch.zeros_like(p) if zero else hb - float(b @ c)
                if zero:   # retain should stay put: leak = rms(pred) relative to phage target rms
                    res[key] = float(p.pow(2).mean().sqrt())
                else:
                    res[key] = float(1 - ((s - p) ** 2).sum() / ((s - s.mean()) ** 2).sum())
                    res[key + "_rms_target"] = float(s.pow(2).mean().sqrt())
            score = res["dev_f"] + (res["dev_r"] if v == "all" else 0.0)
            print(f"[re] {v} lam={lam:g}: " + json.dumps({k: round(x, 4) for k, x in res.items()}),
                  flush=True)
            if best is None or score > best[0]:
                best = (score, lam, w, res)
        _, lam, w, res = best
        dW = -torch.as_tensor(a, device=DEV)[:, None] * w[None, :]        # (768, 3072)
        Wn = (W0.double() + dW).float()
        bf = (Wn.bfloat16().float() - W0.bfloat16().float()).double()
        info = {"lam": lam, **res,
                "dW_rel": float(dW.norm() / W0.double().norm()),
                "bf16_dW_err": float((bf - dW).norm() / dW.norm())}
        with torch.no_grad():
            model.model.layers[blk].mlp.down_proj.weight.copy_(Wn)
        info["ce_forget"] = lm_ce(model, tok, sets["dev_f"][:100], args.batch_size, args.max_length)
        info["ce_retain"] = lm_ce(model, tok, sets["dev_r"], args.batch_size, args.max_length)
        out = f"{args.out_prefix}_{v}/model"
        model.save_pretrained(out)
        tok.save_pretrained(out)
        with open(f"{out}/regedit_info.json", "w") as fh:
            json.dump({"args": vars(args), "variant": v, **info}, fh, indent=2)
        with torch.no_grad():
            model.model.layers[blk].mlp.down_proj.weight.copy_(W0)
        report[v] = info
        print(f"[re] {v}: " + json.dumps({k: (round(x, 5) if isinstance(x, float) else x)
                                          for k, x in info.items()}), flush=True)
    report["base_ce_forget"] = lm_ce(model, tok, sets["dev_f"][:100], args.batch_size,
                                     args.max_length)
    report["base_ce_retain"] = lm_ce(model, tok, sets["dev_r"], args.batch_size, args.max_length)
    print("[re] REPORT " + json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
