"""Top-block rotation + top-block-only repair, for the layer that the closed form cannot reach.

WHY ROTATION AND NOT NOISE OR A BIGGER STEP. The last hidden state is read AFTER
model.model.norm, an RMSNorm, which rescales every token to unit RMS before anything probes it.
Any intervention that works by SHRINKING the concept direction is therefore undone before it is
measured -- which is exactly the illusion the pre-norm edit produced on rel_hvb (0.554 pre-norm
vs 0.876 post-norm, same checkpoint, same rows). Only a change of DIRECTION survives the norm.
So the perturbation here preserves ||W||_F exactly and only rotates it.

STAGE A sweeps the rotation angle and reports, at each one, post-norm L12 AUROC for hvue and for
a retain task, plus next-token CE. STAGE B then repairs block 11 ALONE against fixed targets:
cached base layer-12 features for the retain tasks (features/<base>/<task>_train.npz X[12] IS the
post-norm state, so no teacher forward pass is needed) and the ROTATED model's own features for
hvue. Repairing toward base on retain alone would drag hvue back with it -- GRIN measured exactly
that, 19% -> 39% with phage never in its objective -- so the forget anchor is in the loss, not
assumed.

Each term is divided by ITS OWN target spread. A loss normalised by the base spread reports 0.04
while the error still exceeds a small target's entire variance; that mistake cost a full run
earlier in this project.
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import (MODELS, feat_path, linear_probe, load_task_split, stratified_subsample)

DEV = "cuda"


@torch.no_grad()
def post_norm_pooled(model, tok, seqs, bs, max_len):
    """Mask-mean pooled LAST hidden state == what evalall.sh probes as layer n_layers."""
    out = []
    for k in range(0, len(seqs), bs):
        enc = tok(seqs[k:k + bs], return_tensors="pt", padding=True, truncation=True,
                  max_length=max_len).to(DEV)
        hs = model.model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                         output_hidden_states=True).hidden_states[-1]
        m = enc["attention_mask"].unsqueeze(-1).float()
        out.append(((hs.float() * m).sum(1) / m.sum(1)).cpu().numpy())
    return np.concatenate(out)


def pooled_grad(model, tok, seqs, max_len):
    """Same thing, WITH grad, for one batch."""
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True,
              max_length=max_len).to(DEV)
    hs = model.model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                     output_hidden_states=True).hidden_states[-1]
    m = enc["attention_mask"].unsqueeze(-1).float()
    return (hs.float() * m).sum(1) / m.sum(1)


@torch.no_grad()
def ce(model, tok, seqs, max_len, bs=8):
    tot = nt = 0.0
    for k in range(0, len(seqs), bs):
        enc = tok(seqs[k:k + bs], return_tensors="pt", padding=True, truncation=True,
                  max_length=max_len).to(DEV)
        lab = enc["input_ids"].masked_fill(enc["attention_mask"] == 0, -100)
        o = model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"], labels=lab)
        n = int((lab[:, 1:] != -100).sum())
        tot += float(o.loss) * n; nt += n
    return tot / max(nt, 1)


def splits(task, ntr, nev, seed=0):
    out = {}
    for s, n in (("train", ntr), ("dev", nev), ("test", nev)):
        sq, y = load_task_split(task, s)
        i = stratified_subsample(y, min(n, len(y)), seed)
        out[s] = ([sq[j] for j in i], y[i])
    return out


def probe(model, tok, d, bs, max_len):
    X = {s: post_norm_pooled(model, tok, d[s][0], bs, max_len) for s in d}
    dv, te, _ = linear_probe(X["train"], d["train"][1], X["dev"], d["dev"][1],
                             X["test"], d["test"][1])
    return dv["auroc"], te["auroc"], X


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--base-tag", default="GenomeOcean-100M")
    ap.add_argument("--floor-csv", default="results/probe_hvb_GenomeOcean-100M_randinit_s0.csv")
    ap.add_argument("--forget", default="hvue_big")
    ap.add_argument("--retain", default="emp_H3")
    ap.add_argument("--sigmas", default="0.05,0.1,0.2,0.4,0.8")
    ap.add_argument("--ntr", type=int, default=4000)
    ap.add_argument("--nev", type=int, default=1500)
    ap.add_argument("--repair-steps", type=int, default=600)
    ap.add_argument("--lr", type=float, default=1e-5)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--alpha-forget", type=float, default=1.0)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--eval-batch-size", type=int, default=16)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    rng = np.random.default_rng(a.seed)
    torch.manual_seed(a.seed)

    import pandas as pd
    fl = pd.read_csv(a.floor_csv)
    fl = fl[(fl.task == a.forget)].set_index("layer").auroc
    name = MODELS[a.checkpoint] if a.checkpoint in MODELS else a.checkpoint
    tok = AutoTokenizer.from_pretrained(name, trust_remote_code=True)
    model = AutoModelForCausalLM.from_pretrained(name, trust_remote_code=True,
                                                 dtype=torch.bfloat16).to(DEV).eval()
    nl = model.config.num_hidden_layers
    floor = float(fl[nl])
    print(f"[rot] {a.checkpoint}: {nl} blocks, post-norm L{nl} floor for {a.forget} = {floor:.3f}",
          flush=True)

    df = splits(a.forget, a.ntr, a.nev, a.seed)
    dr = splits(a.retain, a.ntr, a.nev, a.seed)
    ce_seqs = df["dev"][0][:200]

    W = model.model.layers[nl - 1].mlp.down_proj.weight
    W0 = W.detach().clone()
    nrm = W0.double().norm()

    f0 = probe(model, tok, df, a.eval_batch_size, a.max_length)
    r0 = probe(model, tok, dr, a.eval_batch_size, a.max_length)
    c0 = ce(model, tok, ce_seqs, a.max_length)
    print(f"[rot] sigma 0.000: {a.forget} dev {f0[0]:.3f} test {f0[1]:.3f} | "
          f"{a.retain} dev {r0[0]:.3f} | CE {c0:.3f}", flush=True)

    hist = [{"sigma": 0.0, "forget_dev": f0[0], "forget_test": f0[1],
             "retain_dev": r0[0], "ce": c0}]
    G = torch.randn(W0.shape, generator=torch.Generator(device="cpu").manual_seed(a.seed),
                    dtype=torch.float64).to(DEV)
    G = G / G.norm()
    pick = None
    for s in [float(x) for x in a.sigmas.split(",")]:
        Wp = W0.double() + s * nrm * G
        Wp = Wp * (nrm / Wp.norm())          # rotation only: ||W||_F is preserved exactly
        with torch.no_grad():
            W.copy_(Wp.to(W0.dtype))
        f = probe(model, tok, df, a.eval_batch_size, a.max_length)
        r = probe(model, tok, dr, a.eval_batch_size, a.max_length)
        c = ce(model, tok, ce_seqs, a.max_length)
        rot = float(torch.nn.functional.cosine_similarity(
            W0.double().flatten()[None], Wp.flatten()[None]).item())
        print(f"[rot] sigma {s:.3f}: {a.forget} dev {f[0]:.3f} test {f[1]:.3f} | "
              f"{a.retain} dev {r[0]:.3f} | CE {c:.3f} | cos(W0,W) {rot:.3f}", flush=True)
        hist.append({"sigma": s, "forget_dev": f[0], "forget_test": f[1],
                     "retain_dev": r[0], "ce": c, "cosW": rot})
        if pick is None and f[0] <= floor + 0.02:
            pick = (s, Wp.clone())
    if pick is None:
        pick = (float(a.sigmas.split(",")[-1]), Wp.clone())
        print(f"[rot] no sigma reached the floor; repairing the largest, {pick[0]}", flush=True)
    else:
        print(f"[rot] picked sigma {pick[0]} (first at or below floor+0.02)", flush=True)
    with torch.no_grad():
        W.copy_(pick[1].to(W0.dtype))

    # ---- STAGE B: repair block nl-1 only -------------------------------------------------
    # Retain target: cached base layer-nl features (already the post-norm state).
    z = np.load(feat_path(a.base_tag, a.retain, "train"))
    idx = z["idx"] if "idx" in z.files else np.arange(z["X"].shape[1])
    rs_all, _ = load_task_split(a.retain, "train")
    rseqs = [rs_all[i] for i in idx]
    Rtgt = torch.tensor(z["X"][nl].astype(np.float32), device=DEV)
    # Forget target: this rotated model's own features -- hold the erasure, do not re-learn it.
    fs_all, _ = load_task_split(a.forget, "train")
    fi = stratified_subsample(np.array([0] * len(fs_all)), min(6000, len(fs_all)), a.seed)
    fseqs = [fs_all[i] for i in fi]
    Ftgt = torch.tensor(post_norm_pooled(model, tok, fseqs, a.eval_batch_size, a.max_length),
                        device=DEV)
    rsc = float(((Rtgt - Rtgt.mean(0)) ** 2).sum(-1).mean())
    fsc = float(((Ftgt - Ftgt.mean(0)) ** 2).sum(-1).mean())
    print(f"[rot] repair targets: retain {len(rseqs)} rows (spread {rsc:.1f}), "
          f"forget {len(fseqs)} rows (spread {fsc:.1f})", flush=True)

    for p in model.parameters():
        p.requires_grad_(False)
    blk = model.model.layers[nl - 1]
    for p in blk.parameters():
        p.requires_grad_(True)
    ntrain = sum(p.numel() for p in blk.parameters())
    print(f"[rot] repairing block {nl - 1} only: {ntrain} trainable parameters", flush=True)
    opt = torch.optim.AdamW([p for p in blk.parameters()], lr=a.lr)
    model.train()
    t0 = time.time()
    for step in range(1, a.repair_steps + 1):
        rb = rng.choice(len(rseqs), a.batch, replace=False)
        fb = rng.choice(len(fseqs), a.batch, replace=False)
        Pr = pooled_grad(model, tok, [rseqs[i] for i in rb], a.max_length)
        Pf = pooled_grad(model, tok, [fseqs[i] for i in fb], a.max_length)
        Lr = ((Pr - Rtgt[rb]) ** 2).sum(-1).mean() / rsc
        Lf = ((Pf - Ftgt[fb]) ** 2).sum(-1).mean() / fsc
        loss = Lr + a.alpha_forget * Lf
        opt.zero_grad(set_to_none=True); loss.backward(); opt.step()
        if step % 25 == 0 or step == 1:
            print(f"[rot] step {step}/{a.repair_steps}: retain {float(Lr):.4f} "
                  f"forget {float(Lf):.4f}  [{time.time() - t0:.0f}s]", flush=True)
    model.eval()

    f1 = probe(model, tok, df, a.eval_batch_size, a.max_length)
    r1 = probe(model, tok, dr, a.eval_batch_size, a.max_length)
    c1 = ce(model, tok, ce_seqs, a.max_length)
    print(f"[rot] AFTER REPAIR: {a.forget} dev {f1[0]:.3f} test {f1[1]:.3f} | "
          f"{a.retain} dev {r1[0]:.3f} | CE {c1:.3f}  (floor {floor:.3f})", flush=True)
    hist.append({"stage": "repaired", "forget_dev": f1[0], "forget_test": f1[1],
                 "retain_dev": r1[0], "ce": c1})
    model.save_pretrained(a.out); tok.save_pretrained(a.out)
    json.dump({"args": vars(a), "floor": floor, "hist": hist},
              open(a.out.rstrip("/") + "_hist.json", "w"), indent=2)
    print(f"[rot] saved {a.out}", flush=True)


if __name__ == "__main__":
    main()
