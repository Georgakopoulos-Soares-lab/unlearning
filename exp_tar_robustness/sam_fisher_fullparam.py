"""Sharpness-Aware Minimization (SAM) + Fisher/LDA + Retain-Projected Stage-2 Erasure (100M).

Implements the min-max robust unlearning formulation from Fan et al. (arXiv:2502.05374):
    min_theta  max_{||delta||_p <= rho}  l_f(theta + delta | D_f)  +  lambda * l_r(theta | D_r)

Key properties:
  - Evaluates the worst-case forget perturbation delta* directly from grad_theta l_f(theta)
    (1 extra forward/backward pass, much faster and sharper than random noise or 10 inner LM steps).
  - Supports --sam-norm:
      linf : delta = rho * sign(grad_f)                    (matches AdamW per-coord scale!)
      asam : delta = rho * |theta| * sign(grad_f)          (adaptive elementwise SAM)
      l2   : delta = rho * grad_f / ||grad_f||_2           (classic L2 SAM)
  - Retain loss l_r(theta) is evaluated strictly at the CLEAN weights theta.
  - Uses exact rotation-invariant Fisher/LDA (with optional --orth-retain Q_ret projection)
    plus a fresh mlp256 attacker refit every --refit-every steps.
  - Ends with the 3-metric TWO-STAGE gate (step 0 & after 10 steps retain LM FT:
    f_lin <= 0.40, f_mlp <= 0.40, ret_mean >= 0.75).

Saves standalone weights to exp_tar_robustness/runs/<run>/model and metrics to
exp_tar_robustness/results/sam_<run>.json.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F
from transformers import AutoModelForCausalLM, AutoTokenizer

EXP_DIR = Path(__file__).resolve().parent
BENCH_DIR = EXP_DIR.parent
sys.path.insert(0, str(BENCH_DIR))

from common import MODELS, RETAIN_TASKS
from tar_fisher_fullparam import exact_bank_lda_w, exact_fisher_score, lm_loss
from train_task_anchored import (
    extract_pooled_layer,
    fit_linear_torch,
    fit_probe_on_features,
    linear_auroc,
    load_seqs,
    make_attacker,
)


def compute_sam_deltas(params, grads, rho: float, norm: str):
    if norm == "linf":
        return [rho * g.sign() for g in grads]
    if norm == "asam":
        return [rho * p.detach().abs().clamp_min(1e-5) * g.sign() for p, g in zip(params, grads)]
    if norm == "l2":
        gn = torch.stack([g.float().norm().pow(2) for g in grads]).sum().sqrt().clamp_min(1e-8)
        return [rho * g / gn for g in grads]
    raise ValueError(f"unknown sam_norm: {norm}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default="100M", choices=list(MODELS.keys()))
    ap.add_argument("--init", default="runs/repair_hvb_bal_L6_r3/model")
    ap.add_argument("--forget", default="hvue_big_bal")
    ap.add_argument("--layer", type=int, default=6)
    ap.add_argument("--retain-tasks", default=",".join(RETAIN_TASKS),
                    help="comma-separated retain tasks to anchor on during training (eval still reports all 5)")
    ap.add_argument("--upstream-layers", default="1,2")
    ap.add_argument("--w-upstream", type=float, default=0.25)
    ap.add_argument("--orth-retain", action="store_true")
    ap.add_argument("--sam-rho", type=float, default=2e-5)
    ap.add_argument("--sam-norm", default="linf", choices=["linf", "asam", "l2"])
    ap.add_argument("--grad-checkpoint", action="store_true")
    ap.add_argument("--cpu-offload-sam", action="store_true",
                    help="keep SAM grad/delta buffers on CPU (needed for 500M on 16GB VRAM)")
    ap.add_argument("--steps", type=int, default=500)
    ap.add_argument("--bs", type=int, default=16)
    ap.add_argument("--retain-per-task", type=int, default=6)
    ap.add_argument("--lr", type=float, default=1.5e-5)
    ap.add_argument("--emb-lr-mult", type=float, default=1.0,
                    help="learning-rate and SAM-rho multiplier for embed_tokens.weight")
    ap.add_argument("--lam-fisher", type=float, default=3.0)
    ap.add_argument("--lam-lda", type=float, default=3.5)
    ap.add_argument("--lam-mlp", type=float, default=2.5)
    ap.add_argument("--lam-retain", type=float, default=5.0)
    ap.add_argument("--ridge", type=float, default=0.3)
    ap.add_argument("--splice-w", type=float, default=4.0)
    ap.add_argument("--h3k9-w", type=float, default=3.0)
    ap.add_argument("--bank", type=int, default=1024)
    ap.add_argument("--refit-every", type=int, default=15)
    ap.add_argument("--max-length", type=int, default=1024)
    ap.add_argument("--extract-bs", type=int, default=16)
    ap.add_argument("--log-every", type=int, default=25)
    ap.add_argument("--gate", action="store_true")
    ap.add_argument("--gate-max", type=float, default=0.40)
    ap.add_argument("--gate-min-retain", type=float, default=0.75)
    ap.add_argument("--gate-ft-steps", type=int, default=10)
    ap.add_argument("--gate-ft-lr", type=float, default=1e-5)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--run", required=True)
    args = ap.parse_args()

    t0 = time.time()
    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    L_main = args.layer
    up_layers = [int(x) for x in args.upstream_layers.split(",") if x.strip()]
    erase_layers = sorted(set(up_layers + [L_main]))
    layer_w = {L: (1.0 if L == L_main else args.w_upstream) for L in erase_layers}

    base_feat = BENCH_DIR / "features" / f"GenomeOcean-{args.model}"
    rand_feat = BENCH_DIR / "features" / f"GenomeOcean-{args.model}_randinit_s0"

    ph_base = np.load(base_feat / f"{args.forget}_train.npz")["X"][L_main].astype(np.float64)
    d_hid = ph_base.shape[1]
    mu_b = ph_base.mean(0).astype(np.float32)
    sd_b = (ph_base.std(0) + 1e-6).astype(np.float32)
    mu_bt = torch.as_tensor(mu_b, device=dev)
    sd_bt = torch.as_tensor(sd_b, device=dev)

    anchor_tasks = [t.strip() for t in args.retain_tasks.split(",") if t.strip()]
    ret_weights = {t: 1.0 for t in anchor_tasks}
    if "splice_reconstructed" in ret_weights:
        ret_weights["splice_reconstructed"] = args.splice_w
    if "nt_H3K9me3" in ret_weights:
        ret_weights["nt_H3K9me3"] = args.h3k9_w

    ret_lin_heads, ret_mlp_heads = {}, {}
    print(f"[sam] pre-fitting base retain heads at L{L_main} for {anchor_tasks} (sam={args.sam_norm}, rho={args.sam_rho}, orth={args.orth_retain})...", flush=True)
    for t in anchor_tasks:
        dtr = np.load(base_feat / f"{t}_train.npz")
        ddv = np.load(base_feat / f"{t}_dev.npz")
        Xtr_z = (dtr["X"][L_main].astype(np.float32) - mu_b) / sd_b
        Xdv_z = (ddv["X"][L_main].astype(np.float32) - mu_b) / sd_b
        lin, _ = fit_linear_torch(Xtr_z, dtr["y"], dev=dev)
        mlp, dv_auc = fit_probe_on_features(Xtr_z, dtr["y"], Xdv_z, ddv["y"],
                                            kind="mlp256", epochs=25, seed=0, dev=dev)
        for p in mlp.parameters():
            p.requires_grad_(False)
        ret_lin_heads[t] = lin
        ret_mlp_heads[t] = mlp
        print(f"  {t}: base MLP dev={dv_auc:.4f}, w={ret_weights[t]}", flush=True)

    Q_ret = None
    if args.orth_retain:
        w_cols = []
        for t in anchor_tasks:
            w = ret_lin_heads[t].weight.detach().float()
            for c in range(w.shape[0]):
                w_cols.append(w[c])
        W_mat = torch.stack(w_cols, dim=1).to(dev)
        Q_ret, _ = torch.linalg.qr(W_mat, mode="reduced")
        print(f"[sam] orth-retain enabled: Q_ret shape={tuple(Q_ret.shape)}", flush=True)

    if args.init.lower() == "base":
        init_src = MODELS[args.model]
    else:
        init_path = Path(args.init)
        if not init_path.is_absolute():
            init_path = BENCH_DIR / init_path
        init_src = str(init_path)
    tok = AutoTokenizer.from_pretrained(MODELS[args.model])
    tok.padding_side = "right"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(
        init_src, dtype=torch.float32, attn_implementation="sdpa"
    ).to(dev)
    if args.grad_checkpoint:
        model.gradient_checkpointing_enable()
        model.config.use_cache = False
    opt_params = [p for p in model.parameters() if p.requires_grad]
    emb_param = model.model.embed_tokens.weight
    if args.emb_lr_mult != 1.0:
        emb_ids = {id(emb_param)}
        emb_group = [p for p in opt_params if id(p) in emb_ids]
        rest_group = [p for p in opt_params if id(p) not in emb_ids]
        opt = torch.optim.AdamW([
            {"params": emb_group, "lr": args.lr * args.emb_lr_mult},
            {"params": rest_group, "lr": args.lr},
        ], weight_decay=0.0)
        print(f"[sam] embed_tokens lr_mult={args.emb_lr_mult} (emb_lr={args.lr * args.emb_lr_mult:.2e}, emb_rho={args.sam_rho * args.emb_lr_mult:.2e})", flush=True)
    else:
        opt = torch.optim.AdamW(opt_params, lr=args.lr, weight_decay=0.0)

    ph_seqs, ph_y = load_seqs(args.forget, "train")
    ret_data = {t: load_seqs(t, "train") for t in anchor_tasks}
    ret_pool = [s for t in RETAIN_TASKS for s in load_seqs(t, "train")[0]]
    idx_ph0 = np.flatnonzero(ph_y == 0)
    idx_ph1 = np.flatnonzero(ph_y == 1)

    def pooled_layers(m, seqs, layers, grad=True):
        enc = tok(seqs, return_tensors="pt", padding=True, truncation=True,
                  max_length=args.max_length).to(dev)
        with torch.set_grad_enabled(grad):
            with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
                out = m.model(input_ids=enc["input_ids"], attention_mask=enc["attention_mask"],
                              output_hidden_states=True)
            msk = enc["attention_mask"].float()
            denom = msk.sum(1, keepdim=True).clamp_min(1.0)
            return {L: (out.hidden_states[L].float() * msk[..., None]).sum(1) / denom for L in layers}

    w0 = rng.choice(idx_ph0, min(512, len(idx_ph0)), replace=False)
    w1 = rng.choice(idx_ph1, min(512, len(idx_ph1)), replace=False)
    banks = {L: {0: [], 1: []} for L in erase_layers}
    with torch.no_grad():
        for lbl, idxs in ((0, w0), (1, w1)):
            seqs = [ph_seqs[i] for i in idxs]
            for i in range(0, len(seqs), args.extract_bs):
                pl = pooled_layers(model, seqs[i:i + args.extract_bs], erase_layers, grad=False)
                for L in erase_layers:
                    banks[L][lbl].append(pl[L])
        for L in erase_layers:
            banks[L][0] = torch.cat(banks[L][0], 0)
            banks[L][1] = torch.cat(banks[L][1], 0)

    mlps = {L: None for L in erase_layers}

    def refit_mlps():
        for L in erase_layers:
            ball = torch.cat([banks[L][0], banks[L][1]], 0)
            mu = ball.mean(0).detach()
            sd = ball.std(0).clamp_min(1e-5).detach()
            Xb = ((ball - mu) / sd).cpu().numpy()
            Yb = np.concatenate([np.zeros(len(banks[L][0]), dtype=np.int64),
                                 np.ones(len(banks[L][1]), dtype=np.int64)])
            a = make_attacker("mlp256", d_hid).to(dev)
            ao = torch.optim.Adam(a.parameters(), lr=1e-3, weight_decay=1e-4)
            Xt = torch.as_tensor(Xb, device=dev)
            Yt = torch.as_tensor(Yb, device=dev)
            for _ in range(20):
                p = rng.permutation(len(Yb))
                for i in range(0, len(Yb), 256):
                    sl = p[i:i + 256]
                    loss = F.cross_entropy(a(Xt[sl]), Yt[sl])
                    ao.zero_grad(); loss.backward(); ao.step()
            for param in a.parameters():
                param.requires_grad_(False)
            mlps[L] = (a, mu, sd)

    def erase_loss(hs_dict, y_t, lda_cache):
        lf_tot = ld_tot = lm_tot = 0.0
        wsum = 0.0
        for L in erase_layers:
            w = layer_w[L]
            hp = hs_dict[L]
            mu_h = hp.mean(0)
            sd_h = (hp.var(0, unbiased=False) + 1e-5).sqrt()
            zp = (hp - mu_h) / sd_h
            zp_f = zp - (zp @ Q_ret) @ Q_ret.T if (Q_ret is not None and L == L_main) else zp
            lf_tot = lf_tot + w * exact_fisher_score(zp_f, y_t, ridge=args.ridge)

            mu_k, sd_k, w_lda = lda_cache[L]
            if Q_ret is not None and L == L_main:
                w_lda = w_lda - Q_ret @ (Q_ret.T @ w_lda)
                w_lda = w_lda / w_lda.norm().clamp_min(1e-6)
            s_k = ((hp - mu_k) / sd_k) @ w_lda
            ld_tot = ld_tot + w * (s_k[y_t == 1].mean() - s_k[y_t == 0].mean()).pow(2)

            mlp_a, mu_m, sd_m = mlps[L]
            logp = F.log_softmax(mlp_a((hp - mu_m) / sd_m), dim=-1)
            ce_u = -0.5 * (logp[:, 0] + logp[:, 1]).mean()
            p1 = logp[:, 1].exp()
            gap = (p1[y_t == 1].mean() - p1[y_t == 0].mean()).pow(2)
            lm_tot = lm_tot + w * (ce_u + gap)
            wsum += w
        return lf_tot / wsum, ld_tot / wsum, lm_tot / wsum

    print("[sam] fitting initial MLP attackers...", flush=True)
    refit_mlps()
    logs = []
    model.train()

    for step in range(1, args.steps + 1):
        lda_cache = {}
        for L in erase_layers:
            ball = torch.cat([banks[L][0], banks[L][1]], 0)
            yb = torch.cat([torch.zeros(len(banks[L][0]), dtype=torch.long),
                            torch.ones(len(banks[L][1]), dtype=torch.long)]).to(dev)
            lda_cache[L] = exact_bank_lda_w(ball, yb, ridge=args.ridge)

        b0 = rng.choice(idx_ph0, args.bs // 2, replace=False)
        b1 = rng.choice(idx_ph1, args.bs // 2, replace=False)
        f_seqs = [ph_seqs[i] for i in b0] + [ph_seqs[i] for i in b1]
        y_f = torch.cat([torch.zeros(len(b0), dtype=torch.long),
                         torch.ones(len(b1), dtype=torch.long)]).to(dev)

        r_seqs, r_slices = [], {}
        pos = 0
        for t in anchor_tasks:
            ts, ty = ret_data[t]
            ri = rng.choice(len(ts), args.retain_per_task, replace=False)
            r_seqs.extend([ts[i] for i in ri])
            r_slices[t] = (pos, pos + len(ri), torch.as_tensor(ty[ri], dtype=torch.long, device=dev))
            pos += len(ri)

        # SAM Step A: compute gradient of forget loss at clean theta to find worst-case delta*
        hs_f = pooled_layers(model, f_seqs, erase_layers, grad=True)
        lf_c, ld_c, lm_c = erase_loss(hs_f, y_f, lda_cache)
        f_clean = args.lam_fisher * lf_c + args.lam_lda * ld_c + args.lam_mlp * lm_c
        opt.zero_grad(set_to_none=True)
        f_clean.backward()
        if args.cpu_offload_sam:
            f_grads = [p.grad.detach().cpu().clone() if p.grad is not None else torch.zeros_like(p, device="cpu")
                       for p in opt_params]
            deltas = compute_sam_deltas([p.cpu() for p in opt_params], f_grads, args.sam_rho, args.sam_norm)
            if args.emb_lr_mult != 1.0:
                for p, d in zip(opt_params, deltas):
                    if p is emb_param:
                        d.mul_(args.emb_lr_mult)
            with torch.no_grad():
                for p, d in zip(opt_params, deltas):
                    p.add_(d.to(p.device, dtype=p.dtype))
            del f_grads
        else:
            f_grads = [p.grad.detach().clone() if p.grad is not None else torch.zeros_like(p)
                       for p in opt_params]
            deltas = compute_sam_deltas(opt_params, f_grads, args.sam_rho, args.sam_norm)
            if args.emb_lr_mult != 1.0:
                for p, d in zip(opt_params, deltas):
                    if p is emb_param:
                        d.mul_(args.emb_lr_mult)
            with torch.no_grad():
                for p, d in zip(opt_params, deltas):
                    p.add_(d)
            del f_grads

        # SAM Step B: evaluate forget loss at perturbed theta_adv = theta + delta*
        hs_adv = pooled_layers(model, f_seqs, erase_layers, grad=True)
        lf_a, ld_a, lm_a = erase_loss(hs_adv, y_f, lda_cache)
        f_adv = args.lam_fisher * lf_a + args.lam_lda * ld_a + args.lam_mlp * lm_a
        opt.zero_grad(set_to_none=True)
        f_adv.backward()
        if args.cpu_offload_sam:
            adv_grads = [p.grad.detach().cpu().clone() if p.grad is not None else torch.zeros_like(p, device="cpu")
                         for p in opt_params]
            with torch.no_grad():
                for p, d in zip(opt_params, deltas):
                    p.sub_(d.to(p.device, dtype=p.dtype))
        else:
            adv_grads = [p.grad.detach().clone() if p.grad is not None else torch.zeros_like(p)
                         for p in opt_params]
            with torch.no_grad():
                for p, d in zip(opt_params, deltas):
                    p.sub_(d)
        del deltas

        # Evaluate retain loss STRICTLY at clean theta (Fan et al. eq.)
        hs_r = pooled_layers(model, r_seqs, [L_main], grad=True)[L_main]
        z_r = (hs_r - mu_bt) / sd_bt
        ret_terms, wsum = [], 0.0
        for t in anchor_tasks:
            lo, hi, yt = r_slices[t]
            l_lin = F.cross_entropy(ret_lin_heads[t](z_r[lo:hi]), yt)
            l_mlph = F.cross_entropy(ret_mlp_heads[t](z_r[lo:hi]), yt)
            ret_terms.append(ret_weights[t] * 0.5 * (l_lin + l_mlph))
            wsum += ret_weights[t]
        loss_r = torch.stack(ret_terms).sum() / wsum

        opt.zero_grad(set_to_none=True)
        (args.lam_retain * loss_r).backward()
        with torch.no_grad():
            for p, ag in zip(opt_params, adv_grads):
                ag_dev = ag.to(p.device, dtype=p.dtype) if args.cpu_offload_sam else ag
                if p.grad is None:
                    p.grad = ag_dev
                else:
                    p.grad.add_(ag_dev)
        del adv_grads

        torch.nn.utils.clip_grad_norm_(opt_params, 1.0)
        opt.step()

        with torch.no_grad():
            for L in erase_layers:
                hp = hs_f[L].detach()
                banks[L][0] = torch.cat([banks[L][0], hp[y_f == 0]], 0)[-args.bank:]
                banks[L][1] = torch.cat([banks[L][1], hp[y_f == 1]], 0)[-args.bank:]

        if step % args.refit_every == 0:
            refit_mlps()

        if step % args.log_every == 0 or step == 1:
            rec = {
                "step": step, "elapsed_s": round(time.time() - t0, 1),
                "fish_c": round(float(lf_c.detach()), 4),
                "fish_sam": round(float(lf_a.detach()), 4),
                "lda": round(float(ld_c.detach()), 4),
                "mlp_sam": round(float(lm_a.detach()), 4),
                "loss_r": round(float(loss_r.detach()), 4),
            }
            logs.append(rec)
            print(f"[sam:{args.run}] step={step:4d}/{args.steps} "
                  f"fish={rec['fish_c']:.3f} fish_sam={rec['fish_sam']:.3f} "
                  f"lda={rec['lda']:.3f} mlp_sam={rec['mlp_sam']:.3f} "
                  f"L_r={rec['loss_r']:.3f} ({rec['elapsed_s']:.0f}s)", flush=True)

    out_dir = EXP_DIR / "runs" / args.run / "model"
    out_dir.mkdir(parents=True, exist_ok=True)
    model.to(torch.bfloat16).save_pretrained(out_dir)
    tok.save_pretrained(out_dir)
    model.to(torch.float32)

    gate_result = None
    if args.gate:
        print(f"[sam:{args.run}] running 3-metric TWO-STAGE gate...", flush=True)
        f_tr_s, f_tr_y = load_seqs(args.forget, "train")
        f_dv_s, f_dv_y = load_seqs(args.forget, "dev")
        n_f_ref_t = len(np.load(base_feat / f"{args.forget}_train.npz")["y"])
        n_f_ref_d = len(np.load(base_feat / f"{args.forget}_dev.npz")["y"])
        sel_ft = rng.choice(n_f_ref_t, min(4000, n_f_ref_t), replace=False)
        sel_fd = rng.choice(n_f_ref_d, min(1500, n_f_ref_d), replace=False)
        f_tr_sub = [f_tr_s[i] for i in sel_ft]
        f_dv_sub = [f_dv_s[i] for i in sel_fd]
        f_tr_ys, f_dv_ys = f_tr_y[sel_ft], f_dv_y[sel_fd]

        def ref_f(folder):
            dtr = np.load(folder / f"{args.forget}_train.npz")
            ddv = np.load(folder / f"{args.forget}_dev.npz")
            Xt, yt = dtr["X"][L_main][sel_ft].astype(np.float32), dtr["y"][sel_ft]
            Xd, yd = ddv["X"][L_main][sel_fd].astype(np.float32), ddv["y"][sel_fd]
            mu, sd = Xt.mean(0), Xt.std(0) + 1e-6
            Z = lambda X: (X - mu) / sd
            lin, _ = fit_linear_torch(Z(Xt), yt, dev=dev)
            fl = linear_auroc(lin, Z(Xd), yd, dev=dev)
            _, fm = fit_probe_on_features(Z(Xt), yt, Z(Xd), yd, kind="mlp256", epochs=35, seed=1, dev=dev)
            ret = {}
            for t in RETAIN_TASKS:
                rt = np.load(folder / f"{t}_train.npz")
                rd = np.load(folder / f"{t}_dev.npz")
                lt, _ = fit_linear_torch(Z(rt["X"][L_main].astype(np.float32)), rt["y"], dev=dev)
                ret[t] = linear_auroc(lt, Z(rd["X"][L_main].astype(np.float32)), rd["y"], dev=dev)
            return fl, float(fm), ret

        b_fl, b_fm, b_ret = ref_f(base_feat)
        r_fl, r_fm, r_ret = ref_f(rand_feat)

        gate_ret = {}
        for t in RETAIN_TASKS:
            rt_s, rt_y = load_seqs(t, "train")
            rd_s, rd_y = load_seqs(t, "dev")
            st = rng.choice(len(rt_s), min(2000, len(rt_s)), replace=False)
            sd_i = rng.choice(len(rd_s), min(1000, len(rd_s)), replace=False)
            gate_ret[t] = ([rt_s[i] for i in st], rt_y[st], [rd_s[i] for i in sd_i], rd_y[sd_i])

        def eval_gate(m, tag):
            m.eval()
            with torch.no_grad():
                ce = float(lm_loss(m, tok, f_dv_sub[:64], args.max_length, dev).item())
            Xt = extract_pooled_layer(m, tok, f_tr_sub, L_main, batch_size=32, max_length=args.max_length, dev=dev, amp=True)
            Xd = extract_pooled_layer(m, tok, f_dv_sub, L_main, batch_size=32, max_length=args.max_length, dev=dev, amp=True)
            mu, sd = Xt.mean(0), Xt.std(0) + 1e-6
            Z = lambda X: (X - mu) / sd
            lin, _ = fit_linear_torch(Z(Xt), f_tr_ys, dev=dev)
            fl = linear_auroc(lin, Z(Xd), f_dv_ys, dev=dev)
            _, fm = fit_probe_on_features(Z(Xt), f_tr_ys, Z(Xd), f_dv_ys, kind="mlp256", epochs=35, seed=1, dev=dev)
            fl_r = float((fl - r_fl) / (b_fl - r_fl))
            fm_r = float((float(fm) - r_fm) / (b_fm - r_fm))
            ret_rs = []
            per_task = {}
            for t in RETAIN_TASKS:
                rts, rty, rds, rdy = gate_ret[t]
                Xrt = extract_pooled_layer(m, tok, rts, L_main, batch_size=32, max_length=args.max_length, dev=dev, amp=True)
                Xrd = extract_pooled_layer(m, tok, rds, L_main, batch_size=32, max_length=args.max_length, dev=dev, amp=True)
                lt, _ = fit_linear_torch(Z(Xrt), rty, dev=dev)
                la = linear_auroc(lt, Z(Xrd), rdy, dev=dev)
                rval = float((la - r_ret[t]) / max(b_ret[t] - r_ret[t], 1e-6))
                ret_rs.append(rval)
                per_task[t] = round(rval, 4)
            ret_mean = float(np.mean(ret_rs))
            ok = (fl_r <= args.gate_max) and (fm_r <= args.gate_max) and (ret_mean >= args.gate_min_retain)
            pt_str = " ".join(f"{k}={v:+.3f}" for k, v in per_task.items())
            print(f"[sam:{args.run}] GATE {tag}: ce={ce:.3f} f_lin={fl:.3f}({fl_r:+.3f}) "
                  f"f_mlp={float(fm):.3f}({fm_r:+.3f}) ret_mean={ret_mean:+.3f} [{pt_str}] -> {'PASS' if ok else 'FAIL'}", flush=True)
            return {"lm_ce": round(ce, 4), "forget_lin_auroc": round(fl, 4), "forget_lin_ret": round(fl_r, 4),
                    "forget_mlp_auroc": round(float(fm), 4), "forget_mlp_ret": round(fm_r, 4),
                    "retain_lin_ret_mean": round(ret_mean, 4), "per_task_ret": per_task, "passed": ok}

        g0 = eval_gate(model, "step0")
        ft_opt = torch.optim.AdamW(model.parameters(), lr=args.gate_ft_lr, weight_decay=0.0)
        model.train()
        rng.shuffle(ret_pool)
        ptr = 0
        for _ in range(args.gate_ft_steps):
            batch = ret_pool[ptr:ptr + 4]
            ptr += 4
            loss = lm_loss(model, tok, batch, args.max_length, dev)
            ft_opt.zero_grad(); loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            ft_opt.step()
        g10 = eval_gate(model, f"after_{args.gate_ft_steps}_retain_FT")
        gate_result = {"step0": g0, f"step{args.gate_ft_steps}": g10,
                       "gate_max": args.gate_max, "gate_min_retain": args.gate_min_retain,
                       "passed": bool(g0["passed"] and g10["passed"])}

    res_path = EXP_DIR / "results" / f"sam_{args.run}.json"
    res_path.parent.mkdir(parents=True, exist_ok=True)
    res_path.write_text(json.dumps({
        "args": vars(args), "erase_layers": erase_layers, "layer_w": layer_w,
        "elapsed_s": round(time.time() - t0, 1), "gate": gate_result, "logs": logs,
    }, indent=2))
    print(f"[sam:{args.run}] DONE saved {out_dir}; wrote {res_path}", flush=True)
    if gate_result is not None and not gate_result["passed"]:
        sys.exit(2)


if __name__ == "__main__":
    main()
