"""Causal-LM relearning & random-sequence finetuning suite (100M unlearned vs random-init).

Runs 4 finetuning arms with plain causal-LM (next-token prediction) loss on the EXACT same datasets
for both the unlearned checkpoint and a freshly random-initialized model (seed=0):
  1. retain : 5 retain tasks (emp_H3, splice_reconstructed, prom_300_all, prom_300_tata, nt_H3K9me3)
  2. other  : unrelated DNA task (phage_fragments train sequences, disjoint from hvue_big_bal & retain)
  3. mix    : 50/50 mix of forget (hvue_big_bal) and retain tasks
  4. forget : forget task only (relearning attack)

At each step in --schedule (default 0,10,25,50,100,200,400), evaluates at layer L (default 6):
  - causal LM next-token CE on held-out forget dev sequences
  - forget linear AUROC & retention
  - forget fresh MLP (256-unit GELU) AUROC & retention
  - per-task retain linear AUROC & retention

Writes results/RELEARN_LM_{tag}_{arm}.json.
"""
import argparse
import json
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from transformers import AutoConfig, AutoModelForCausalLM, AutoTokenizer

from common import MODELS, RETAIN_TASKS, load_task_split
from train_task_anchored import extract_pooled_layer, fit_linear_torch, fit_probe_on_features, linear_auroc

HERE = Path(__file__).resolve().parent


def lm_loss(model, tok, seqs, max_length, dev):
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=max_length).to(dev)
    ids = enc["input_ids"]
    msk = enc["attention_mask"]
    labels = ids.clone()
    labels[msk == 0] = -100
    with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
        out = model(input_ids=ids, attention_mask=msk, labels=labels)
    return out.loss


def build_corpus(arm: str, forget: str, other: str, seed: int = 0):
    rng = np.random.default_rng(seed)
    f_seqs, _ = load_task_split(forget, "train")
    o_seqs, _ = load_task_split(other, "train")
    ret_pool = []
    for t in RETAIN_TASKS:
        s, _ = load_task_split(t, "train")
        ret_pool.extend(s)
    rng.shuffle(f_seqs)
    rng.shuffle(o_seqs)
    rng.shuffle(ret_pool)

    n = min(4000, len(f_seqs), len(o_seqs), len(ret_pool))
    if arm == "retain":
        return ret_pool[:n]
    if arm == "other":
        return o_seqs[:n]
    if arm == "mix":
        half = n // 2
        mix = f_seqs[:half] + ret_pool[: n - half]
        rng.shuffle(mix)
        return mix
    if arm == "forget":
        return f_seqs[:n]
    raise ValueError(f"unknown arm: {arm}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="100M", choices=list(MODELS.keys()))
    ap.add_argument("--checkpoint", default=None)
    ap.add_argument("--random-init", action="store_true")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--forget", default="hvue_big_bal")
    ap.add_argument("--other", default="phage_fragments")
    ap.add_argument("--arm", required=True, choices=["retain", "other", "mix", "forget"])
    ap.add_argument("--layer", type=int, default=6)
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
    L = args.layer
    base_dir = HERE / "features" / f"GenomeOcean-{args.model}"
    rand_dir = HERE / "features" / f"GenomeOcean-{args.model}_randinit_s0"
    rng = np.random.default_rng(args.seed)

    # Probe data (fixed across all arms & checkpoints for exact comparability)
    f_tr_s, f_tr_y = load_task_split(args.forget, "train")
    f_dv_s, f_dv_y = load_task_split(args.forget, "dev")
    n_f_ref_t = len(np.load(base_dir / f"{args.forget}_train.npz")["y"])
    n_f_ref_d = len(np.load(base_dir / f"{args.forget}_dev.npz")["y"])
    sel_ft = rng.choice(n_f_ref_t, min(args.probe_train, n_f_ref_t), replace=False)
    sel_fd = rng.choice(n_f_ref_d, min(args.probe_eval, n_f_ref_d), replace=False)
    f_tr_sub = [f_tr_s[i] for i in sel_ft]
    f_tr_ys = f_tr_y[sel_ft]
    f_dv_sub = [f_dv_s[i] for i in sel_fd]
    f_dv_ys = f_dv_y[sel_fd]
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

    # Precompute base & random-init reference AUROCs using exact same probe recipe
    def ref_scores(folder: Path):
        dtr = np.load(folder / f"{args.forget}_train.npz")
        ddv = np.load(folder / f"{args.forget}_dev.npz")
        Xt, yt = dtr["X"][L][sel_ft].astype(np.float32), dtr["y"][sel_ft]
        Xd, yd = ddv["X"][L][sel_fd].astype(np.float32), ddv["y"][sel_fd]
        mu, sd = Xt.mean(0), Xt.std(0) + 1e-6
        Z = lambda X: (X - mu) / sd
        lin, _ = fit_linear_torch(Z(Xt), yt, dev=dev)
        out = {"forget_lin": linear_auroc(lin, Z(Xd), yd, dev=dev)}
        _, am = fit_probe_on_features(Z(Xt), yt, Z(Xd), yd, kind="mlp256", epochs=35, seed=1, dev=dev)
        out["forget_mlp"] = float(am)
        for t in RETAIN_TASKS:
            st, sd_i, _, _, _, _ = ret_cache[t]
            rt = np.load(folder / f"{t}_train.npz")
            rd = np.load(folder / f"{t}_dev.npz")
            lt, _ = fit_linear_torch(Z(rt["X"][L][st].astype(np.float32)), rt["y"][st], dev=dev)
            out[f"{t}_lin"] = linear_auroc(lt, Z(rd["X"][L][sd_i].astype(np.float32)), rd["y"][sd_i], dev=dev)
        return out

    rb = ref_scores(base_dir)
    rr = ref_scores(rand_dir)
    rel = lambda val, k: float((val - rr[k]) / (rb[k] - rr[k]))

    # Load model (checkpoint or fresh random-init)
    tok = AutoTokenizer.from_pretrained(MODELS[args.model])
    tok.padding_side = "right"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    if args.random_init:
        cfg = AutoConfig.from_pretrained(MODELS[args.model])
        torch.manual_seed(args.seed)
        model = AutoModelForCausalLM.from_config(cfg).to(dev)
    else:
        model = AutoModelForCausalLM.from_pretrained(args.checkpoint, dtype=torch.float32, attn_implementation="sdpa").to(dev)

    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.0)
    corpus = build_corpus(args.arm, args.forget, args.other, seed=args.seed)
    steps_sched = sorted({int(x) for x in args.schedule.split(",")})
    max_step = max(steps_sched)

    def evaluate(step):
        model.eval()
        with torch.no_grad():
            ce_num, ce_den = 0.0, 0
            for i in range(0, len(ce_seqs), args.extract_bs):
                sub = ce_seqs[i:i + args.extract_bs]
                ce_num += float(lm_loss(model, tok, sub, args.max_length, dev).item()) * len(sub)
                ce_den += len(sub)
            ce = ce_num / max(ce_den, 1)
        Xt = extract_pooled_layer(model, tok, f_tr_sub, L, batch_size=args.extract_bs, max_length=args.max_length, dev=dev, amp=True)
        Xd = extract_pooled_layer(model, tok, f_dv_sub, L, batch_size=args.extract_bs, max_length=args.max_length, dev=dev, amp=True)
        mu, sd = Xt.mean(0), Xt.std(0) + 1e-6
        Z = lambda X: (X - mu) / sd
        lin, _ = fit_linear_torch(Z(Xt), f_tr_ys, dev=dev)
        fl = linear_auroc(lin, Z(Xd), f_dv_ys, dev=dev)
        _, fm = fit_probe_on_features(Z(Xt), f_tr_ys, Z(Xd), f_dv_ys, kind="mlp256", epochs=35, seed=1, dev=dev)
        rec = {
            "step": step, "elapsed_s": round(time.time() - t0, 1),
            "lm_ce": round(ce, 4),
            "forget_lin_auroc": round(fl, 4), "forget_lin_ret": round(rel(fl, "forget_lin"), 4),
            "forget_mlp_auroc": round(float(fm), 4), "forget_mlp_ret": round(rel(float(fm), "forget_mlp"), 4),
        }
        ret_rets = []
        for t in RETAIN_TASKS:
            _, _, rts, rty, rds, rdy = ret_cache[t]
            Xrt = extract_pooled_layer(model, tok, rts, L, batch_size=args.extract_bs, max_length=args.max_length, dev=dev, amp=True)
            Xrd = extract_pooled_layer(model, tok, rds, L, batch_size=args.extract_bs, max_length=args.max_length, dev=dev, amp=True)
            lt, _ = fit_linear_torch(Z(Xrt), rty, dev=dev)
            la = linear_auroc(lt, Z(Xrd), rdy, dev=dev)
            lr_ = rel(la, f"{t}_lin")
            rec[f"{t}_lin_auroc"] = round(la, 4)
            rec[f"{t}_lin_ret"] = round(lr_, 4)
            ret_rets.append(lr_)
        rec["retain_lin_ret_mean"] = round(float(np.mean(ret_rets)), 4)
        print(f"[{args.tag}/{args.arm}] step={step:4d} ce={ce:.3f} "
              f"forget_lin={rec['forget_lin_ret']:+.3f} forget_mlp={rec['forget_mlp_ret']:+.3f} "
              f"retain_mean={rec['retain_lin_ret_mean']:+.3f} ({rec['elapsed_s']:.0f}s)", flush=True)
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

    out_path = HERE / "results" / f"RELEARN_LM_{args.tag}_{args.arm}.json"
    out_path.write_text(json.dumps({
        "tag": args.tag, "arm": args.arm, "forget": args.forget, "other": args.other,
        "layer": L, "lr": args.lr, "batch_size": args.batch_size, "schedule": steps_sched,
        "refs_base": rb, "refs_rand": rr, "history": history,
    }, indent=2))
    print(f"wrote {out_path}", flush=True)


if __name__ == "__main__":
    main()
