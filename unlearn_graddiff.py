"""Gradient-Difference (GradDiff) unlearning for GenomeOcean on the next-token objective.

    loss = -alpha_forget * min(CE(forget batch), cap) + alpha_retain * CE(retain batch)

Forget = phage_fragments train; retain = every RETAIN_TASKS train set (each retain batch is
drawn from one task chosen uniformly). cap defaults to 8.3 ~= ln(4096), the uniform-prediction
loss, so ascent stops pushing once the model is at chance on forget tokens.

Logs dev next-token CE for every task before and after; saves the model with save_pretrained
to runs/<run-name>/model so extract_features.py --checkpoint can probe it.

Usage:
    python unlearn_graddiff.py --model 100M --run-name gd_100M_phage
"""
from __future__ import annotations

import argparse
import json
import random
import time

import numpy as np
import torch
import torch.nn.functional as F
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import FORGET_TASKS, HERE, MODELS, RETAIN_TASKS, load_task_split

RUNS_DIR = HERE / "runs"


def ntp_loss(model, tok, seqs, max_length, device):
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=max_length).to(device)
    ids, attn = enc["input_ids"], enc["attention_mask"]
    with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
        logits = model(input_ids=ids, attention_mask=attn).logits
    labels = ids[:, 1:].masked_fill(attn[:, 1:] == 0, -100)
    return F.cross_entropy(logits[:, :-1].float().reshape(-1, logits.shape[-1]), labels.reshape(-1),
                           ignore_index=-100)


@torch.no_grad()
def eval_ntp(model, tok, tasks, args, device) -> dict[str, float]:
    model.eval()
    out = {}
    for task in tasks:
        seqs, _ = load_task_split(task, "dev")
        seqs = seqs[: args.eval_n]
        losses = [ntp_loss(model, tok, seqs[i:i + args.eval_batch_size], args.max_length, device).item()
                  for i in range(0, len(seqs), args.eval_batch_size)]
        out[task] = float(np.mean(losses))
    model.train()
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--forget", default=FORGET_TASKS[0])
    ap.add_argument("--retain", nargs="*", default=RETAIN_TASKS)
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--steps", type=int, default=500)
    ap.add_argument("--lr", type=float, default=1e-5)
    ap.add_argument("--alpha-forget", type=float, default=1.0)
    ap.add_argument("--alpha-retain", type=float, default=1.0)
    ap.add_argument("--forget-loss-cap", type=float, default=8.3, help="0 disables the cap")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--eval-batch-size", type=int, default=16)
    ap.add_argument("--eval-n", type=int, default=256, help="dev seqs per task for CE eval")
    ap.add_argument("--eval-every", type=int, default=100)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    torch.manual_seed(args.seed)
    rng = random.Random(args.seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    name = MODELS[args.model]
    tok = AutoTokenizer.from_pretrained(name)
    tok.padding_side = "right"
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32,
                                                 attn_implementation="sdpa").to(device)
    model.train()

    forget = load_task_split(args.forget, "train")[0]
    retain = {t: load_task_split(t, "train")[0] for t in args.retain}
    tasks = [args.forget] + args.retain
    print(f"[GD] {name} forget={args.forget} ({len(forget)}) retain={list(retain)} steps={args.steps} "
          f"lr={args.lr} af={args.alpha_forget} ar={args.alpha_retain} cap={args.forget_loss_cap}", flush=True)

    before = eval_ntp(model, tok, tasks, args, device)
    print("[GD] before dev CE: " + " ".join(f"{k}={v:.4f}" for k, v in before.items()), flush=True)

    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=0.0)
    log, evals = [], [{"step": 0, **before}]
    t0 = time.time()
    for step in range(1, args.steps + 1):
        opt.zero_grad(set_to_none=True)
        rt = rng.choice(args.retain)
        L_f = ntp_loss(model, tok, rng.sample(forget, args.batch_size), args.max_length, device)
        L_r = ntp_loss(model, tok, rng.sample(retain[rt], args.batch_size), args.max_length, device)
        L_f_eff = torch.clamp(L_f, max=args.forget_loss_cap) if args.forget_loss_cap > 0 else L_f
        loss = -args.alpha_forget * L_f_eff + args.alpha_retain * L_r
        loss.backward()
        if args.grad_clip > 0:
            torch.nn.utils.clip_grad_norm_(model.parameters(), args.grad_clip)
        opt.step()
        if step == 1 or step % 25 == 0:
            log.append({"step": step, "retain_task": rt, "L_forget": L_f.item(), "L_retain": L_r.item()})
            print(f"[GD] step {step}: L_forget={L_f.item():.4f} L_retain({rt})={L_r.item():.4f}", flush=True)
        if step % args.eval_every == 0 or step == args.steps:
            e = eval_ntp(model, tok, tasks, args, device)
            evals.append({"step": step, **e})
            print(f"[GD] eval step {step}: " + " ".join(f"{k}={v:.4f}" for k, v in e.items()), flush=True)
    elapsed = time.time() - t0

    run_dir = RUNS_DIR / args.run_name
    (run_dir / "model").mkdir(parents=True, exist_ok=True)
    model.to(torch.bfloat16).save_pretrained(run_dir / "model")
    tok.save_pretrained(run_dir / "model")
    (run_dir / "result.json").write_text(json.dumps(
        {"args": vars(args), "elapsed_sec": elapsed, "before": before, "after": evals[-1],
         "evals": evals, "train_log": log}, indent=2) + "\n")
    print(f"[GD] done in {elapsed:.0f}s; saved {run_dir}", flush=True)


if __name__ == "__main__":
    main()
