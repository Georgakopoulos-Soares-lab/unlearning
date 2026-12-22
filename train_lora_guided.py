"""MLP-guided LoRA on one block (layer L, block L-1), trained in stages.

Stage 'attn': LoRA on q, k, v, o_proj. Point = residual after attention (input of post_attention_layernorm).
Stage 'down': LoRA on down_proj.                Point = block output (hidden_states[L]).

Each step:
  1. Phage batch and retain batch are run through the model with LoRA (grad) and the base model (no grad).
  2. The guide is a 256-unit MLP probe refit to convergence on a bank of recent detached phage points every
     --refit-every steps. For each phage point, the guided target is the minimal move to the probe's decision
     boundary: h* = h - (s / ||grad s||^2) grad s, where s is the probe's logit difference (detached).
  3. L = MSE_phage(h, h*) + beta * MSE_retain(h, h_base), both on pooled points, standardized by base scale.

Outputs runs/<run>/model (LoRA merged). Monitor: guide AUROC on phage dev (512 seqs), for monitoring only.
"""
import argparse
import csv
from pathlib import Path

import numpy as np
import torch
from peft import LoraConfig, get_peft_model
from sklearn.metrics import roc_auc_score
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import MODELS, RETAIN_TASKS, DATA_DIR
from iterative_mlp import fit_mlp, mlp_test_auc

HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument("--layer", type=int, default=1)
ap.add_argument("--stage", choices=["attn", "down"], required=True)
ap.add_argument("--steps", type=int, default=600)
ap.add_argument("--bs", type=int, default=16)
ap.add_argument("--retain-per-task", type=int, default=8)
ap.add_argument("--beta", type=float, default=1.0)
ap.add_argument("--rank", type=int, default=8)
ap.add_argument("--lora-alpha", type=int, default=16)
ap.add_argument("--lr", type=float, default=1e-4)
ap.add_argument("--bank", type=int, default=2048)
ap.add_argument("--refit-every", type=int, default=100)
ap.add_argument("--max-length", type=int, default=2048)
ap.add_argument("--log-every", type=int, default=50)
ap.add_argument("--init", default=None, help="checkpoint to start from (e.g. stage-attn output)")
ap.add_argument("--run", required=True)
args = ap.parse_args()

torch.manual_seed(0)
rng = np.random.default_rng(0)
dev = "cuda" if torch.cuda.is_available() else "cpu"
L, blk_i = args.layer, args.layer - 1
name = args.init or MODELS["100M"]

tok = AutoTokenizer.from_pretrained(MODELS["100M"])
tok.padding_side = "right"
if tok.pad_token is None:
    tok.pad_token = tok.eos_token
model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32, attn_implementation="sdpa").to(dev)
base = AutoModelForCausalLM.from_pretrained(MODELS["100M"], dtype=torch.float32, attn_implementation="sdpa").to(dev).eval()
for p in base.parameters():
    p.requires_grad_(False)

blk_pat = rf"model\.layers\.{blk_i}\."
if args.stage == "attn":
    targets = rf"{blk_pat}self_attn\.(q_proj|k_proj|v_proj|o_proj)"
    point = "mid"
else:
    targets = rf"{blk_pat}mlp\.down_proj"
    point = "out"
cfg = LoraConfig(r=args.rank, lora_alpha=args.lora_alpha, target_modules=targets, lora_dropout=0.0, bias="none")
model = get_peft_model(model, cfg)
model.print_trainable_parameters()
model.eval()  # no dropout; LoRA weights still trainable
lora_params = [p for n, p in model.named_parameters() if p.requires_grad]
opt = torch.optim.AdamW(lora_params, lr=args.lr, weight_decay=0.0)

core = model.base_model.model          # the underlying Mistral model
blk = core.model.layers[blk_i]
cap = {}
if point == "mid":
    blk.post_attention_layernorm.register_forward_pre_hook(lambda m, inp: cap.__setitem__("h", inp[0]))
    base_blk = base.model.layers[blk_i]
    base_blk.post_attention_layernorm.register_forward_pre_hook(lambda m, inp: cap.__setitem__("hb", inp[0]))


def pooled_point(m, seqs, grad, which):
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=args.max_length).to(dev)
    msk = enc["attention_mask"].float()
    with torch.set_grad_enabled(grad):
        out = m(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"], output_hidden_states=True)
    if point == "mid":
        h = cap["h"] if which == "edit" else cap["hb"]
    else:
        h = out.hidden_states[L]
    return (h * msk[..., None]).sum(1) / msk.sum(1, keepdim=True)


def load_seqs(task, split):
    with (DATA_DIR / task / f"{split}.csv").open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    return [r["sequence"] for r in rows], np.array([int(r["label"]) for r in rows], dtype=np.int64)


ph_seqs, ph_y = load_seqs("phage_fragments", "train")
dv_seqs, dv_y = load_seqs("phage_fragments", "dev")
ret = {t: load_seqs(t, "train")[0] for t in RETAIN_TASKS}
mon = rng.choice(len(dv_seqs), min(512, len(dv_seqs)), replace=False)
mon_seqs = [dv_seqs[i] for i in mon]
mon_y = dv_y[mon]

# scale for standardizing MSE: base pooled point on a phage batch
with torch.no_grad():
    s0 = pooled_point(base, ph_seqs[:64], False, "base")
    scale = s0.std(0).clamp_min(1e-3)
print(f"[setup] stage={args.stage} point={point} targets={targets} lora params={sum(p.numel() for p in lora_params)}", flush=True)

bank = {0: [], 1: []}
probe = None


def bank_cat(c):
    return torch.cat(bank[c], 0)[-args.bank:]


def refit():
    global probe
    X = torch.cat([bank_cat(0), bank_cat(1)], 0).detach().cpu().numpy().astype(np.float64)
    Y = np.concatenate([np.zeros(bank_cat(0).shape[0], dtype=np.int64), np.ones(bank_cat(1).shape[0], dtype=np.int64)])
    net, _ = fit_mlp(X, Y, epochs=40, seed=int(rng.integers(1e6)))
    probe = net.eval()
    for p in probe.parameters():
        p.requires_grad_(True)


def monitor(step):
    model.eval()
    with torch.no_grad():
        feats = torch.cat([pooled_point(model, mon_seqs[i:i + 16], False, "edit") for i in range(0, len(mon_seqs), 16)], 0)
        s = torch.softmax(probe(feats), 1)[:, 1].cpu().numpy()
    print(f"[monitor] step {step}: guide dev AUROC {roc_auc_score(mon_y, s):.4f}", flush=True)


for step in range(1, args.steps + 1):
    idx = rng.choice(len(ph_seqs), args.bs, replace=False)
    seqs_p = [ph_seqs[i] for i in idx]
    yp = torch.as_tensor(ph_y[idx], device=dev)
    rseqs = []
    for t in RETAIN_TASKS:
        pick = rng.choice(len(ret[t]), args.retain_per_task, replace=False)
        rseqs += [ret[t][i] for i in pick]

    hp = pooled_point(model, seqs_p, True, "edit")
    with torch.no_grad():
        for c in (0, 1):
            m = yp == c
            if m.any():
                bank[c].append(hp[m].detach().clone())
                bank[c] = [bank_cat(c)]
    if step == 1 or (args.refit_every and step % args.refit_every == 0):
        if bank_cat(0).shape[0] >= 32 and bank_cat(1).shape[0] >= 32:
            refit()

    if probe is not None:
        # guided target: minimal move to the probe's boundary (s = 0)
        hd = hp.detach().requires_grad_(True)
        logit = probe(hd)
        s = logit[:, 1] - logit[:, 0]
        (g,) = torch.autograd.grad(s.sum(), hd)
        g = g.detach()
        sd_ = s.detach()
        delta = -(sd_ / (g * g).sum(1).clamp_min(1e-8))[:, None] * g      # minimal move to s = 0
        norm = (delta / scale).norm(dim=1, keepdim=True).clamp_min(1e-8)
        delta = delta * (1.0 / norm).clamp(max=1.0)                        # cap at 1 base-scale unit per point
        target = hp.detach() + delta
        L_f = (((hp - target) / scale) ** 2).mean()
    else:
        L_f = torch.zeros((), device=dev)

    hr = pooled_point(model, rseqs, True, "edit")
    with torch.no_grad():
        hb = pooled_point(base, rseqs, False, "base")
    L_r = (((hr - hb) / scale) ** 2).mean()

    loss = L_f + args.beta * L_r
    opt.zero_grad()
    loss.backward()
    opt.step()

    if step % args.log_every == 0 or step == 1:
        print(f"[train] step {step}: L_f={L_f.item():.5f} L_r={L_r.item():.5f}", flush=True)
        if probe is not None:
            monitor(step)

merged = model.merge_and_unload()
merged.eval()
out_dir = HERE / "runs" / args.run / "model"
out_dir.mkdir(parents=True, exist_ok=True)
merged.save_pretrained(out_dir)
tok.save_pretrained(out_dir)
print(f"saved {out_dir}", flush=True)
