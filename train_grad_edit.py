"""Gradient-based edit of one block (layer L, block L-1): retain-anchored representation + fresh-attacker
distribution match on the phage classes.

Trainable: block L-1 self_attn.o_proj and mlp.down_proj (everything else frozen).
Pooled representation: mean over non-pad tokens of hidden_states[L] (same as feature extraction).

Loss per step:
  L_f = (mean_{phage, y=1} sigmoid(s) - mean_{phage, y=0} sigmoid(s))^2,  s = attacker logit difference
        on pooled phage features. Bounded in [0, 1]. Drives the attacker's score distributions together.
  L_r = mean(((h_edit - h_base) / sd)^2) over pooled retain sequences (retain anchor, Option A).
  L   = lam_f * L_f + beta * L_r

Attacker: 256-unit MLP trained on a FIFO bank of recent detached phage features (att_steps Adam steps per
outer step), so it tracks the representation.

Monitoring: attacker AUROC on phage DEV (512 seqs) every log_every steps. Dev is for monitoring only.
Saves runs/<run>/model. Evaluate afterwards with eval_dev.py (dev only).
"""
import argparse
import csv
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
from sklearn.metrics import roc_auc_score
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, RETAIN_TASKS, DATA_DIR

HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument("--layer", type=int, default=1)
ap.add_argument("--steps", type=int, default=800)
ap.add_argument("--bs", type=int, default=16, help="phage sequences per step (half per class not enforced)")
ap.add_argument("--retain-per-task", type=int, default=8)
ap.add_argument("--lam-f", type=float, default=1.0)
ap.add_argument("--beta", type=float, default=1.0)
ap.add_argument("--lr", type=float, default=1e-5)
ap.add_argument("--bank", type=int, default=1024, help="per class")
ap.add_argument("--att-steps", type=int, default=3)
ap.add_argument("--refit-every", type=int, default=0, help="if >0: refit the attacker to convergence every N steps")
ap.add_argument("--max-length", type=int, default=2048)
ap.add_argument("--log-every", type=int, default=50)
ap.add_argument("--run", required=True)
args = ap.parse_args()

torch.manual_seed(0)
rng = np.random.default_rng(0)
dev = "cuda" if torch.cuda.is_available() else "cpu"
L, blk_i = args.layer, args.layer - 1

name = MODELS["100M"]
tok = AutoTokenizer.from_pretrained(name)
tok.padding_side = "right"
if tok.pad_token is None:
    tok.pad_token = tok.eos_token
model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32, attn_implementation="sdpa").to(dev).eval()
base = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32, attn_implementation="sdpa").to(dev).eval()
for p in model.parameters():
    p.requires_grad_(False)
blk = model.model.layers[blk_i]
enc_params = [blk.self_attn.o_proj.weight, blk.mlp.down_proj.weight]
for p in enc_params:
    p.requires_grad_(True)
enc_opt = torch.optim.AdamW(enc_params, lr=args.lr, weight_decay=0.0)

# standardization scale: base phage train features at this layer (same as the loop)
sd = np.load(HERE / "features" / "GenomeOcean-100M" / "phage_fragments_train.npz")["X"][L].astype(np.float64).std(0) + 1e-6
sd_t = torch.as_tensor(sd, dtype=torch.float32, device=dev)


def pooled(m, seqs):
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=args.max_length).to(dev)
    out = m(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"], output_hidden_states=True)
    hs = out.hidden_states[L]
    msk = enc["attention_mask"].to(hs.dtype)
    return (hs * msk[..., None]).sum(1) / msk.sum(1, keepdim=True)


def load_seqs(task, split):
    with (DATA_DIR / task / f"{split}.csv").open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    return [r["sequence"] for r in rows], np.array([int(r["label"]) for r in rows], dtype=np.int64)


ph_seqs, ph_y = load_seqs("phage_fragments", "train")
dv_seqs, dv_y = load_seqs("phage_fragments", "dev")
ret = {t: load_seqs(t, "train")[0] for t in RETAIN_TASKS}
print(f"[data] phage train {len(ph_seqs)}, dev {len(dv_seqs)}; retain tasks {[(t, len(s)) for t, s in ret.items()]}", flush=True)

# dev monitor subset (monitoring only)
mon = rng.choice(len(dv_seqs), min(512, len(dv_seqs)), replace=False)
mon_seqs = [dv_seqs[i] for i in mon]
mon_y = dv_y[mon]

att = nn.Sequential(nn.Linear(768, 256), nn.GELU(), nn.Linear(256, 2)).to(dev)
att_opt = torch.optim.Adam(att.parameters(), lr=1e-3, weight_decay=1e-4)
bank = {0: [], 1: []}


def bank_tensor(c):
    return torch.cat(bank[c], 0)[-args.bank:]


def monitor(step):
    model.eval()
    with torch.no_grad():
        feats = torch.cat([pooled(model, mon_seqs[i:i + 16]) for i in range(0, len(mon_seqs), 16)], 0)
        s = torch.softmax(att(feats), 1)[:, 1].cpu().numpy()
    auc = roc_auc_score(mon_y, s)
    print(f"[monitor] step {step}: attacker dev AUROC {auc:.4f}", flush=True)


for step in range(1, args.steps + 1):
    # ---- phage batch (with grad through block L-1)
    idx = rng.choice(len(ph_seqs), args.bs, replace=False)
    hp = pooled(model, [ph_seqs[i] for i in idx])
    yp = torch.as_tensor(ph_y[idx], device=dev)
    for c in (0, 1):
        if (yp == c).any():
            bank[c].append(hp[yp == c].detach())
            bank[c] = [torch.cat(bank[c], 0)[-args.bank:]]

    # ---- retain batch: edited (grad) vs base (no grad), same sequences
    rseqs, rtask = [], []
    for t in RETAIN_TASKS:
        pick = rng.choice(len(ret[t]), args.retain_per_task, replace=False)
        rseqs += [ret[t][i] for i in pick]
    hr = pooled(model, rseqs)
    with torch.no_grad():
        hb = pooled(base, rseqs)
    L_r = (((hr - hb) / sd_t) ** 2).mean()

    # ---- forget loss through the current attacker
    s = torch.softmax(att(hp), 1)[:, 1]
    L_f = (s[yp == 1].mean() - s[yp == 0].mean()) ** 2 if ((yp == 1).any() and (yp == 0).any()) else torch.zeros((), device=dev)

    loss = args.lam_f * L_f + args.beta * L_r
    enc_opt.zero_grad()
    loss.backward()
    enc_opt.step()

    # ---- attacker tracks the representation: a few steps on the bank
    if len(bank[0]) and len(bank[1]) and bank_tensor(0).shape[0] >= 32 and bank_tensor(1).shape[0] >= 32:
        att.train()
        for _ in range(args.att_steps):
            b0 = bank_tensor(0); b1 = bank_tensor(1)
            i0 = torch.randint(0, b0.shape[0], (64,), device=dev); i1 = torch.randint(0, b1.shape[0], (64,), device=dev)
            x = torch.cat([b0[i0], b1[i1]], 0)
            t = torch.cat([torch.zeros(64, dtype=torch.long, device=dev), torch.ones(64, dtype=torch.long, device=dev)])
            att_loss = nn.functional.cross_entropy(att(x), t)
            att_opt.zero_grad(); att_loss.backward(); att_opt.step()
        att.eval()

    if args.refit_every and step % args.refit_every == 0 and bank_tensor(0).shape[0] >= 32 and bank_tensor(1).shape[0] >= 32:
        from iterative_mlp import fit_mlp
        Xb = torch.cat([bank_tensor(0), bank_tensor(1)], 0).detach().cpu().numpy().astype(np.float64)
        Yb = np.concatenate([np.zeros(bank_tensor(0).shape[0], dtype=np.int64), np.ones(bank_tensor(1).shape[0], dtype=np.int64)])
        net, _ = fit_mlp(Xb, Yb, epochs=40, seed=step)
        att = net.to(dev).eval()
        att_opt = torch.optim.Adam(att.parameters(), lr=1e-3, weight_decay=1e-4)
        print(f"[refit] step {step}: attacker refit on {len(Yb)} bank features", flush=True)

    if step % args.log_every == 0 or step == 1:
        print(f"[train] step {step}: L_f={L_f.item():.4f} L_r={L_r.item():.4f} total={loss.item():.4f}", flush=True)
        monitor(step)

model.eval()
out_dir = HERE / "runs" / args.run / "model"
out_dir.mkdir(parents=True, exist_ok=True)
model.save_pretrained(out_dir)
tok.save_pretrained(out_dir)
print(f"saved {out_dir}", flush=True)
