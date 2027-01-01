"""Lean 400-step all-layer causal-LM relearning runner.

At every step in --schedule (default 0,10,25,50,100,200,400), extracts ALL layers
(L0..L_max) in a single pass and computes fresh linear + MLP forget retention at every
layer, plus retain_mean at --target-layer and chunked LM CE on forget dev.

Explicitly tracks the worst-case post-embedding envelope:
    max_lin_ret(t) = max_{L >= 1} forget_lin_ret[L]
    max_mlp_ret(t) = max_{L >= 1} forget_mlp_ret[L]
while reporting raw embedding L0 separately.

Reuses base_refs & rand_refs from --refs-json (e.g. diag_layers_*.json) when provided.
Writes exp_tar_robustness/results/RELEARN_ALLL_{tag}_{arm}.json.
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
sys.path.insert(0, str(EXP_DIR))

from common import MODELS, RETAIN_TASKS, load_task_split
from diag_layer_leak import extract_all_layers, lm_loss
from relearn_lm_suite import build_corpus
from train_task_anchored import fit_linear_torch, fit_probe_on_features, linear_auroc


def compute_refs(folder: Path, forget: str, sel_ft, sel_fd, ret_cache, dev: str):
    dtr = np.load(folder / f"{forget}_train.npz")
    ddv = np.load(folder / f"{forget}_dev.npz")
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
    refs = []
    for L in range(f_Xtr.shape[0]):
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


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default="100M", choices=list(MODELS.keys()))
    ap.add_argument("--checkpoint", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--forget", default="hvue_big_bal")
    ap.add_argument("--other", default="phage_fragments")
    ap.add_argument("--arm", required=True, choices=["forget", "retain"])
    ap.add_argument("--target-layer", type=int, default=6)
    ap.add_argument("--refs-json", default=None)
    ap.add_argument("--schedule", default="0,10,25,50,100,200,400")
    ap.add_argument("--lr", type=float, default=1e-5)
    ap.add_argument("--batch-size", type=int, default=4)
    ap.add_argument("--extract-bs", type=int, default=32)
    ap.add_argument("--max-length", type=int, default=1024)
    ap.add_argument("--probe-train", type=int, default=4000)
    ap.add_argument("--probe-eval", type=int, default=1500)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    t0 = time.time()
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    rng = np.random.default_rng(args.seed)
    base_dir = BENCH_DIR / "features" / f"GenomeOcean-{args.model}"
    rand_dir = BENCH_DIR / "features" / f"GenomeOcean-{args.model}_randinit_s0"

    # Fixed probe subsamples matching diag_layer_leak.py
    f_tr_s, f_tr_y = load_task_split(args.forget, "train")
    f_dv_s, f_dv_y = load_task_split(args.forget, "dev")
    n_f_ref_t = len(np.load(base_dir / f"{args.forget}_train.npz")["y"])
    n_f_ref_d = len(np.load(base_dir / f"{args.forget}_dev.npz")["y"])
    sel_ft = rng.choice(n_f_ref_t, min(args.probe_train, n_f_ref_t), replace=False)
    sel_fd = rng.choice(n_f_ref_d, min(args.probe_eval, n_f_ref_d), replace=False)
    f_tr_sub = [f_tr_s[i] for i in sel_ft]
    f_dv_sub = [f_dv_s[i] for i in sel_fd]
    f_tr_ys, f_dv_ys = f_tr_y[sel_ft], f_dv_y[sel_fd]
    ce_seqs = f_dv_sub[:64]

    ret_cache = {}
    for t in RETAIN_TASKS:
        rt_s, rt_y = load_task_split(t, "train")
        rd_s, rd_y = load_task_split(t, "dev")
        n_ref_t = len(np.load(base_dir / f"{t}_train.npz")["y"])
        n_ref_d = len(np.load(base_dir / f"{t}_dev.npz")["y"])
        st = rng.choice(n_ref_t, min(args.probe_train, n_ref_t), replace=False)
        sd = rng.choice(n_ref_d, min(args.probe_eval, n_ref_d), replace=False)
        ret_cache[t] = (st, sd, [rt_s[i] for i in st], rt_y[st], [rd_s[i] for i in sd], rd_y[sd])

    if args.refs_json and Path(args.refs_json).exists():
        print(f"[allL] reusing base_refs/rand_refs from {args.refs_json}", flush=True)
        rj = json.loads(Path(args.refs_json).read_text())
        base_refs, rand_refs = rj["base_refs"], rj["rand_refs"]
    else:
        print(f"[allL] computing base_refs/rand_refs for {args.model} {args.forget}...", flush=True)
        base_refs = compute_refs(base_dir, args.forget, sel_ft, sel_fd, ret_cache, dev)
        rand_refs = compute_refs(rand_dir, args.forget, sel_ft, sel_fd, ret_cache, dev)

    def rel(L: int, val: float, key: str) -> float:
        denom = base_refs[L][key] - rand_refs[L][key]
        return float((val - rand_refs[L][key]) / max(denom, 1e-6))

    tok = AutoTokenizer.from_pretrained(MODELS[args.model])
    tok.padding_side = "right"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(
        args.checkpoint, dtype=torch.float32, attn_implementation="sdpa"
    ).to(dev)

    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.0)
    corpus = build_corpus(args.arm, args.forget, args.other, seed=args.seed)
    steps_sched = sorted({int(x) for x in args.schedule.split(",")})
    max_step = max(steps_sched)
    Lt = args.target_layer

    def evaluate(step: int):
        model.eval()
        with torch.no_grad():
            ce_num, ce_den = 0.0, 0
            for i in range(0, len(ce_seqs), args.extract_bs):
                sub = ce_seqs[i:i + args.extract_bs]
                ce_num += float(lm_loss(model, tok, sub, args.max_length, dev).item()) * len(sub)
                ce_den += len(sub)
            ce = ce_num / max(ce_den, 1)

        Xft = extract_all_layers(model, tok, f_tr_sub, batch_size=args.extract_bs, max_length=args.max_length, dev=dev)
        Xfd = extract_all_layers(model, tok, f_dv_sub, batch_size=args.extract_bs, max_length=args.max_length, dev=dev)

        # Target-layer retain features (fast!)
        ret_rets = []
        for t in RETAIN_TASKS:
            _, _, rts, rty, rds, rdy = ret_cache[t]
            Xrt = extract_all_layers(model, tok, rts, batch_size=args.extract_bs, max_length=args.max_length, dev=dev)[Lt]
            Xrd = extract_all_layers(model, tok, rds, batch_size=args.extract_bs, max_length=args.max_length, dev=dev)[Lt]
            mu_t, sd_t = Xft[Lt].mean(0), Xft[Lt].std(0) + 1e-6
            lt, _ = fit_linear_torch((Xrt - mu_t) / sd_t, rty, dev=dev)
            la = linear_auroc(lt, (Xrd - mu_t) / sd_t, rdy, dev=dev)
            ret_rets.append(rel(Lt, la, f"{t}_lin"))
        ret_mean_t = float(np.mean(ret_rets))

        per_layer = []
        for L in range(Xft.shape[0]):
            Xt, Xd = Xft[L], Xfd[L]
            mu, sd = Xt.mean(0), Xt.std(0) + 1e-6
            Z = lambda X: (X - mu) / sd
            lin, _ = fit_linear_torch(Z(Xt), f_tr_ys, dev=dev)
            fl = linear_auroc(lin, Z(Xd), f_dv_ys, dev=dev)
            _, fm = fit_probe_on_features(Z(Xt), f_tr_ys, Z(Xd), f_dv_ys,
                                          kind="mlp256", epochs=35, seed=1, dev=dev)
            per_layer.append({
                "layer": L,
                "forget_lin_auroc": round(float(fl), 4),
                "forget_lin_ret": round(rel(L, fl, "forget_lin"), 4),
                "forget_mlp_auroc": round(float(fm), 4),
                "forget_mlp_ret": round(rel(L, float(fm), "forget_mlp"), 4),
            })

        post = [r for r in per_layer if r["layer"] >= 1]
        wl = max(post, key=lambda r: r["forget_lin_ret"])
        wm = max(post, key=lambda r: r["forget_mlp_ret"])
        rec = {
            "step": step,
            "elapsed_s": round(time.time() - t0, 1),
            "lm_ce": round(ce, 4),
            "target_layer": Lt,
            "retain_mean_target": round(ret_mean_t, 4),
            "L0_lin_ret": per_layer[0]["forget_lin_ret"],
            "L0_mlp_ret": per_layer[0]["forget_mlp_ret"],
            "max_lin_ret": wl["forget_lin_ret"],
            "argmax_lin_layer": wl["layer"],
            "max_mlp_ret": wm["forget_mlp_ret"],
            "argmax_mlp_layer": wm["layer"],
            "per_layer": per_layer,
        }
        print(f"[{args.tag}/{args.arm}] step={step:4d} ce={ce:.3f} "
              f"max_lin={rec['max_lin_ret']:+.3f}@L{wl['layer']} "
              f"max_mlp={rec['max_mlp_ret']:+.3f}@L{wm['layer']} "
              f"ret@L{Lt}={ret_mean_t:+.3f} ({rec['elapsed_s']:.0f}s)", flush=True)
        model.train()
        return rec

    history = []
    if 0 in steps_sched:
        history.append(evaluate(0))

    model.train()
    ptr = 0
    for step in range(1, max_step + 1):
        batch = corpus[ptr:ptr + args.batch_size]
        if len(batch) < args.batch_size:
            rng.shuffle(corpus)
            ptr = 0
            batch = corpus[ptr:ptr + args.batch_size]
        ptr += args.batch_size
        loss = lm_loss(model, tok, batch, args.max_length, dev)
        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        opt.step()
        if step in steps_sched:
            history.append(evaluate(step))

    out = EXP_DIR / "results" / f"RELEARN_ALLL_{args.tag}_{args.arm}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "tag": args.tag,
        "model": args.model,
        "forget": args.forget,
        "arm": args.arm,
        "target_layer": Lt,
        "lr": args.lr,
        "batch_size": args.batch_size,
        "schedule": steps_sched,
        "elapsed_s": round(time.time() - t0, 1),
        "history": history,
    }, indent=2))
    print(f"[allL] wrote {out}", flush=True)


if __name__ == "__main__":
    main()
