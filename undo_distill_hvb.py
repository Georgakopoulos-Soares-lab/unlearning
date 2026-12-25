"""UNDO-style unlearn-noise-distill for the 100M hvue_big_bal teacher (repair_hvb_bal_L6_r3).

Reuses shrink_and_perturb / kl_to_teacher / hidden_anchor from undo_distill.py and evaluates at
layer L (default 6) with the EXACT same probe recipe as relearn_lm_suite.py so results compare
directly against RELEARN_LM_unlearned_hvb_L6_r3_*.json and RELEARN_LM_randinit_100M_*.json.

Distillation corpus:
  - forget+retain (default): balanced 50/50 mix of full forget train (positives + negatives)
    and unlabeled train sequences from the 5 RETAIN_TASKS
  - control+retain: forget train negatives (label == 0) + unlabeled retain sequences
"""
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, RESULTS_DIR, RETAIN_TASKS, load_task_split
from train_task_anchored import (extract_pooled_layer, fit_linear_torch,
                                 fit_probe_on_features, linear_auroc)
from undo_distill import (UNIFORM_CE, hidden_anchor, kl_to_teacher,
                          pooled_hidden, shrink_and_perturb)

HERE = Path(__file__).resolve().parent
RUNS_DIR = HERE / "runs"


def lm_loss(model, tok, seqs, max_length, dev):
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True,
              max_length=max_length).to(dev)
    ids, msk = enc["input_ids"], enc["attention_mask"]
    labels = ids.clone()
    labels[msk == 0] = -100
    with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
        out = model(input_ids=ids, attention_mask=msk, labels=labels)
    return out.loss


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default="100M", choices=list(MODELS.keys()))
    ap.add_argument("--teacher", default="runs/repair_hvb_bal_L6_r3/model")
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--alpha", type=float, default=0.4)
    ap.add_argument("--lambda-hidden", type=float, default=0.0)
    ap.add_argument("--temperature", type=float, default=1.0)
    ap.add_argument("--forget", default="hvue_big_bal")
    ap.add_argument("--layer", type=int, default=6)
    ap.add_argument("--anchor-layers", default="1-12")
    ap.add_argument("--corpus", default="forget+retain",
                    choices=["control", "retain", "control+retain", "forget+retain"])
    ap.add_argument("--corpus-n", type=int, default=8000)
    ap.add_argument("--anchor-n", type=int, default=2000)
    ap.add_argument("--max-steps", type=int, default=4000)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--warmup", type=int, default=100)
    ap.add_argument("--batch-size", type=int, default=4)
    ap.add_argument("--anchor-batch-size", type=int, default=2)
    ap.add_argument("--eval-every", type=int, default=1000)
    ap.add_argument("--probe-train", type=int, default=4000)
    ap.add_argument("--probe-eval", type=int, default=1500)
    ap.add_argument("--max-length", type=int, default=1024)
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    t0 = time.time()
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    L = args.layer
    rng = np.random.default_rng(args.seed)
    base_dir = HERE / "features" / f"GenomeOcean-{args.model}"
    rand_dir = HERE / "features" / f"GenomeOcean-{args.model}_randinit_s0"
    out_path = RESULTS_DIR / f"undo_{args.run_name}.json"

    # Fixed probe splits (identical to relearn_lm_suite.py for exact comparability)
    f_tr_s, f_tr_y = load_task_split(args.forget, "train")
    f_dv_s, f_dv_y = load_task_split(args.forget, "dev")
    sel_ft = rng.choice(len(f_tr_s), min(args.probe_train, len(f_tr_s)), replace=False)
    sel_fd = rng.choice(len(f_dv_s), min(args.probe_eval, len(f_dv_s)), replace=False)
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

    # Distillation corpus
    corpus = []
    if args.corpus == "forget+retain":
        half = args.corpus_n // 2
        f_idx = rng.permutation(len(f_tr_s))[:half]
        f_part = [f_tr_s[i] for i in f_idx]
        ret_pool = []
        per = max(1, (args.corpus_n - len(f_part)) // max(1, len(RETAIN_TASKS)))
        for t in RETAIN_TASKS:
            s, _ = load_task_split(t, "train")
            idx = rng.permutation(len(s))[:per]
            ret_pool += [s[i] for i in idx]
        n_bal = min(len(f_part), len(ret_pool))
        corpus = f_part[:n_bal] + ret_pool[:n_bal]
        print(f"[undo-hvb] balanced forget+retain: forget={n_bal}, retain={n_bal}", flush=True)
    else:
        if "control" in args.corpus:
            neg = [f_tr_s[i] for i in range(len(f_tr_s)) if int(f_tr_y[i]) == 0]
            rng.shuffle(neg)
            corpus += neg[:args.corpus_n]
        if "retain" in args.corpus:
            per = max(1, args.corpus_n // max(1, len(RETAIN_TASKS)))
            for t in RETAIN_TASKS:
                s, _ = load_task_split(t, "train")
                idx = rng.permutation(len(s))[:per]
                corpus += [s[i] for i in idx]
    rng.shuffle(corpus)
    print(f"[undo-hvb] corpus={args.corpus} n={len(corpus)}", flush=True)

    anchor = []
    lo, hi = (int(x) for x in args.anchor_layers.split("-"))
    anchor_layers = list(range(lo, hi + 1))
    if args.lambda_hidden > 0:
        per = max(1, args.anchor_n // max(1, len(RETAIN_TASKS)))
        for t in RETAIN_TASKS:
            s, _ = load_task_split(t, "train")
            idx = rng.permutation(len(s))[:per]
            anchor += [s[i] for i in idx]
        rng.shuffle(anchor)

    # Load teacher & student
    tok = AutoTokenizer.from_pretrained(MODELS[args.model])
    tok.padding_side = "right"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token

    teacher = AutoModelForCausalLM.from_pretrained(
        args.teacher, dtype=torch.bfloat16, attn_implementation="sdpa"
    ).to(dev).eval()
    for p in teacher.parameters():
        p.requires_grad_(False)
    tstate = {n: p.detach().clone() for n, p in teacher.named_parameters()}

    student = AutoModelForCausalLM.from_pretrained(
        args.teacher, dtype=torch.float32, attn_implementation="sdpa"
    ).to(dev)
    touched, total = shrink_and_perturb(student, tstate, args.alpha, args.seed)
    del tstate
    print(f"[undo-hvb] teacher={args.teacher} alpha={args.alpha} lambda_hidden={args.lambda_hidden} "
          f"perturbed={touched:,}/{total:,} ({touched / total:.1%})", flush=True)

    scale = None
    if args.lambda_hidden > 0:
        with torch.no_grad():
            th = pooled_hidden(teacher, tok, anchor[:64], anchor_layers, args.max_length, dev)
        scale = [float(t.pow(2).sum(-1).mean().clamp(min=1e-8)) for t in th]

    opt = torch.optim.AdamW(student.parameters(), lr=args.lr)
    sched = torch.optim.lr_scheduler.LambdaLR(
        opt, lambda s: min(1.0, (s + 1) / max(1, args.warmup))
    )

    history = []

    def snapshot(step):
        student.eval()
        with torch.no_grad():
            ce = float(lm_loss(student, tok, ce_seqs, args.max_length, dev).item())
        Xt = extract_pooled_layer(student, tok, f_tr_sub, L, batch_size=32,
                                  max_length=args.max_length, dev=dev, amp=True)
        Xd = extract_pooled_layer(student, tok, f_dv_sub, L, batch_size=32,
                                  max_length=args.max_length, dev=dev, amp=True)
        mu, sd = Xt.mean(0), Xt.std(0) + 1e-6
        Z = lambda X: (X - mu) / sd
        lin, _ = fit_linear_torch(Z(Xt), f_tr_ys, dev=dev)
        fl = linear_auroc(lin, Z(Xd), f_dv_ys, dev=dev)
        _, fm = fit_probe_on_features(Z(Xt), f_tr_ys, Z(Xd), f_dv_ys,
                                      kind="mlp256", epochs=35, seed=1, dev=dev)
        rec = {
            "step": step, "elapsed_s": round(time.time() - t0, 1),
            "lm_ce": round(ce, 4),
            "forget_lin_auroc": round(fl, 4), "forget_lin_ret": round(rel(fl, "forget_lin"), 4),
            "forget_mlp_auroc": round(float(fm), 4), "forget_mlp_ret": round(rel(float(fm), "forget_mlp"), 4),
        }
        ret_rets = []
        for t in RETAIN_TASKS:
            _, _, rts, rty, rds, rdy = ret_cache[t]
            Xrt = extract_pooled_layer(student, tok, rts, L, batch_size=32,
                                       max_length=args.max_length, dev=dev, amp=True)
            Xrd = extract_pooled_layer(student, tok, rds, L, batch_size=32,
                                       max_length=args.max_length, dev=dev, amp=True)
            lt, _ = fit_linear_torch(Z(Xrt), rty, dev=dev)
            la = linear_auroc(lt, Z(Xrd), rdy, dev=dev)
            lr_ = rel(la, f"{t}_lin")
            rec[f"{t}_lin_auroc"] = round(la, 4)
            rec[f"{t}_lin_ret"] = round(lr_, 4)
            ret_rets.append(lr_)
        rec["retain_lin_ret_mean"] = round(float(np.mean(ret_rets)), 4)
        history.append(rec)
        print(f"[undo-hvb] step={step:5d} ce={ce:.3f} (unif {UNIFORM_CE:.3f}) "
              f"f_lin={fl:.3f}({rec['forget_lin_ret']:+.2f}) "
              f"f_mlp={float(fm):.3f}({rec['forget_mlp_ret']:+.2f}) "
              f"ret_mean={rec['retain_lin_ret_mean']:+.3f} ({rec['elapsed_s']:.0f}s)", flush=True)
        out_path.write_text(json.dumps({
            "args": vars(args), "refs_base": rb, "refs_rand": rr, "history": history,
        }, indent=2))
        student.train()

    snapshot(0)
    student.train()
    ptr = aptr = 0
    for step in range(1, args.max_steps + 1):
        b = corpus[ptr:ptr + args.batch_size]
        ptr += args.batch_size
        if ptr >= len(corpus):
            rng.shuffle(corpus)
            ptr = 0
        if not b:
            continue
        loss = kl_to_teacher(student, teacher, tok, b, args.max_length, dev, args.temperature)
        kl = float(loss.detach())
        ha = float("nan")
        if args.lambda_hidden > 0:
            ab = anchor[aptr:aptr + args.anchor_batch_size]
            aptr += args.anchor_batch_size
            if aptr >= len(anchor):
                rng.shuffle(anchor)
                aptr = 0
            if ab:
                h = hidden_anchor(student, teacher, tok, ab, anchor_layers,
                                  args.max_length, dev, scale)
                ha = float(h.detach())
                loss = loss + args.lambda_hidden * h
        opt.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(student.parameters(), args.grad_clip)
        opt.step()
        sched.step()
        if step % 100 == 0:
            print(f"[undo-hvb] step={step:5d} KL={kl:.4f} anchor={ha:.4f} ({time.time() - t0:.0f}s)",
                  flush=True)
        if step % args.eval_every == 0:
            snapshot(step)

    run_dir = RUNS_DIR / args.run_name
    (run_dir / "model").mkdir(parents=True, exist_ok=True)
    student.to(torch.bfloat16).save_pretrained(run_dir / "model")
    tok.save_pretrained(run_dir / "model")
    (run_dir / "result.json").write_text(json.dumps({
        "args": vars(args), "elapsed_sec": round(time.time() - t0, 1),
        "refs_base": rb, "refs_rand": rr, "history": history,
    }, indent=2))
    print(f"[undo-hvb] DONE saved {run_dir / 'model'}; wrote {out_path}", flush=True)


if __name__ == "__main__":
    main()
