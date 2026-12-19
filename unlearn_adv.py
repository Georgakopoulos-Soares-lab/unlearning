"""Adversarial erasure against a nonlinear (MLP) attacker, GenomeOcean.

For each pooled layer l, an MLP attacker (768 -> 256 -> 2, the same size as common.mlp_probe) is trained on
a FIFO bank of detached, standardized phage features from both classes. The representation (LoRA on the
blocks that produce the pooled layers) is trained so the attacker's prediction is uniform on fresh phage
batches:

    L_f = mean_l CE(attacker_l(z), uniform)         minimized at ln 2 when the attacker is at chance

A retain term keeps the pooled host features (RETAIN_TASKS) close to the frozen base model's:

    L_r = mean_l MSE(h_l, h_l_ref) / var_l          var_l: base phage feature variance, per layer

    L_total = alpha_f * L_f + beta * L_r

Only the representation is updated by the retain and forget terms. The attackers are updated only by
their own cross-entropy on the bank.

Caveat: the attacker is trained on a bank (default 2048 per class), which is smaller than the 20k-row
probe training set used by probe_layers.py and mlp_probe_phage.py. The official probes are the test.

Usage:
    python unlearn_adv.py --run-name adv_100M_L234 --pool-layers 2,3,4
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from peft import LoraConfig, get_peft_model
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import FORGET_TASKS, HERE, MODELS, RETAIN_TASKS, load_task_split, record_provenance

RUNS_DIR = HERE / "runs"


class _Stop(Exception):
    pass


class Attacker(nn.Module):
    """Same architecture as common.mlp_probe: one hidden layer, 2 outputs."""

    def __init__(self, d: int, hidden: int):
        super().__init__()
        self.net = nn.Sequential(nn.Linear(d, hidden), nn.GELU(), nn.Linear(hidden, 2))

    def forward(self, x):
        return self.net(x)


def parse_layers(spec: str) -> list[int]:
    out = []
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            out += list(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    if any(l < 1 for l in out):
        raise SystemExit("pool layers must be >= 1 (layer 0 is the frozen embedding readout)")
    return sorted(set(out))


def encode(tok, seqs, max_length, device):
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=max_length).to(device)
    return enc["input_ids"], enc["attention_mask"]


def pool_multi(inner, ids, attn, layers):
    """Mean over non-pad tokens of hidden_states[l] for each l in layers (same values as
    extract_features.py). hidden_states[l] is the output of decoder block l-1. The forward pass stops
    right after block max(layers)-1, since nothing deeper is used by any loss."""
    K = max(layers)
    caps, handles = {}, []

    def make_hook(i):
        def hook(mod, inp, out):
            caps[i] = out[0] if isinstance(out, tuple) else out
            if i == K:
                raise _Stop()
        return hook

    for i in range(1, K + 1):
        handles.append(inner.layers[i - 1].register_forward_hook(make_hook(i)))
    try:
        inner(input_ids=ids, attention_mask=attn)
    except _Stop:
        pass
    finally:
        for h in handles:
            h.remove()
    m = attn.unsqueeze(-1).float()
    den = m.sum(1).clamp(min=1.0)
    return {l: (caps[l].float() * m).sum(1) / den for l in layers}


def balanced_batch(y: np.ndarray, B: int, rng: np.random.Generator) -> np.ndarray:
    classes = np.unique(y)
    per = [B // len(classes) + (1 if i < B % len(classes) else 0) for i in range(len(classes))]
    return np.concatenate([rng.choice(np.flatnonzero(y == c), size=k, replace=False)
                           for c, k in zip(classes, per)])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--forget", default=FORGET_TASKS[0])
    ap.add_argument("--retain", nargs="*", default=RETAIN_TASKS)
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--pool-layers", default="2,3,4", help="hidden-state indices to attack and to keep, e.g. 2,3,4")
    ap.add_argument("--hidden", type=int, default=256, help="attacker hidden units (matches mlp_probe)")
    ap.add_argument("--att-lr", type=float, default=1e-3)
    ap.add_argument("--att-steps", type=int, default=5, help="attacker updates per representation step")
    ap.add_argument("--bank", type=int, default=2048, help="detached phage features per class per layer")
    ap.add_argument("--lr", type=float, default=1e-4, help="LoRA learning rate")
    ap.add_argument("--alpha-f", type=float, default=1.0, help="weight on the uniform-attacker loss")
    ap.add_argument("--beta", type=float, default=1.0, help="weight on the normalized retain MSE")
    ap.add_argument("--lora-r", type=int, default=16)
    ap.add_argument("--lora-alpha", type=int, default=32)
    ap.add_argument("--steps", type=int, default=1000)
    ap.add_argument("--B", type=int, default=32, help="phage batch (balanced) and host batch size")
    ap.add_argument("--whiten-n", type=int, default=1024, help="base phage sequences for standardization stats")
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--log-every", type=int, default=25)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--target", default="uniform", choices=["uniform", "dirs"],
                    help="uniform: fool a trained MLP attacker; dirs: match class means/variances along fixed directions")
    ap.add_argument("--dirs", default="", help="npz from make_directions.py (needed for --target dirs)")
    ap.add_argument("--dir-kind", default="both", choices=["cov", "mlp", "both"])
    args = ap.parse_args()
    record_provenance("unlearn_adv.py", args)

    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    name = MODELS[args.model]
    tok = AutoTokenizer.from_pretrained(name)
    tok.padding_side = "right"
    base = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32,
                                                attn_implementation="sdpa").to(device)
    layers = parse_layers(args.pool_layers)
    K = max(layers)
    if K > base.config.num_hidden_layers:
        raise SystemExit(f"pool layer {K} exceeds {base.config.num_hidden_layers} blocks")
    d = base.config.hidden_size

    # LoRA on exactly the blocks whose outputs are pooled (block i-1 produces hidden_states[i])
    blocks = "|".join(str(i) for i in range(K))
    target = (rf"model\.layers\.({blocks})\."
              rf"(self_attn\.(q_proj|k_proj|v_proj|o_proj)|mlp\.(gate_proj|up_proj|down_proj))")
    pm = get_peft_model(base, LoraConfig(r=args.lora_r, lora_alpha=args.lora_alpha, lora_dropout=0.0,
                                         target_modules=target, bias="none"))
    inner = pm.base_model.model.model
    n_train = sum(p.numel() for p in pm.parameters() if p.requires_grad)
    print(f"[ADV] {name} layers={layers} LoRA blocks 0..{K - 1} trainable={n_train:,} "
          f"attacker hidden={args.hidden} bank={args.bank}/class", flush=True)

    forget_seqs, forget_y = load_task_split(args.forget, "train")
    retain = {t: load_task_split(t, "train")[0] for t in args.retain}
    retain_names = list(retain)

    def draw_host(n):
        out = []
        for _ in range(n):
            t = retain_names[rng.integers(len(retain_names))]
            out.append(retain[t][rng.integers(len(retain[t]))])
        return out

    # Fixed standardization and variance per layer, from the frozen base model's phage features
    mu, sd = {}, {}
    with pm.disable_adapter(), torch.no_grad():
        idx = np.concatenate([rng.choice(np.flatnonzero(forget_y == c), args.whiten_n // 2, replace=False)
                              for c in (0, 1)])
        feats = {l: [] for l in layers}
        for i in range(0, len(idx), 32):
            ids, attn = encode(tok, [forget_seqs[j] for j in idx[i:i + 32]], args.max_length, device)
            h = pool_multi(inner, ids, attn, layers)
            for l in layers:
                feats[l].append(h[l])
        for l in layers:
            H = torch.cat(feats[l])
            mu[l] = H.mean(0)
            sd[l] = H.std(0).clamp(min=1e-6)
    print("[ADV] standardization from base phage features: "
          + " ".join(f"L{l}: mean|sd|={sd[l].mean().item():.4f}" for l in layers), flush=True)

    attackers = nn.ModuleList([Attacker(d, args.hidden) for _ in layers]).to(device)
    att_opt = torch.optim.Adam(attackers.parameters(), lr=args.att_lr)
    rep_params = [p for p in pm.parameters() if p.requires_grad]
    rep_opt = torch.optim.AdamW(rep_params, lr=args.lr, weight_decay=0.0)
    bank = {l: {0: None, 1: None} for l in layers}
    U = {}
    if args.target == "dirs":
        if not args.dirs:
            raise SystemExit("--target dirs needs --dirs")
        dz = np.load(args.dirs)
        kinds = ["cov", "mlp"] if args.dir_kind == "both" else [args.dir_kind]
        U = {l: torch.as_tensor(np.concatenate([dz[f"{k}_L{l}"] for k in kinds], axis=1),
                                dtype=torch.float32, device=device) for l in layers}
        # base spread along each direction (normalizes the gaps; keeps the loss on a fixed scale)
        vb = {l: (((torch.cat(feats[l]) - mu[l]) / sd[l]) @ U[l]).var(0, unbiased=False).clamp(min=1e-6)
              for l in layers}
        print(f"[ADV] target=dirs kind={kinds} directions per layer={U[layers[0]].shape[1]} "
              f"base spread along directions (L{layers[0]} median)={vb[layers[0]].median().item():.3f}", flush=True)

    log, t0 = [], time.time()
    pm.train()
    for step in range(1, args.steps + 1):
        pidx = balanced_batch(forget_y, args.B, rng)
        lab = torch.as_tensor(forget_y[pidx], device=device)
        Xp = [forget_seqs[i] for i in pidx]
        Xh = draw_host(args.B)

        with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
            hp = pool_multi(inner, *encode(tok, Xp, args.max_length, device), layers)
            hh = pool_multi(inner, *encode(tok, Xh, args.max_length, device), layers)
            with pm.disable_adapter(), torch.no_grad():
                href = pool_multi(inner, *encode(tok, Xh, args.max_length, device), layers)
        Z = {l: (hp[l] - mu[l]) / sd[l] for l in layers}

        if args.target == "dirs":
            # (b') match class means and variances along the fixed directions. Each class's stats use
            # the bank (detached) plus the fresh batch (gradient flows only through the fresh rows).
            L_f = 0.0
            for l in layers:
                P = {}
                for c in (0, 1):
                    fresh = Z[l][lab == c]
                    old = bank[l][c]
                    allc = fresh if old is None else torch.cat([old, fresh])
                    P[c] = allc @ U[l]
                m = {c: P[c].mean(0) for c in (0, 1)}
                v = {c: P[c].var(0, unbiased=False) for c in (0, 1)}
                gap = (m[1] - m[0]) ** 2 / vb[l] + (v[1] - v[0]) ** 2 / vb[l] ** 2
                L_f = L_f + (1.0 - torch.exp(-gap)).mean()   # bounded in [0, 1)
            L_f = L_f / len(layers)
            for l in layers:
                for c in (0, 1):
                    zc = Z[l][lab == c].detach()
                    bank[l][c] = zc if bank[l][c] is None else torch.cat([bank[l][c], zc])[-args.bank:]
            L_r = 0.0
            for l in layers:
                L_r = L_r + F.mse_loss(hh[l], href[l].detach()) / sd[l].pow(2).mean()
            L_r = L_r / len(layers)
            loss = args.alpha_f * L_f + args.beta * L_r
            rep_opt.zero_grad(set_to_none=True)
            loss.backward()
            if args.grad_clip > 0:
                torch.nn.utils.clip_grad_norm_(rep_params, args.grad_clip)
            rep_opt.step()
            if step == 1 or step % args.log_every == 0:
                log.append({"step": step, "L_f": L_f.item(), "L_r": L_r.item()})
                print(f"[ADV] step {step}: moment gap L_f={L_f.item():.4f} L_r={L_r.item():.5f} "
                      f"({time.time() - t0:.0f}s)", flush=True)
            continue

        # (a) attackers learn to read the phage label from the bank (detached features)
        for l in layers:
            for c in (0, 1):
                zc = Z[l][lab == c].detach()
                bank[l][c] = zc if bank[l][c] is None else torch.cat([bank[l][c], zc])[-args.bank:]
        for _ in range(args.att_steps):
            att_opt.zero_grad(set_to_none=True)
            loss_a = 0.0
            for j, l in enumerate(layers):
                X = torch.cat([bank[l][0], bank[l][1]])
                y = torch.cat([torch.zeros(len(bank[l][0])), torch.ones(len(bank[l][1]))]).long().to(device)
                loss_a = loss_a + F.cross_entropy(attackers[j](X), y)
            loss_a.backward()
            att_opt.step()

        # (b) representation makes each attacker uniform on the fresh batch; retain stays near base
        L_f = 0.0
        for j, l in enumerate(layers):
            logp = F.log_softmax(attackers[j](Z[l]), dim=-1)
            L_f = L_f + (-logp).mean()
        L_f = L_f / len(layers)
        L_r = 0.0
        for l in layers:
            L_r = L_r + F.mse_loss(hh[l], href[l].detach()) / sd[l].pow(2).mean()
        L_r = L_r / len(layers)
        loss = args.alpha_f * L_f + args.beta * L_r

        rep_opt.zero_grad(set_to_none=True)
        loss.backward()
        if args.grad_clip > 0:
            torch.nn.utils.clip_grad_norm_(rep_params, args.grad_clip)
        rep_opt.step()

        if step == 1 or step % args.log_every == 0:
            with torch.no_grad():
                accs = []
                for j, l in enumerate(layers):
                    X = torch.cat([bank[l][0], bank[l][1]])
                    y = torch.cat([torch.zeros(len(bank[l][0])), torch.ones(len(bank[l][1]))]).long().to(device)
                    accs.append(round((attackers[j](X).argmax(-1) == y).float().mean().item(), 4))
            log.append({"step": step, "L_f": L_f.item(), "L_r": L_r.item(), "attacker_acc_bank": accs})
            print(f"[ADV] step {step}: L_f={L_f.item():.4f} (ln2=0.6931) L_r={L_r.item():.5f} "
                  f"attacker acc on bank per layer={accs} ({time.time() - t0:.0f}s)", flush=True)

    elapsed = time.time() - t0
    merged = pm.merge_and_unload()
    run_dir = RUNS_DIR / args.run_name
    (run_dir / "model").mkdir(parents=True, exist_ok=True)
    merged.to(torch.bfloat16).save_pretrained(run_dir / "model")
    tok.save_pretrained(run_dir / "model")
    (run_dir / "result.json").write_text(json.dumps(
        {"args": vars(args), "layers": layers, "elapsed_sec": elapsed, "train_log": log},
        indent=2, default=lambda o: o.tolist()) + "\n")
    print(f"[ADV] done in {elapsed:.0f}s; saved {run_dir / 'model'}", flush=True)


if __name__ == "__main__":
    main()
