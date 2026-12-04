"""GRIN-style unlearning for GenomeOcean with TASK-loss gradient saliency.

GRIN (Gradient-Ratio-based Influence estimation + Noise injection):
  1. Saliency  s_i = G_forget_i / (G_retain_i + eps),  G_task_i = sum over batches of |dL_task/dtheta_i|.
     L_task is classification CE (not LM loss): frozen logistic-regression heads, fit on the base
     model's cached mean-pooled features, one per hidden_state layer; L_task = mean CE over layers.
  2. Select the top --topk fraction of parameters (global). The token-embedding table and lm_head are
     excluded by default: embeddings are the model's fixed input vocabulary (--include-embeddings
     overrides), and the task loss never reaches lm_head.
  3. Noise sweep: theta_sel += N(0, (sigma * rms(tensor))^2), from the base weights each time, sigma on
     an increasing grid. After each level: extract features on a subset, linear-probe every layer.
     Stop at the first sigma where forget is suppressed:
        for every layer l >= 1:  AUROC_forget(l) <= AUROC_randinit(l) + --margin
     (layer 0 = token embeddings is excluded: mean-pooled embeddings of ANY injective token embedding
      keep composition signal -- random init gets 0.865 there -- so parameter noise cannot remove it).
  4. Repair: fine-tune the noised model on the retain task loss (fresh trainable heads, all layers).
  5. Save noised + finetuned checkpoints (save_pretrained) for full per-layer evaluation
     (extract_features.py --checkpoint, probe_layers.py) -- see run_grin.sh.

Usage:
    python grin_unlearn.py --run-name grin_100M_phage_emp
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import pandas as pd
import torch
import torch.nn as nn
import torch.nn.functional as F
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import (HERE, MODELS, RESULTS_DIR, feat_path, linear_probe, load_task_split,
                    stratified_subsample)
from extract_features import extract

RUNS_DIR = HERE / "runs"


# ---------------------------------------------------------------------------
# Heads + task loss
# ---------------------------------------------------------------------------

def fit_heads(tag: str, task: str, device, l2: float = 1e-3, max_iter: int = 300):
    """Per-layer standardized logistic regression on cached base train features.
    Returns tensors mu (L,d), sd (L,d), W (L,k,d), b (L,k)."""
    d = np.load(feat_path(tag, task, "train"))
    X, y = torch.tensor(d["X"], dtype=torch.float32, device=device), torch.tensor(d["y"], device=device)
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


def pooled_hidden(model, tok, seqs, max_length, device):
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=max_length).to(device)
    with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
        hs = model.model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                         output_hidden_states=True).hidden_states
    m = enc["attention_mask"].unsqueeze(-1).float()
    return torch.stack([(h.float() * m).sum(1) / m.sum(1) for h in hs])  # (L, B, d)


def task_loss(model, tok, seqs, labels, heads, max_length, device):
    mu, sd, W, b = heads
    P = pooled_hidden(model, tok, seqs, max_length, device)
    logits = torch.einsum("lbd,lkd->lbk", (P - mu[:, None]) / sd[:, None], W) + b[:, None]
    y = torch.as_tensor(labels, device=device)
    return torch.stack([F.cross_entropy(logits[l], y) for l in range(len(logits))]).mean()


# ---------------------------------------------------------------------------
# Saliency
# ---------------------------------------------------------------------------

def grad_magnitude(model, tok, seqs, y, heads, args, device):
    params = [p for n, p in model.named_parameters() if not n.startswith("lm_head")]
    G = [torch.zeros_like(p) for p in params]
    model.eval()  # no dropout; gradients still flow
    for i in range(0, len(seqs), args.batch_size):
        model.zero_grad(set_to_none=True)
        task_loss(model, tok, seqs[i:i + args.batch_size], y[i:i + args.batch_size], heads,
                  args.max_length, device).backward()
        for g, p in zip(G, params):
            g += p.grad.abs()
    model.zero_grad(set_to_none=True)
    return G


def select_mask(model, Gf, Gr, topk: float, exclude_embeddings: bool = False):
    names = [n for n, _ in model.named_parameters() if not n.startswith("lm_head")]
    eps = 1e-3 * torch.cat([g.flatten() for g in Gr]).mean()
    S = [gf / (gr + eps) for gf, gr in zip(Gf, Gr)]
    if exclude_embeddings:
        S = [torch.zeros_like(s) if n == "model.embed_tokens.weight" else s for n, s in zip(names, S)]
    flat = torch.cat([s.flatten() for s in S])
    k = max(1, int(topk * flat.numel()))
    thr = torch.topk(flat, k, sorted=False).values.min()
    masks = {n: (s >= thr) for n, s in zip(names, S)}
    return masks, float(thr)


def mask_summary(masks) -> pd.DataFrame:
    rows = []
    for n, m in masks.items():
        part = n.split(".")
        group = f"L{part[2]}.{part[-2]}" if part[1] == "layers" else part[1]
        rows.append({"param": n, "group": group, "selected": int(m.sum()), "numel": m.numel()})
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Noise + quick eval
# ---------------------------------------------------------------------------

@torch.no_grad()
def apply_noise(model, base_state, masks, sigma, seed):
    model.load_state_dict(base_state)
    gen = torch.Generator(device=next(model.parameters()).device).manual_seed(seed)
    for n, p in model.named_parameters():
        m = masks.get(n)
        if m is None or not m.any():
            continue
        rms = base_state[n].float().pow(2).mean().sqrt()
        noise = torch.randn(p.shape, generator=gen, device=p.device) * sigma * rms
        p.add_(noise * m)


def subset(task, split, n, seed=0):
    s, y = load_task_split(task, split)
    idx = stratified_subsample(y, n, seed) if n and n < len(y) else np.arange(len(y))
    return [s[i] for i in idx], y[idx]


@torch.no_grad()
def quick_probe(model, tok, data, args, device):
    """data: {task: {split: (seqs, y)}} -> {task: [test auroc per layer]}"""
    model.eval()
    n_hs = model.config.num_hidden_layers + 1
    out = {}
    for task, D in data.items():
        # NOTE: extraction runs under autocast, probe fitting must NOT -- fitting the LBFGS probe in
        # bf16 destroys it (measured: 0.476 vs 0.983 AUROC on identical features).
        with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
            X = {s: extract(tok, model, D[s][0], list(range(n_hs)), device, args.eval_batch_size,
                            args.max_length) for s in D}
        out[task] = [linear_probe(X["train"][l].astype(np.float32), D["train"][1],
                                  X["dev"][l].astype(np.float32), D["dev"][1],
                                  X["test"][l].astype(np.float32), D["test"][1])[1]["auroc"]
                     for l in range(n_hs)]
    return out


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--forget", default="phage_fragments")
    ap.add_argument("--retain", default="emp_H3")
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--sal-n", type=int, default=2048, help="train seqs per task for saliency")
    ap.add_argument("--topk", type=float, default=0.01, help="fraction of params to noise")
    ap.add_argument("--include-embeddings", action="store_true",
                    help="also noise/train the token-embedding table (default: embeddings stay fixed)")
    ap.add_argument("--sigmas", default="0.5,1,2,4,8,16,32,64")
    ap.add_argument("--margin", type=float, default=0.05)
    ap.add_argument("--randinit-tag", default="GenomeOcean-100M_randinit_s0")
    ap.add_argument("--sweep-n", default="4000,1000,2000", help="train,dev,test subset sizes for the sweep")
    ap.add_argument("--ft-epochs", type=float, default=1.0, help="retain fine-tune epochs")
    ap.add_argument("--ft-steps", type=int, default=0,
                    help="retain fine-tune steps; overrides --ft-epochs when > 0")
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
    base_tag = f"GenomeOcean-{args.model}"
    run_dir = RUNS_DIR / args.run_name
    run_dir.mkdir(parents=True, exist_ok=True)
    tok = AutoTokenizer.from_pretrained(name)
    tok.padding_side = "right"
    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32, attn_implementation="sdpa").to(device)
    base_state = {k: v.detach().clone() for k, v in model.state_dict().items()}
    log = {"args": vars(args)}

    # --- 1. heads + saliency --------------------------------------------------
    t0 = time.time()
    heads = {t: fit_heads(base_tag, t, device) for t in (args.forget, args.retain)}
    fs, fy = subset(args.forget, "train", args.sal_n, args.seed)
    rs, ry = subset(args.retain, "train", args.sal_n, args.seed)
    Gf = grad_magnitude(model, tok, fs, fy, heads[args.forget], args, device)
    Gr = grad_magnitude(model, tok, rs, ry, heads[args.retain], args, device)
    masks, thr = select_mask(model, Gf, Gr, args.topk, exclude_embeddings=not args.include_embeddings)
    del Gf, Gr
    summ = mask_summary(masks)
    summ.to_csv(run_dir / "mask_summary.csv", index=False)
    by_group = summ.groupby("group")[["selected", "numel"]].sum()
    by_group["frac"] = by_group.selected / by_group.numel
    print(f"[GRIN] saliency done ({time.time() - t0:.0f}s); ratio threshold {thr:.3g}; "
          f"{int(summ.selected.sum()):,} params selected", flush=True)
    print("[GRIN] most-selected groups: " + ", ".join(
        f"{g}={r.frac:.3f}" for g, r in by_group.sort_values('frac', ascending=False).head(8).iterrows()), flush=True)

    # --- 2. noise sweep ---------------------------------------------------------
    ntr, ndv, nte = [int(x) for x in args.sweep_n.split(",")]
    data = {t: {"train": subset(t, "train", ntr), "dev": subset(t, "dev", ndv), "test": subset(t, "test", nte)}
            for t in (args.forget, args.retain)}
    ri = pd.read_csv(RESULTS_DIR / f"probe_{args.randinit_tag}.csv")
    ri = ri[ri.task == args.forget].sort_values("layer").auroc.to_numpy()
    sweep = [{"sigma": 0.0, **quick_probe(model, tok, data, args, device)}]
    print(f"[GRIN] sigma=0 forget {np.round(sweep[0][args.forget], 3).tolist()}", flush=True)
    chosen = None
    for sigma in [float(s) for s in args.sigmas.split(",")]:
        apply_noise(model, base_state, masks, sigma, args.seed)
        r = quick_probe(model, tok, data, args, device)
        f = np.array(r[args.forget])
        ok = bool(np.all(f[1:] <= ri[1:] + args.margin))
        sweep.append({"sigma": sigma, **r, "suppressed": ok})
        print(f"[GRIN] sigma={sigma} forget {np.round(f, 3).tolist()} | retain "
              f"{np.round(r[args.retain], 3).tolist()} | suppressed={ok}", flush=True)
        if ok:
            chosen = sigma
            break
    log["sweep"] = sweep
    log["chosen_sigma"] = chosen
    if chosen is None:
        print("[GRIN] forget never suppressed within sigma grid; keeping the largest sigma", flush=True)
        chosen = float(args.sigmas.split(",")[-1])
    model.to(torch.bfloat16).save_pretrained(run_dir / "noised")
    tok.save_pretrained(run_dir / "noised")
    model.float()

    # --- 3. retain fine-tune (task loss, fresh heads) -----------------------------
    rs_all, ry_all = load_task_split(args.retain, "train")
    k = int(ry_all.max()) + 1
    n_hs, D = model.config.num_hidden_layers + 1, model.config.hidden_size
    ft_heads = nn.ModuleList([nn.Sequential(nn.LayerNorm(D), nn.Linear(D, k)) for _ in range(n_hs)]).to(device)
    model.model.embed_tokens.weight.requires_grad_(args.include_embeddings)
    trainable = [q for q in model.parameters() if q.requires_grad]
    print(f"[GRIN] fine-tune: embeddings {'trainable' if args.include_embeddings else 'FROZEN'}; "
          f"{sum(q.numel() for q in trainable):,} trainable params", flush=True)
    opt = torch.optim.AdamW([{"params": trainable, "lr": args.ft_lr},
                             {"params": ft_heads.parameters(), "lr": args.head_lr}], weight_decay=0.0)
    steps = args.ft_steps or int(np.ceil(args.ft_epochs * len(rs_all) / args.batch_size))
    rng = np.random.default_rng(args.seed)
    n_perm = int(np.ceil(steps * args.batch_size / len(rs_all)))  # enough reshuffled passes to cover `steps`
    order = np.concatenate([rng.permutation(len(rs_all)) for _ in range(n_perm)])
    print(f"[GRIN] fine-tune {steps} steps = {steps * args.batch_size / len(rs_all):.2f} epochs "
          f"over {len(rs_all)} {args.retain} seqs", flush=True)
    model.train()
    ft_log = []
    t0 = time.time()
    for step in range(steps):
        b = order[step * args.batch_size:(step + 1) * args.batch_size]
        P = pooled_hidden(model, tok, [rs_all[i] for i in b], args.max_length, device)
        y = torch.as_tensor(ry_all[b], device=device)
        loss = torch.stack([F.cross_entropy(ft_heads[l](P[l]), y) for l in range(n_hs)]).mean()
        opt.zero_grad(set_to_none=True)
        loss.backward()
        torch.nn.utils.clip_grad_norm_(trainable, 1.0)
        opt.step()
        if step % 100 == 0 or step == steps - 1:
            ft_log.append({"step": step, "loss": loss.item()})
            print(f"[GRIN] ft step {step}/{steps}: retain task loss {loss.item():.4f}", flush=True)
    log["finetune"] = {"steps": steps, "elapsed_sec": time.time() - t0, "log": ft_log}
    after_ft = quick_probe(model, tok, data, args, device)
    log["after_ft_quick"] = after_ft
    print(f"[GRIN] after ft: forget {np.round(after_ft[args.forget], 3).tolist()} | retain "
          f"{np.round(after_ft[args.retain], 3).tolist()}", flush=True)
    model.to(torch.bfloat16).save_pretrained(run_dir / "finetuned")
    tok.save_pretrained(run_dir / "finetuned")
    (run_dir / "result.json").write_text(json.dumps(log, indent=2, default=float) + "\n")
    print(f"[GRIN] done; saved {run_dir}", flush=True)


if __name__ == "__main__":
    main()
