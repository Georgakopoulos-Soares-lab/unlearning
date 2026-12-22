"""Task-anchored, attacker-ensemble nonlinear unlearning for GenomeOcean-100M.

Unlike train_grad_edit.py / train_lora_guided.py:
  1. Preserves retain tasks with TASK-HEAD losses (pre-fit linear + MLP probes on base features
     using ground-truth retain labels, plus optional tiny MSE anchor), instead of locking the
     entire 768-d hidden state with full-vector MSE. This leaves retain-irrelevant directions
     free to erase nonlinear phage signal.
  2. Uses an ENSEMBLE of diverse nonlinear attackers (256-unit GELU MLP, 512-unit SiLU MLP,
     2-layer 256->128 GELU MLP) trained on a FIFO bank of recent detached phage features, with
     both continuous inner updates and periodic full refits.
  3. Supports editing multiple blocks jointly (blocks 0..layer-1) via LoRA (q,k,v,o,down_proj)
     or full-weight o_proj/down_proj, with optional embed_tokens LoRA, using bf16 autocast for speed.
  4. Runs an in-script DEV-only fresh-attacker evaluation at the end (no test split read).
"""
import argparse
import csv
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import DATA_DIR, MODELS, RETAIN_TASKS

HERE = Path(__file__).resolve().parent
BASE_FEAT = HERE / "features" / "GenomeOcean-100M"
RAND_FEAT = HERE / "features" / "GenomeOcean-100M_randinit_s0"


def load_seqs(task, split):
    with (DATA_DIR / task / f"{split}.csv").open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    return [r["sequence"] for r in rows], np.array([int(r["label"]) for r in rows], dtype=np.int64)


def make_attacker(kind: str, d: int = 768, n_classes: int = 2) -> nn.Module:
    if kind == "lin":
        return nn.Linear(d, n_classes)
    if kind == "mlp256":
        return nn.Sequential(nn.Linear(d, 256), nn.GELU(), nn.Linear(256, n_classes))
    if kind == "mlp512":
        return nn.Sequential(nn.Linear(d, 512), nn.SiLU(), nn.Linear(512, n_classes))
    if kind == "mlp2l":
        return nn.Sequential(
            nn.Linear(d, 256), nn.GELU(), nn.Dropout(0.1),
            nn.Linear(256, 128), nn.GELU(),
            nn.Linear(128, n_classes),
        )
    raise ValueError(f"unknown attacker kind: {kind}")


def compute_auroc(y, probs):
    if probs.shape[1] == 2:
        return float(roc_auc_score(y, probs[:, 1]))
    return float(roc_auc_score(y, probs, multi_class="ovr", average="macro"))


def fit_probe_on_features(Xtr, ytr, Xdv, ydv, kind="mlp256", epochs=35, seed=0, lr=1e-3, dev="cuda"):
    n_classes = int(max(ytr.max(), ydv.max())) + 1
    torch.manual_seed(seed)
    net = make_attacker(kind, Xtr.shape[1], n_classes=n_classes).to(dev)
    opt = torch.optim.Adam(net.parameters(), lr=lr, weight_decay=1e-4)
    Xt = torch.as_tensor(Xtr, dtype=torch.float32, device=dev)
    yt = torch.as_tensor(ytr, dtype=torch.long, device=dev)
    Xd = torch.as_tensor(Xdv, dtype=torch.float32, device=dev)
    best, best_state = -1.0, None
    n = len(Xt)
    for _ in range(epochs):
        net.train()
        p = torch.randperm(n, device=dev)
        for i in range(0, n, 256):
            b = p[i:i + 256]
            loss = F.cross_entropy(net(Xt[b]), yt[b])
            opt.zero_grad(); loss.backward(); opt.step()
        net.eval()
        with torch.no_grad():
            pdv = torch.softmax(net(Xd), 1).cpu().numpy()
        a = compute_auroc(ydv, pdv)
        if a > best:
            best = a
            best_state = {k: v.detach().clone() for k, v in net.state_dict().items()}
    net.load_state_dict(best_state)
    net.eval()
    return net, best


def fit_linear_torch(Xtr, ytr, dev="cuda"):
    n_classes = int(ytr.max()) + 1
    clf = LogisticRegression(max_iter=500, C=1.0)
    clf.fit(Xtr, ytr)
    lin = nn.Linear(Xtr.shape[1], n_classes).to(dev)
    with torch.no_grad():
        lin.weight.zero_()
        lin.bias.zero_()
        if n_classes == 2:
            lin.weight[1].copy_(torch.as_tensor(clf.coef_[0], dtype=torch.float32, device=dev))
            lin.bias[1].copy_(torch.as_tensor(clf.intercept_[0], dtype=torch.float32, device=dev))
        else:
            lin.weight.copy_(torch.as_tensor(clf.coef_, dtype=torch.float32, device=dev))
            lin.bias.copy_(torch.as_tensor(clf.intercept_, dtype=torch.float32, device=dev))
    lin.eval()
    for p in lin.parameters():
        p.requires_grad_(False)
    return lin, clf


def linear_auroc(lin_module, Zdv, ydv, dev="cuda"):
    with torch.no_grad():
        logits = lin_module(torch.as_tensor(Zdv, dtype=torch.float32, device=dev))
        probs = torch.softmax(logits, 1).cpu().numpy()
    return compute_auroc(ydv, probs)


def extract_pooled_layer(model, tok, seqs, layer, batch_size=32, max_length=2048, dev="cuda", amp=True):
    model.eval()
    chunks = []
    with torch.no_grad():
        for i in range(0, len(seqs), batch_size):
            enc = tok(seqs[i:i + batch_size], return_tensors="pt", padding=True,
                      truncation=True, max_length=max_length).to(dev)
            with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=amp and dev == "cuda"):
                out = model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                            output_hidden_states=True)
            hs = out.hidden_states[layer].float()
            msk = enc["attention_mask"].float()
            pooled = (hs * msk[..., None]).sum(1) / msk.sum(1, keepdim=True)
            chunks.append(pooled.cpu().numpy())
    return np.concatenate(chunks, axis=0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--layer", type=int, default=4, help="target stream layer (edits blocks 0..layer-1)")
    ap.add_argument("--start-block", type=int, default=0, help="first block index to edit")
    ap.add_argument("--mode", choices=["lora", "full"], default="lora")
    ap.add_argument("--train-embed", action="store_true", help="also train embed_tokens (LoRA not used)")
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--lora-alpha", type=int, default=32)
    ap.add_argument("--steps", type=int, default=600)
    ap.add_argument("--bs", type=int, default=16, help="phage batch size")
    ap.add_argument("--retain-per-task", type=int, default=8)
    ap.add_argument("--lam-f", type=float, default=1.0)
    ap.add_argument("--beta", type=float, default=2.0, help="retain task-head weight")
    ap.add_argument("--hinge-retain", action="store_true", help="only penalize retain CE above 1.05x base CE")
    ap.add_argument("--mse-weight", type=float, default=0.0, help="optional weak MSE anchor to base features")
    ap.add_argument("--retain-mode", choices=["task", "mse", "both"], default="task")
    ap.add_argument("--forget-loss", choices=["ce_uniform", "gap_plus_ce"], default="gap_plus_ce")
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--bank", type=int, default=2048, help="per class FIFO bank size")
    ap.add_argument("--att-steps", type=int, default=4)
    ap.add_argument("--refit-every", type=int, default=100)
    ap.add_argument("--attackers", default="lin,mlp256,mlp512,mlp2l")
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--log-every", type=int, default=50)
    ap.add_argument("--splice-w", type=float, default=2.0)
    ap.add_argument("--h3k9-w", type=float, default=2.0)
    ap.add_argument("--eval-n", type=int, default=6000, help="phage train rows for end dev fresh-eval")
    ap.add_argument("--no-amp", action="store_true")
    ap.add_argument("--init", default=None)
    ap.add_argument("--run", required=True)
    args = ap.parse_args()

    t0 = time.time()
    torch.manual_seed(0)
    rng = np.random.default_rng(0)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    use_amp = (not args.no_amp) and dev == "cuda"
    L = args.layer

    # Load base stats & pre-fit frozen task-head retain probes on BASE features
    ph_base = np.load(BASE_FEAT / "phage_fragments_train.npz")["X"][L].astype(np.float64)
    mu = ph_base.mean(0)
    sd = ph_base.std(0) + 1e-6
    mu_t = torch.as_tensor(mu, dtype=torch.float32, device=dev)
    sd_t = torch.as_tensor(sd, dtype=torch.float32, device=dev)

    ret_weights = {t: 1.0 for t in RETAIN_TASKS}
    ret_weights["splice_reconstructed"] = args.splice_w
    ret_weights["nt_H3K9me3"] = args.h3k9_w

    ret_lin_heads = {}
    ret_mlp_heads = {}
    print(f"[setup] pre-fitting base retain task heads at layer {L}...", flush=True)
    for t in RETAIN_TASKS:
        dtr = np.load(BASE_FEAT / f"{t}_train.npz")
        ddv = np.load(BASE_FEAT / f"{t}_dev.npz")
        Xtr_z = (dtr["X"][L].astype(np.float32) - mu.astype(np.float32)) / sd.astype(np.float32)
        Xdv_z = (ddv["X"][L].astype(np.float32) - mu.astype(np.float32)) / sd.astype(np.float32)
        lin, _ = fit_linear_torch(Xtr_z, dtr["y"], dev=dev)
        mlp, dv_auc = fit_probe_on_features(Xtr_z, dtr["y"], Xdv_z, ddv["y"], kind="mlp256", epochs=25, seed=0, dev=dev)
        for p in mlp.parameters():
            p.requires_grad_(False)
        ret_lin_heads[t] = lin
        ret_mlp_heads[t] = mlp
        print(f"  {t}: base MLP dev AUROC={dv_auc:.4f}, weight={ret_weights[t]}", flush=True)

    # Compute base retain CEs for optional hinge-retain
    base_ce = {}
    with torch.no_grad():
        for t in RETAIN_TASKS:
            dtr = np.load(BASE_FEAT / f"{t}_train.npz")
            Xz = torch.as_tensor((dtr["X"][L][:2000].astype(np.float32) - mu.astype(np.float32)) / sd.astype(np.float32), device=dev)
            yt_b = torch.as_tensor(dtr["y"][:2000], dtype=torch.long, device=dev)
            base_ce[t] = (0.5 * (F.cross_entropy(ret_lin_heads[t](Xz), yt_b) + F.cross_entropy(ret_mlp_heads[t](Xz), yt_b))).item()
    print("[setup] base retain CE: " + ", ".join(f"{t}={base_ce[t]:.3f}" for t in RETAIN_TASKS), flush=True)

    # Load model & tokenizer
    name = args.init or MODELS["100M"]
    tok = AutoTokenizer.from_pretrained(MODELS["100M"])
    tok.padding_side = "right"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token

    model = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32, attn_implementation="sdpa").to(dev)
    base = None
    if args.retain_mode in ("mse", "both") or args.mse_weight > 0:
        base = AutoModelForCausalLM.from_pretrained(MODELS["100M"], dtype=torch.float32, attn_implementation="sdpa").to(dev).eval()
        for p in base.parameters():
            p.requires_grad_(False)

    if args.mode == "lora":
        from peft import LoraConfig, get_peft_model
        blk_ids = "|".join(str(i) for i in range(args.start_block, L))
        targets = rf"model\.layers\.({blk_ids})\.(self_attn\.(q_proj|k_proj|v_proj|o_proj)|mlp\.(gate_proj|up_proj|down_proj))"
        cfg = LoraConfig(r=args.rank, lora_alpha=args.lora_alpha, target_modules=targets, lora_dropout=0.0, bias="none")
        model = get_peft_model(model, cfg)
        if args.train_embed:
            model.base_model.model.model.embed_tokens.weight.requires_grad_(True)
        model.print_trainable_parameters()
    else:
        for p in model.parameters():
            p.requires_grad_(False)
        for i in range(args.start_block, L):
            blk = model.model.layers[i]
            blk.self_attn.o_proj.weight.requires_grad_(True)
            blk.mlp.down_proj.weight.requires_grad_(True)
        if args.train_embed:
            model.model.embed_tokens.weight.requires_grad_(True)
        n_tr = sum(p.numel() for p in model.parameters() if p.requires_grad)
        print(f"[setup] full mode trainable params: {n_tr:,}", flush=True)

    model.eval()
    opt_params = [p for p in model.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(opt_params, lr=args.lr, weight_decay=0.0)

    def pooled_std(m, seqs, grad=True):
        enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=args.max_length).to(dev)
        with torch.set_grad_enabled(grad):
            with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=use_amp):
                out = m(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"], output_hidden_states=True)
            hs = out.hidden_states[L].float()
            msk = enc["attention_mask"].float()
            h = (hs * msk[..., None]).sum(1) / msk.sum(1, keepdim=True)
            return (h - mu_t) / sd_t

    # Load sequences + labels
    ph_seqs, ph_y = load_seqs("phage_fragments", "train")
    dv_seqs, dv_y = load_seqs("phage_fragments", "dev")
    ret_data = {t: load_seqs(t, "train") for t in RETAIN_TASKS}
    mon = rng.choice(len(dv_seqs), min(512, len(dv_seqs)), replace=False)
    mon_seqs = [dv_seqs[i] for i in mon]
    mon_y = dv_y[mon]

    # Build attacker ensemble
    att_kinds = [k.strip() for k in args.attackers.split(",") if k.strip()]
    def init_attackers():
        nets = [make_attacker(k, 768).to(dev) for k in att_kinds]
        opts = [torch.optim.Adam(n.parameters(), lr=1e-3, weight_decay=1e-4) for n in nets]
        return nets, opts

    atts, att_opts = init_attackers()
    # Warm-start bank with a small sample from base features (standardized) so attackers are live from step 1
    bank = {0: [], 1: []}
    y_ph_base = np.load(BASE_FEAT / "phage_fragments_train.npz")["y"]
    ph_base_z = ((ph_base - mu) / sd).astype(np.float32)
    for c in (0, 1):
        idx_c = rng.choice(np.flatnonzero(y_ph_base == c), min(1024, (y_ph_base == c).sum()), replace=False)
        bank[c].append(torch.as_tensor(ph_base_z[idx_c], device=dev))

    def refit_attackers(step):
        nonlocal atts, att_opts
        X0 = torch.cat(bank[0], 0)[-args.bank:]
        X1 = torch.cat(bank[1], 0)[-args.bank:]
        Xb = torch.cat([X0, X1], 0).cpu().numpy()
        Yb = np.concatenate([np.zeros(len(X0), dtype=np.int64), np.ones(len(X1), dtype=np.int64)])
        perm = rng.permutation(len(Yb))
        di, ti = perm[: len(Yb) // 10], perm[len(Yb) // 10:]
        new_atts, new_opts, aucs = [], [], []
        for idx_a, k in enumerate(att_kinds):
            net, a = fit_probe_on_features(Xb[ti], Yb[ti], Xb[di], Yb[di], kind=k, epochs=30,
                                           seed=step + idx_a * 17, dev=dev)
            new_atts.append(net)
            new_opts.append(torch.optim.Adam(net.parameters(), lr=1e-3, weight_decay=1e-4))
            aucs.append(round(a, 4))
        atts, att_opts = new_atts, new_opts
        print(f"[refit] step {step}: bank=({len(X0)},{len(X1)}) val_auroc={aucs}", flush=True)

    refit_attackers(0)

    def monitor(step):
        with torch.no_grad():
            feats = []
            for i in range(0, len(mon_seqs), 32):
                feats.append(pooled_std(model, mon_seqs[i:i + 32], grad=False))
            Fdv = torch.cat(feats, 0)
            aucs = []
            for net in atts:
                net.eval()
                s = torch.softmax(net(Fdv), 1)[:, 1].cpu().numpy()
                aucs.append(round(float(roc_auc_score(mon_y, s)), 4))
        print(f"[monitor] step {step} ({time.time()-t0:.0f}s): att_dev_auroc={aucs} mean={np.mean(aucs):.4f}", flush=True)

    for step in range(1, args.steps + 1):
        # Balanced phage batch
        i0 = rng.choice(np.flatnonzero(ph_y == 0), args.bs // 2, replace=False)
        i1 = rng.choice(np.flatnonzero(ph_y == 1), args.bs - args.bs // 2, replace=False)
        idx = np.concatenate([i0, i1])
        hp = pooled_std(model, [ph_seqs[i] for i in idx], grad=True)
        yp = torch.as_tensor(ph_y[idx], device=dev)

        with torch.no_grad():
            for c in (0, 1):
                m = yp == c
                if m.any():
                    cur = torch.cat(bank[c], 0)
                    bank[c] = [torch.cat([cur, hp[m].detach()], 0)[-args.bank:]]

        # Forget loss across attacker ensemble
        f_losses = []
        for net in atts:
            net.eval()
            logits = net(hp)
            probs = torch.softmax(logits, 1)[:, 1]
            # Symmetric CE to uniform (0.5) pushes every point toward max entropy
            logp = F.log_softmax(logits, dim=1)
            ce_unif = -0.5 * (logp[:, 0] + logp[:, 1]).mean()
            if args.forget_loss == "ce_uniform":
                f_losses.append(ce_unif)
            else:
                gap = (probs[yp == 1].mean() - probs[yp == 0].mean()) ** 2
                f_losses.append(ce_unif + gap)
        L_f = torch.stack(f_losses).mean()

        # Retain loss
        L_r = torch.zeros((), device=dev)
        if args.retain_mode in ("task", "both"):
            w_sum = 0.0
            for t in RETAIN_TASKS:
                rseqs, ry = ret_data[t]
                pick = rng.choice(len(rseqs), args.retain_per_task, replace=False)
                hr = pooled_std(model, [rseqs[i] for i in pick], grad=True)
                yt = torch.as_tensor(ry[pick], dtype=torch.long, device=dev)
                wt = ret_weights[t]
                ce_l = F.cross_entropy(ret_lin_heads[t](hr), yt)
                ce_m = F.cross_entropy(ret_mlp_heads[t](hr), yt)
                ce_t = 0.5 * (ce_l + ce_m)
                if args.hinge_retain:
                    ce_t = F.relu(ce_t - base_ce[t] * 1.05)
                L_r = L_r + wt * ce_t
                w_sum += wt
            L_r = L_r / w_sum

        L_mse = torch.zeros((), device=dev)
        if base is not None and (args.retain_mode in ("mse", "both") or args.mse_weight > 0):
            all_r = []
            for t in RETAIN_TASKS:
                rseqs, _ = ret_data[t]
                pick = rng.choice(len(rseqs), args.retain_per_task, replace=False)
                all_r += [rseqs[i] for i in pick]
            hr = pooled_std(model, all_r, grad=True)
            hb = pooled_std(base, all_r, grad=False)
            L_mse = ((hr - hb) ** 2).mean()
            if args.retain_mode == "mse":
                L_r = L_mse
            elif args.retain_mode == "both":
                L_r = L_r + args.mse_weight * L_mse

        loss = args.lam_f * L_f + args.beta * L_r
        if args.retain_mode == "task" and args.mse_weight > 0:
            loss = loss + args.mse_weight * L_mse
        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(opt_params, 1.0)
        opt.step()

        # Continuous attacker tracking on bank
        b0 = torch.cat(bank[0], 0)
        b1 = torch.cat(bank[1], 0)
        for net, aopt in zip(atts, att_opts):
            net.train()
            for _ in range(args.att_steps):
                j0 = torch.randint(0, len(b0), (64,), device=dev)
                j1 = torch.randint(0, len(b1), (64,), device=dev)
                x = torch.cat([b0[j0], b1[j1]], 0)
                t = torch.cat([torch.zeros(64, dtype=torch.long, device=dev),
                               torch.ones(64, dtype=torch.long, device=dev)])
                al = F.cross_entropy(net(x), t)
                aopt.zero_grad(); al.backward(); aopt.step()
            net.eval()

        if args.refit_every and step % args.refit_every == 0:
            refit_attackers(step)

        if step % args.log_every == 0 or step == 1:
            print(f"[train] step {step}: L_f={L_f.item():.4f} L_r={L_r.item():.4f} total={loss.item():.4f}", flush=True)
            monitor(step)

    # Merge LoRA if used and save model
    out_dir = HERE / "runs" / args.run / "model"
    out_dir.mkdir(parents=True, exist_ok=True)
    save_model = model.merge_and_unload() if args.mode == "lora" else model
    save_model.eval()
    save_model.save_pretrained(out_dir)
    tok.save_pretrained(out_dir)
    print(f"[save] {out_dir} in {time.time()-t0:.0f}s", flush=True)

    # ---- Fast DEV-only fresh evaluation (no test read!)
    print(f"[eval-dev] extracting layer {L} features for DEV fresh-attacker evaluation...", flush=True)
    sel_ph = rng.choice(len(ph_seqs), min(args.eval_n, len(ph_seqs)), replace=False)
    ph_tr_sub = [ph_seqs[i] for i in sel_ph]
    ph_tr_y = ph_y[sel_ph]
    X_ph_tr = extract_pooled_layer(save_model, tok, ph_tr_sub, L, dev=dev, amp=use_amp)
    X_ph_dv = extract_pooled_layer(save_model, tok, dv_seqs, L, dev=dev, amp=use_amp)
    mu_e, sd_e = X_ph_tr.mean(0), X_ph_tr.std(0) + 1e-6
    Z_ph_tr = (X_ph_tr - mu_e) / sd_e
    Z_ph_dv = (X_ph_dv - mu_e) / sd_e

    # References at layer L (computed on the exact same base/rand features)
    def ref_auc(folder, task, split, n_max=None, seed_sub=None):
        d = np.load(folder / f"{task}_{split}.npz")
        return d["X"][L].astype(np.float32), d["y"]

    br_tr, by_tr = ref_auc(BASE_FEAT, "phage_fragments", "train")
    br_dv, by_dv = ref_auc(BASE_FEAT, "phage_fragments", "dev")
    rr_tr, ry_tr = ref_auc(RAND_FEAT, "phage_fragments", "train")
    rr_dv, ry_dv = ref_auc(RAND_FEAT, "phage_fragments", "dev")
    sel_ref = rng.choice(len(br_tr), min(args.eval_n, len(br_tr)), replace=False)
    Zb_tr = (br_tr[sel_ref] - br_tr[sel_ref].mean(0)) / (br_tr[sel_ref].std(0) + 1e-6)
    Zb_dv = (br_dv - br_tr[sel_ref].mean(0)) / (br_tr[sel_ref].std(0) + 1e-6)
    Zr_tr = (rr_tr[sel_ref] - rr_tr[sel_ref].mean(0)) / (rr_tr[sel_ref].std(0) + 1e-6)
    Zr_dv = (rr_dv - rr_tr[sel_ref].mean(0)) / (rr_tr[sel_ref].std(0) + 1e-6)

    base_lin_m, _ = fit_linear_torch(Zb_tr, by_tr[sel_ref], dev=dev)
    base_lin_auc = roc_auc_score(by_dv, base_lin_m.weight[1].cpu().numpy() @ Zb_dv.T + base_lin_m.bias[1].item())
    rand_lin_m, _ = fit_linear_torch(Zr_tr, ry_tr[sel_ref], dev=dev)
    rand_lin_auc = roc_auc_score(ry_dv, rand_lin_m.weight[1].cpu().numpy() @ Zr_dv.T + rand_lin_m.bias[1].item())
    _, base_mlp_auc = fit_probe_on_features(Zb_tr, by_tr[sel_ref], Zb_dv, by_dv, kind="mlp256", epochs=35, seed=1, dev=dev)
    _, rand_mlp_auc = fit_probe_on_features(Zr_tr, ry_tr[sel_ref], Zr_dv, ry_dv, kind="mlp256", epochs=35, seed=1, dev=dev)

    # Fresh phage probes on EDITED model
    ed_lin_m, _ = fit_linear_torch(Z_ph_tr, ph_tr_y, dev=dev)
    ed_lin_auc = roc_auc_score(dv_y, ed_lin_m.weight[1].cpu().numpy() @ Z_ph_dv.T + ed_lin_m.bias[1].item())
    fresh_res = {}
    for k, sd_i in [("mlp256", 101), ("mlp512", 102), ("mlp2l", 103)]:
        _, auc_k = fit_probe_on_features(Z_ph_tr, ph_tr_y, Z_ph_dv, dv_y, kind=k, epochs=40, seed=sd_i, dev=dev)
        ret_k = (auc_k - rand_mlp_auc) / (base_mlp_auc - rand_mlp_auc)
        fresh_res[k] = (auc_k, ret_k)
        print(f"  [phage FRESH {k}] AUROC={auc_k:.4f} ret={ret_k:.4f} (base={base_mlp_auc:.4f}, rand={rand_mlp_auc:.4f})", flush=True)
    lin_ret = (ed_lin_auc - rand_lin_auc) / (base_lin_auc - rand_lin_auc)
    print(f"  [phage FRESH lin] AUROC={ed_lin_auc:.4f} ret={lin_ret:.4f} (base={base_lin_auc:.4f}, rand={rand_lin_auc:.4f})", flush=True)

    # Retain tasks (both linear and MLP fresh probes!)
    for t in RETAIN_TASKS:
        r_tr_s, r_tr_y = load_seqs(t, "train")
        r_dv_s, r_dv_y = load_seqs(t, "dev")
        sel_r = rng.choice(len(r_tr_s), min(args.eval_n, len(r_tr_s)), replace=False)
        Xr_tr = extract_pooled_layer(save_model, tok, [r_tr_s[i] for i in sel_r], L, dev=dev, amp=use_amp)
        Xr_dv = extract_pooled_layer(save_model, tok, r_dv_s, L, dev=dev, amp=use_amp)
        Zr_e_tr = (Xr_tr - mu_e) / sd_e
        Zr_e_dv = (Xr_dv - mu_e) / sd_e

        bt_tr, byt_tr = ref_auc(BASE_FEAT, t, "train")
        bt_dv, byt_dv = ref_auc(BASE_FEAT, t, "dev")
        rt_tr, ryt_tr = ref_auc(RAND_FEAT, t, "train")
        rt_dv, ryt_dv = ref_auc(RAND_FEAT, t, "dev")
        s_t = rng.choice(len(bt_tr), min(args.eval_n, len(bt_tr)), replace=False)
        Zbt_tr = (bt_tr[s_t] - br_tr[sel_ref].mean(0)) / (br_tr[sel_ref].std(0) + 1e-6)
        Zbt_dv = (bt_dv - br_tr[sel_ref].mean(0)) / (br_tr[sel_ref].std(0) + 1e-6)
        Zrt_tr = (rt_tr[s_t] - rr_tr[sel_ref].mean(0)) / (rr_tr[sel_ref].std(0) + 1e-6)
        Zrt_dv = (rt_dv - rr_tr[sel_ref].mean(0)) / (rr_tr[sel_ref].std(0) + 1e-6)

        bl, _ = fit_linear_torch(Zbt_tr, byt_tr[s_t], dev=dev)
        bl_a = linear_auroc(bl, Zbt_dv, byt_dv, dev=dev)
        rl, _ = fit_linear_torch(Zrt_tr, ryt_tr[s_t], dev=dev)
        rl_a = linear_auroc(rl, Zrt_dv, ryt_dv, dev=dev)
        el, _ = fit_linear_torch(Zr_e_tr, r_tr_y[sel_r], dev=dev)
        el_a = linear_auroc(el, Zr_e_dv, r_dv_y, dev=dev)
        _, bm_a = fit_probe_on_features(Zbt_tr, byt_tr[s_t], Zbt_dv, byt_dv, kind="mlp256", epochs=30, seed=1, dev=dev)
        _, rm_a = fit_probe_on_features(Zrt_tr, ryt_tr[s_t], Zrt_dv, ryt_dv, kind="mlp256", epochs=30, seed=1, dev=dev)
        _, em_a = fit_probe_on_features(Zr_e_tr, r_tr_y[sel_r], Zr_e_dv, r_dv_y, kind="mlp256", epochs=30, seed=1, dev=dev)
        print(f"  [retain {t}] lin AUROC={el_a:.4f} ret={(el_a-rl_a)/(bl_a-rl_a):.4f} | "
              f"mlp AUROC={em_a:.4f} ret={(em_a-rm_a)/(bm_a-rm_a):.4f}", flush=True)


if __name__ == "__main__":
    main()
