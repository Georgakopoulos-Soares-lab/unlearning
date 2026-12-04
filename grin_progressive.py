"""Progressive GRIN: one saliency mask, noise scale increased step by step until the forget probe hits
the random-init floor, then retain fine-tuning until retain probes are back at base level.

Once, on the BASE model:
  1. Fit per-layer logistic heads on the base model's pooled features (forget train subset).
  2. Saliency s_i = sum over forget sequences of |dL_task(x)/dtheta_i|, the absolute value taken PER
     SEQUENCE (batch size 1) before summing, so opposite-signed per-example gradients do not cancel.
     Forget set only: no retain gradient, no ratio. L_task = mean over layers of the heads' CE.
     Global top --topk fraction of parameters (token embeddings and lm_head excluded).
Then for sigma in --sigmas (increasing):
  3. theta = theta_base + sigma * rms(base tensor) * eps * mask, with ONE fixed draw eps ~ N(0, 1)
     (same seed every level), so only the scale grows: same mask, same direction.
  4. Quick-probe both tasks. Decisions use DEV AUROC only (test is recorded, never used to stop).
     Stop when, for every layer l >= 1:  dev_AUROC_forget(l) <= dev_AUROC_randinit(l) + --margin.
     The random-init reference is probed on the SAME subsets with the SAME protocol (not the full-data
     csv), so the comparison is like for like.
     If never reached: stop once the gap has risen --patience levels in a row past its minimum, or at
     the end of the grid, and use the sigma with the smallest gap.
Then retain fine-tune (fresh LayerNorm+Linear heads on every layer, embeddings frozen), quick-probing
every --eval-every steps; stop when mean_{l>=1} dev_AUROC_retain(l) >= base mean - --retain-tol.
Forget AUROC is tracked during fine-tuning to measure how much of the forget signal comes back.

Saves runs/<run>/noised and runs/<run>/finetuned (bf16 save_pretrained) and result.json.
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, linear_probe, load_task_split
from extract_features import extract, load_model
from grin_unlearn import RUNS_DIR, mask_summary, pooled_hidden, subset, task_loss


def fit_heads_arrays(X: np.ndarray, y: np.ndarray, device, l2: float = 1e-3, max_iter: int = 300):
    X = torch.tensor(X, dtype=torch.float32, device=device)
    y = torch.as_tensor(y, device=device)
    L, _, D = X.shape
    k = int(y.max()) + 1
    mu, sd = X.mean(1), X.std(1).clamp(min=1e-6)
    Ws, bs = [], []
    for l in range(L):
        Z = (X[l] - mu[l]) / sd[l]
        lin = nn.Linear(D, k).to(device)
        opt = torch.optim.LBFGS(lin.parameters(), max_iter=max_iter, line_search_fn="strong_wolfe")

        def closure():
            opt.zero_grad()
            loss = F.cross_entropy(lin(Z), y) + l2 * lin.weight.pow(2).sum()
            loss.backward()
            return loss

        opt.step(closure)
        Ws.append(lin.weight.detach())
        bs.append(lin.bias.detach())
    return mu, sd, torch.stack(Ws), torch.stack(bs)


@torch.no_grad()
def probe(model, tok, data, tasks, args, device):
    """-> {task: {"dev": [...], "test": [...], "Xtr": (L,N,d) float16}}"""
    model.eval()
    n_hs = model.config.num_hidden_layers + 1
    out = {}
    for task in tasks:
        D = data[task]
        with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
            X = {s: extract(tok, model, D[s][0], list(range(n_hs)), device, args.eval_batch_size,
                            args.max_length) for s in D}
        dev, test = [], []
        for l in range(n_hs):  # probe fit in fp32, never under autocast
            mdv, mte, _ = linear_probe(X["train"][l].astype(np.float32), D["train"][1],
                                       X["dev"][l].astype(np.float32), D["dev"][1],
                                       X["test"][l].astype(np.float32), D["test"][1])
            dev.append(mdv["auroc"])
            test.append(mte["auroc"])
        out[task] = {"dev": dev, "test": test, "Xtr": X["train"]}
    return out


def strip(p):
    return {t: {k: v for k, v in r.items() if k != "Xtr"} for t, r in p.items()}


def fmt(x):
    return " ".join(f"{v:.3f}" for v in x)


def per_example_grad_magnitude(model, tok, seqs, y, heads, args, device):
    """G_i = sum_x |dL_task(x)/dtheta_i|, one sequence per backward pass (abs before aggregation)."""
    named = [(n, p) for n, p in model.named_parameters()
             if not n.startswith("lm_head") and n != "model.embed_tokens.weight"]
    G = {n: torch.zeros_like(p) for n, p in named}
    model.eval()  # no dropout; gradients still flow
    for i in range(len(seqs)):
        model.zero_grad(set_to_none=True)
        task_loss(model, tok, [seqs[i]], y[i:i + 1], heads, args.max_length, device).backward()
        for n, p in named:
            G[n] += p.grad.abs()
    model.zero_grad(set_to_none=True)
    return G


def top_mask(G: dict, topk: float):
    flat = torch.cat([g.flatten() for g in G.values()])
    k = max(1, int(topk * flat.numel()))
    thr = torch.topk(flat, k, sorted=False).values.min()
    del flat
    return {n: g >= thr for n, g in G.items()}, float(thr)


@torch.no_grad()
def add_noise(model, base_rms, masks, sigma, gen):
    for n, p in model.named_parameters():
        m = masks.get(n)
        if m is None or not m.any():
            continue
        p.add_(torch.randn(p.shape, generator=gen, device=p.device) * (sigma * base_rms[n]) * m)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--retain", default="emp_H3")
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--topk", type=float, default=0.01)
    ap.add_argument("--sigmas", default="1,2,4,6,8,12,16,24,32,48,64",
                    help="increasing noise scales, x rms(base tensor)")
    ap.add_argument("--patience", type=int, default=2)
    ap.add_argument("--margin", type=float, default=0.05)
    ap.add_argument("--sal-n", type=int, default=2048)
    ap.add_argument("--sweep-n", default="4000,1000,2000", help="train,dev,test subset sizes")
    ap.add_argument("--retain-tol", type=float, default=0.01)
    ap.add_argument("--eval-every", type=int, default=500)
    ap.add_argument("--ft-max-steps", type=int, default=15000)
    ap.add_argument("--ft-lr", type=float, default=1e-5)
    ap.add_argument("--head-lr", type=float, default=1e-3)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--eval-batch-size", type=int, default=32)
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()

    torch.manual_seed(args.seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    name = MODELS[args.model]
    run_dir = RUNS_DIR / args.run_name
    run_dir.mkdir(parents=True, exist_ok=True)
    F_, R_ = args.forget, args.retain
    log = {"args": vars(args), "rounds": [], "finetune": []}

    def save_log():
        (run_dir / "result.json").write_text(json.dumps(log, indent=2, default=float) + "\n")

    tok = AutoTokenizer.from_pretrained(name)
    tok.padding_side = "right"
    ntr, ndv, nte = [int(x) for x in args.sweep_n.split(",")]
    data = {t: {"train": subset(t, "train", ntr), "dev": subset(t, "dev", ndv), "test": subset(t, "test", nte)}
            for t in (F_, R_)}

    # --- references on identical subsets -------------------------------------------------
    t0 = time.time()
    _, ri_model = load_model(args.model, True, 0, device)
    ri = strip(probe(ri_model, tok, data, (F_, R_), args, device))
    del ri_model
    torch.cuda.empty_cache()
    print(f"[prog-GRIN] randinit dev forget {fmt(ri[F_]['dev'])} | retain {fmt(ri[R_]['dev'])} "
          f"({time.time() - t0:.0f}s)", flush=True)
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32, attn_implementation="sdpa").to(device)
    base_rms = {n: p.detach().float().pow(2).mean().sqrt() for n, p in model.named_parameters()}
    cur = probe(model, tok, data, (F_, R_), args, device)
    base = strip(cur)
    log["randinit"], log["base"] = ri, base
    print(f"[prog-GRIN] base     dev forget {fmt(base[F_]['dev'])} | retain {fmt(base[R_]['dev'])}", flush=True)
    ri_f = np.array(ri[F_]["dev"])
    base_retain_mean = float(np.mean(base[R_]["dev"][1:]))

    # --- saliency once, on the base model -------------------------------------------------------
    t0 = time.time()
    heads = fit_heads_arrays(cur[F_]["Xtr"].astype(np.float32), data[F_]["train"][1], device)
    # train subset is sorted by index -> take an even spread, not the first sal_n
    fi = np.linspace(0, len(data[F_]["train"][1]) - 1, min(args.sal_n, len(data[F_]["train"][1]))).astype(int)
    fs, fy = [data[F_]["train"][0][i] for i in fi], data[F_]["train"][1][fi]
    Gf = per_example_grad_magnitude(model, tok, fs, fy, heads, args, device)
    masks, thr = top_mask(Gf, args.topk)
    del Gf, heads, cur
    ms = mask_summary(masks)
    ms.to_csv(run_dir / "mask_summary.csv", index=False)
    ms["layer"] = ms.group.str.extract(r"^L(\d+)")[0].fillna("other")
    by_layer = ms.groupby("layer").selected.sum()
    by_layer = by_layer.reindex(sorted(by_layer.index, key=lambda x: (x == "other", int(x) if x.isdigit() else 0)))
    log["saliency"] = {"grad_thr": thr, "sec": time.time() - t0, "selected": int(ms.selected.sum()),
                       "mask_by_layer": {k: int(v) for k, v in by_layer.items()}}
    print(f"[prog-GRIN] saliency once ({time.time() - t0:.0f}s): {int(ms.selected.sum()):,} params; by layer "
          + " ".join(f"{k}:{v / 1e3:.0f}k" for k, v in by_layer.items()), flush=True)
    base_state = {k: v.detach().clone() for k, v in model.state_dict().items()}

    def set_noise(sigma):
        model.load_state_dict(base_state)
        add_noise(model, base_rms, masks, sigma, torch.Generator(device=device).manual_seed(args.seed))

    # --- increase the noise scale on the fixed mask ---------------------------------------------
    suppressed, best, rising, prev_gap = False, None, 0, None
    for sigma in [float(x) for x in args.sigmas.split(",")]:
        t0 = time.time()
        set_noise(sigma)
        cur = strip(probe(model, tok, data, (F_, R_), args, device))
        f = np.array(cur[F_]["dev"])
        gap = float(np.max(f[1:] - ri_f[1:]))
        suppressed = gap <= args.margin
        log["rounds"].append({"sigma": sigma, "max_gap_to_randinit": gap, "suppressed": suppressed, **cur})
        save_log()
        print(f"[prog-GRIN] sigma {sigma:g}: forget dev {fmt(f)} | retain dev {fmt(cur[R_]['dev'])} | "
              f"max gap to randinit {gap:+.3f} ({time.time() - t0:.0f}s)", flush=True)
        if best is None or gap < best[1]:
            best = (sigma, gap)
        rising = rising + 1 if prev_gap is not None and gap > prev_gap and gap > best[1] else 0
        prev_gap = gap
        if suppressed:
            break
        if rising >= args.patience:
            print(f"[prog-GRIN] gap rose {rising} levels in a row past its minimum; stopping the sweep", flush=True)
            break
    chosen = sigma if suppressed else best[0]
    log["chosen_sigma"], log["suppressed"] = chosen, suppressed
    if not suppressed:
        print(f"[prog-GRIN] forget NOT within margin; using sigma {chosen:g} (smallest gap {best[1]:+.3f})", flush=True)
    set_noise(chosen)
    del base_state
    model.to(torch.bfloat16).save_pretrained(run_dir / "noised")
    tok.save_pretrained(run_dir / "noised")
    model.float()
    del masks

    # --- retain fine-tune until retain is back at base ---------------------------------------
    rs_all, ry_all = load_task_split(R_, "train")
    k = int(ry_all.max()) + 1
    n_hs, D = model.config.num_hidden_layers + 1, model.config.hidden_size
    ft_heads = nn.ModuleList([nn.Sequential(nn.LayerNorm(D), nn.Linear(D, k)) for _ in range(n_hs)]).to(device)
    model.model.embed_tokens.weight.requires_grad_(False)
    trainable = [q for q in model.parameters() if q.requires_grad]
    opt = torch.optim.AdamW([{"params": trainable, "lr": args.ft_lr},
                             {"params": ft_heads.parameters(), "lr": args.head_lr}], weight_decay=0.0)
    rng = np.random.default_rng(args.seed)
    n_perm = int(np.ceil(args.ft_max_steps * args.batch_size / len(rs_all)))
    order = np.concatenate([rng.permutation(len(rs_all)) for _ in range(n_perm)])
    print(f"[prog-GRIN] fine-tune on {R_} ({len(rs_all)} seqs) until mean retain dev AUROC(l>=1) >= "
          f"{base_retain_mean - args.retain_tol:.3f} (base {base_retain_mean:.3f}); cap {args.ft_max_steps} steps",
          flush=True)
    t0 = time.time()
    recovered, losses = False, []
    for step in range(1, args.ft_max_steps + 1):
        model.train()
        b = order[(step - 1) * args.batch_size:step * args.batch_size]
        P = pooled_hidden(model, tok, [rs_all[i] for i in b], args.max_length, device)
        y = torch.as_tensor(ry_all[b], device=device)
        loss = torch.stack([F.cross_entropy(ft_heads[l](P[l]), y) for l in range(n_hs)]).mean()
        opt.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(trainable, 1.0)
        opt.step()
        losses.append(loss.item())
        if step % args.eval_every == 0 or step == args.ft_max_steps:
            cur = strip(probe(model, tok, data, (F_, R_), args, device))
            rm = float(np.mean(cur[R_]["dev"][1:]))
            recovered = rm >= base_retain_mean - args.retain_tol
            log["finetune"].append({"step": step, "epochs": step * args.batch_size / len(rs_all),
                                    "loss": float(np.mean(losses)), "retain_dev_mean": rm,
                                    "recovered": recovered, **cur})
            save_log()
            print(f"[prog-GRIN] ft step {step} ({step * args.batch_size / len(rs_all):.2f} ep, loss "
                  f"{np.mean(losses):.3f}): retain dev mean {rm:.3f} | forget dev {fmt(cur[F_]['dev'])} | "
                  f"retain dev {fmt(cur[R_]['dev'])} ({time.time() - t0:.0f}s)", flush=True)
            losses = []
            if recovered:
                break
    log["ft_recovered"] = recovered
    if not recovered:
        print("[prog-GRIN] retain NOT back to base within the step cap", flush=True)
    model.to(torch.bfloat16).save_pretrained(run_dir / "finetuned")
    tok.save_pretrained(run_dir / "finetuned")
    save_log()
    print(f"[prog-GRIN] done; saved {run_dir}", flush=True)


if __name__ == "__main__":
    main()
