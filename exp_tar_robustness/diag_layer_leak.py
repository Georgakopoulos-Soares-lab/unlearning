"""Diagnostic: per-layer (L0..L12) forget & retain leakage for repair_hvb_bal_L6_r3
and after 10 steps of causal-LM fine-tuning on retain sequences.

Answers a key question before designing TAR-style erasure:
  - Are upstream layers (L0..L5) still near base AUROC while only L6 is suppressed?
  - Which layers jump immediately after 10 steps of retain-only LM fine-tuning?

Writes exp_tar_robustness/results/diag_layers.json.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

EXP_DIR = Path(__file__).resolve().parent
BENCH_DIR = EXP_DIR.parent
sys.path.insert(0, str(BENCH_DIR))

from common import MODELS, RETAIN_TASKS, load_task_split
from train_task_anchored import fit_linear_torch, fit_probe_on_features, linear_auroc


def extract_all_layers(model, tok, seqs, batch_size=32, max_length=1024, dev="cuda"):
    """Return float32 array of shape (n_layers+1, N, d) with mean-pooled hidden states."""
    model.eval()
    chunks = []
    with torch.no_grad():
        for i in range(0, len(seqs), batch_size):
            batch = seqs[i:i + batch_size]
            enc = tok(batch, return_tensors="pt", padding=True, truncation=True,
                      max_length=max_length).to(dev)
            msk = enc["attention_mask"].float()
            denom = msk.sum(1, keepdim=True).clamp(min=1.0)
            with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
                out = model.model(input_ids=enc["input_ids"],
                                  attention_mask=enc["attention_mask"],
                                  output_hidden_states=True)
            pooled = torch.stack([(h.float() * msk[..., None]).sum(1) / denom
                                  for h in out.hidden_states], dim=0)
            chunks.append(pooled.cpu().numpy().astype(np.float16))
    return np.concatenate(chunks, axis=1).astype(np.float32)


def lm_loss(model, tok, seqs, max_length, dev):
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True,
              max_length=max_length).to(dev)
    ids, msk = enc["input_ids"], enc["attention_mask"]
    labels = ids.clone()
    labels[msk == 0] = -100
    with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
        return model(input_ids=ids, attention_mask=msk, labels=labels).loss


def eval_layers(X_f_tr, y_f_tr, X_f_dv, y_f_dv, ret_feats, base_refs, rand_refs, dev):
    n_layers = X_f_tr.shape[0]
    rows = []
    for L in range(n_layers):
        Xt, Xd = X_f_tr[L], X_f_dv[L]
        mu, sd = Xt.mean(0), Xt.std(0) + 1e-6
        Z = lambda X: (X - mu) / sd
        lin, _ = fit_linear_torch(Z(Xt), y_f_tr, dev=dev)
        fl = linear_auroc(lin, Z(Xd), y_f_dv, dev=dev)
        _, fm = fit_probe_on_features(Z(Xt), y_f_tr, Z(Xd), y_f_dv,
                                      kind="mlp256", epochs=35, seed=1, dev=dev)
        ret_aucs, ret_rets = {}, []
        for t in RETAIN_TASKS:
            Xrt, yrt, Xrd, yrd = ret_feats[t]
            lt, _ = fit_linear_torch(Z(Xrt[L]), yrt, dev=dev)
            la = linear_auroc(lt, Z(Xrd[L]), yrd, dev=dev)
            ret_aucs[t] = round(float(la), 4)
            denom = base_refs[L][f"{t}_lin"] - rand_refs[L][f"{t}_lin"]
            ret_rets.append((la - rand_refs[L][f"{t}_lin"]) / max(denom, 1e-6))

        def rel(val, key):
            denom = base_refs[L][key] - rand_refs[L][key]
            return float((val - rand_refs[L][key]) / max(denom, 1e-6))

        rows.append({
            "layer": L,
            "forget_lin_auroc": round(float(fl), 4),
            "forget_lin_ret": round(rel(fl, "forget_lin"), 4),
            "forget_mlp_auroc": round(float(fm), 4),
            "forget_mlp_ret": round(rel(float(fm), "forget_mlp"), 4),
            "retain_lin_ret_mean": round(float(np.mean(ret_rets)), 4),
            "retain_lin_auroc": ret_aucs,
        })
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default="100M", choices=list(MODELS.keys()))
    ap.add_argument("--checkpoint", default="runs/repair_hvb_bal_L6_r3/model")
    ap.add_argument("--forget", default="hvue_big_bal")
    ap.add_argument("--probe-train", type=int, default=4000)
    ap.add_argument("--probe-eval", type=int, default=1500)
    ap.add_argument("--ft-steps", type=int, default=10)
    ap.add_argument("--ft-lr", type=float, default=1e-5)
    ap.add_argument("--ft-bs", type=int, default=4)
    ap.add_argument("--extract-bs", type=int, default=32)
    ap.add_argument("--max-length", type=int, default=1024)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    t0 = time.time()
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    rng = np.random.default_rng(args.seed)
    base_dir = BENCH_DIR / "features" / f"GenomeOcean-{args.model}"
    rand_dir = BENCH_DIR / "features" / f"GenomeOcean-{args.model}_randinit_s0"
    ckpt = Path(args.checkpoint)
    if not ckpt.is_absolute():
        ckpt = BENCH_DIR / ckpt
    out_path = Path(args.out) if args.out else (EXP_DIR / "results" / "diag_layers.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Fixed probe subsamples
    f_tr_s, f_tr_y = load_task_split(args.forget, "train")
    f_dv_s, f_dv_y = load_task_split(args.forget, "dev")
    n_f_ref_t = len(np.load(base_dir / f"{args.forget}_train.npz")["y"])
    n_f_ref_d = len(np.load(base_dir / f"{args.forget}_dev.npz")["y"])
    sel_ft = rng.choice(n_f_ref_t, min(args.probe_train, n_f_ref_t), replace=False)
    sel_fd = rng.choice(n_f_ref_d, min(args.probe_eval, n_f_ref_d), replace=False)
    f_tr_sub = [f_tr_s[i] for i in sel_ft]
    f_dv_sub = [f_dv_s[i] for i in sel_fd]
    f_tr_ys, f_dv_ys = f_tr_y[sel_ft], f_dv_y[sel_fd]

    ret_cache, ret_pool = {}, []
    for t in RETAIN_TASKS:
        rt_s, rt_y = load_task_split(t, "train")
        rd_s, rd_y = load_task_split(t, "dev")
        ret_pool.extend(rt_s)
        n_ref_t = len(np.load(base_dir / f"{t}_train.npz")["y"])
        n_ref_d = len(np.load(base_dir / f"{t}_dev.npz")["y"])
        st = rng.choice(n_ref_t, min(args.probe_train, n_ref_t), replace=False)
        sd = rng.choice(n_ref_d, min(args.probe_eval, n_ref_d), replace=False)
        ret_cache[t] = (st, sd, [rt_s[i] for i in st], rt_y[st], [rd_s[i] for i in sd], rd_y[sd])
    rng.shuffle(ret_pool)

    def load_refs(folder: Path):
        dtr = np.load(folder / f"{args.forget}_train.npz")
        ddv = np.load(folder / f"{args.forget}_dev.npz")
        f_Xtr, f_ytr = dtr["X"][:, sel_ft].astype(np.float32), dtr["y"][sel_ft]
        f_Xdv, f_ydv = ddv["X"][:, sel_fd].astype(np.float32), ddv["y"][sel_fd]
        ret_loaded = {}
        for t in RETAIN_TASKS:
            st, sd_i, _, _, _, _ = ret_cache[t]
            rt = np.load(folder / f"{t}_train.npz")
            rd = np.load(folder / f"{t}_dev.npz")
            ret_loaded[t] = (
                rt["X"][:, st].astype(np.float32), rt["y"][st],
                rd["X"][:, sd_i].astype(np.float32), rd["y"][sd_i],
            )
        n_layers = f_Xtr.shape[0]
        refs = []
        for L in range(n_layers):
            Xt, Xd = f_Xtr[L], f_Xdv[L]
            mu, sd = Xt.mean(0), Xt.std(0) + 1e-6
            Z = lambda X: (X - mu) / sd
            lin, _ = fit_linear_torch(Z(Xt), f_ytr, dev=dev)
            r = {"forget_lin": linear_auroc(lin, Z(Xd), f_ydv, dev=dev)}
            _, am = fit_probe_on_features(Z(Xt), f_ytr, Z(Xd), f_ydv,
                                          kind="mlp256", epochs=35, seed=1, dev=dev)
            r["forget_mlp"] = float(am)
            for t in RETAIN_TASKS:
                rXt, ryt, rXd, ryd = ret_loaded[t]
                lt, _ = fit_linear_torch(Z(rXt[L]), ryt, dev=dev)
                r[f"{t}_lin"] = linear_auroc(lt, Z(rXd[L]), ryd, dev=dev)
            refs.append(r)
        return refs

    print("[diag] computing base & randinit refs for L0..L12...", flush=True)
    base_refs = load_refs(base_dir)
    rand_refs = load_refs(rand_dir)

    tok = AutoTokenizer.from_pretrained(MODELS[args.model])
    tok.padding_side = "right"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(
        str(ckpt), dtype=torch.float32, attn_implementation="sdpa"
    ).to(dev)

    def probe_current(label):
        print(f"[diag] extracting all layers for {label}...", flush=True)
        Xft = extract_all_layers(model, tok, f_tr_sub, batch_size=args.extract_bs, max_length=args.max_length, dev=dev)
        Xfd = extract_all_layers(model, tok, f_dv_sub, batch_size=args.extract_bs, max_length=args.max_length, dev=dev)
        ret_feats = {}
        for t in RETAIN_TASKS:
            _, _, rts, rty, rds, rdy = ret_cache[t]
            ret_feats[t] = (
                extract_all_layers(model, tok, rts, batch_size=args.extract_bs, max_length=args.max_length, dev=dev),
                rty,
                extract_all_layers(model, tok, rds, batch_size=args.extract_bs, max_length=args.max_length, dev=dev),
                rdy,
            )
        rows = eval_layers(Xft, f_tr_ys, Xfd, f_dv_ys, ret_feats, base_refs, rand_refs, dev)
        print(f"\n=== {label} (elapsed {time.time() - t0:.0f}s) ===", flush=True)
        print(" L | f_lin (ret)   | f_mlp (ret)   | retain_mean", flush=True)
        for r in rows:
            print(f"{r['layer']:2d} | {r['forget_lin_auroc']:.3f} ({r['forget_lin_ret']:+.2f}) "
                  f"| {r['forget_mlp_auroc']:.3f} ({r['forget_mlp_ret']:+.2f}) "
                  f"| {r['retain_lin_ret_mean']:+.3f}", flush=True)
        return rows

    rows_clean = probe_current("clean_checkpoint")

    # Apply N steps of retain-only causal-LM fine-tuning to see which layers pop open
    rows_ft = None
    if args.ft_steps > 0:
        print(f"\n[diag] running {args.ft_steps} steps of retain-only LM FT (lr={args.ft_lr}, bs={args.ft_bs})...", flush=True)
        opt = torch.optim.AdamW(model.parameters(), lr=args.ft_lr, weight_decay=0.0)
        model.train()
        ptr = 0
        for s in range(1, args.ft_steps + 1):
            batch = ret_pool[ptr:ptr + args.ft_bs]
            ptr += args.ft_bs
            loss = lm_loss(model, tok, batch, args.max_length, dev)
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
        rows_ft = probe_current(f"after_{args.ft_steps}_steps_retain_LM_FT")

    payload = {
        "checkpoint": str(ckpt),
        "forget": args.forget,
        "ft_steps": args.ft_steps,
        "ft_lr": args.ft_lr,
        "elapsed_s": round(time.time() - t0, 1),
        "base_refs": base_refs,
        "rand_refs": rand_refs,
        "clean": rows_clean,
        "after_retain_ft": rows_ft,
    }
    out_path.write_text(json.dumps(payload, indent=2))
    print(f"\n[diag] wrote {out_path}", flush=True)


if __name__ == "__main__":
    main()
