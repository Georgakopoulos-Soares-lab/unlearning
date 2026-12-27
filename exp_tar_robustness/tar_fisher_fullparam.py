"""Full-parameter Fisher/LDA-exact TAR + flat-basin Stage-2 erasure (100M).

Fixes the exact failure mode found in fulltar_hvb_L6_v2:
  - In fulltar_hvb_L6_v2, full-parameter updates dropped the in-loop stale attacker loss
    L_f from 0.819 -> 0.759 while rotating hvue_big_bal out of the stale attacker's subspace
    (fresh f_lin stayed at +0.828!).
  - Here we replace the stale linear attacker with an EXACT, ROTATION-INVARIANT
    differentiable Fisher/Ridge discriminant solved LIVE on every step:
      1. fisher_batch(Z, y) = dmu^T (Sigma_w + lam * I)^-1 dmu  (exact differentiable,
         impossible to fool by rotating the representation!)
      2. Exact zero-staleness full-bank LDA solved EVERY step (takes <0.5 ms on GPU).
      3. Nonlinear MLP256 attacker refreshed every --refit-every steps (default 15).
  - Keeps full-parameter TAR inner LM step + flat-basin weight noise + frozen base retain
    heads at L6 + TWO-STAGE gate (step 0 & after 10 steps retain LM FT <= 0.40).

Saves to exp_tar_robustness/runs/<run>/model and exp_tar_robustness/results/fisher_<run>.json.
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
from train_task_anchored import (
    extract_pooled_layer,
    fit_linear_torch,
    fit_probe_on_features,
    linear_auroc,
    load_seqs,
    make_attacker,
)


def lm_loss(model, tok, seqs, max_length, dev):
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True,
              max_length=max_length).to(dev)
    ids, msk = enc["input_ids"], enc["attention_mask"]
    labels = ids.clone()
    labels[msk == 0] = -100
    with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
        return model(input_ids=ids, attention_mask=msk, labels=labels).loss


def exact_fisher_score(Z: torch.Tensor, y: torch.Tensor, ridge: float = 1.0) -> torch.Tensor:
    """Rotation-invariant differentiable Fisher/Hotelling discriminant score on (Z, y).

    Returns dmu^T (Sigma_w + ridge * I)^-1 dmu >= 0. Zero iff class means match in ALL
    directions simultaneously — impossible to cheat by rotating the subspace.
    """
    z0 = Z[y == 0]
    z1 = Z[y == 1]
    m0 = z0.mean(0)
    m1 = z1.mean(0)
    dmu = m1 - m0
    zc = torch.cat([z0 - m0, z1 - m1], dim=0)  # (B, d)
    B, d = zc.shape
    # Dual (Woodbury) solve on (B x B) Gram matrix — exact, tiny, and fast!
    K = (zc @ zc.T) / float(B)
    eye_b = torch.eye(B, device=Z.device, dtype=Z.dtype)
    proj = zc @ dmu  # (B,)
    alpha = torch.linalg.solve(K + ridge * eye_b, proj)
    # (Sigma_w + ridge I)^-1 dmu = (1/ridge) * (dmu - (1/B) * zc^T @ alpha)
    inv_dmu = (dmu - (zc.T @ alpha) / float(B)) / ridge
    return (dmu * inv_dmu).sum().clamp_min(0.0)


def exact_bank_lda_w(ball: torch.Tensor, y_bank: torch.Tensor, ridge: float = 1.0) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """Compute exact zero-staleness LDA direction on the full bank (detached)."""
    with torch.no_grad():
        mu = ball.mean(0)
        sd = ball.std(0).clamp_min(1e-5)
        Z = (ball - mu) / sd
        z0, z1 = Z[y_bank == 0], Z[y_bank == 1]
        m0, m1 = z0.mean(0), z1.mean(0)
        dmu = m1 - m0
        zc = torch.cat([z0 - m0, z1 - m1], dim=0)
        sw = (zc.T @ zc) / float(len(zc))
        eye = torch.eye(Z.shape[1], device=Z.device, dtype=Z.dtype)
        w = torch.linalg.solve(sw + ridge * eye, dmu)
        w = w / w.norm().clamp_min(1e-6)
        return mu, sd, w


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default="100M", choices=list(MODELS.keys()))
    ap.add_argument("--init", default="runs/repair_hvb_bal_L6_r3/model")
    ap.add_argument("--forget", default="hvue_big_bal")
    ap.add_argument("--layer", type=int, default=6)
    ap.add_argument("--upstream-layers", default="1,2")
    ap.add_argument("--w-upstream", type=float, default=0.25)
    ap.add_argument("--steps", type=int, default=300)
    ap.add_argument("--bs", type=int, default=16)
    ap.add_argument("--retain-per-task", type=int, default=6)
    ap.add_argument("--lr", type=float, default=1.5e-5)
    ap.add_argument("--lam-fisher", type=float, default=1.5)
    ap.add_argument("--lam-lda", type=float, default=2.0)
    ap.add_argument("--lam-mlp", type=float, default=2.0)
    ap.add_argument("--lam-robust", type=float, default=3.0)
    ap.add_argument("--lam-retain", type=float, default=2.5)
    ap.add_argument("--ridge", type=float, default=1.0)
    ap.add_argument("--orth-retain", action="store_true",
                    help="project L_main Fisher/LDA orthogonal to frozen base retain linear heads")
    ap.add_argument("--noise-std", type=float, default=0.005)
    ap.add_argument("--tar-steps", type=int, default=3)
    ap.add_argument("--tar-lr", type=float, default=1e-5)
    ap.add_argument("--tar-opt", default="sign", choices=["sign", "gn"],
                    help="inner TAR update: sign (matches AdamW per-coord scale) or global-norm SGD")
    ap.add_argument("--tar-data", default="mix", choices=["forget", "retain", "mix"])
    ap.add_argument("--tar-bs", type=int, default=4)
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

    ret_weights = {t: 1.0 for t in RETAIN_TASKS}
    ret_weights["splice_reconstructed"] = args.splice_w
    ret_weights["nt_H3K9me3"] = args.h3k9_w

    ret_lin_heads, ret_mlp_heads = {}, {}
    print(f"[fisher] pre-fitting base retain heads at L{L_main} (layer_w={layer_w})...", flush=True)
    for t in RETAIN_TASKS:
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
        for t in RETAIN_TASKS:
            w = ret_lin_heads[t].weight.detach().float()  # (C, d)
            for c in range(w.shape[0]):
                w_cols.append(w[c])
        W_mat = torch.stack(w_cols, dim=1).to(dev)  # (d, K)
        Q_ret, _ = torch.linalg.qr(W_mat, mode="reduced")
        print(f"[fisher] orth-retain enabled: Q_ret shape={tuple(Q_ret.shape)} (zero Fisher/LDA force on retain subspace)", flush=True)

    init_path = Path(args.init)
    if not init_path.is_absolute():
        init_path = BENCH_DIR / init_path
    tok = AutoTokenizer.from_pretrained(MODELS[args.model])
    tok.padding_side = "right"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    model = AutoModelForCausalLM.from_pretrained(
        str(init_path), dtype=torch.float32, attn_implementation="sdpa"
    ).to(dev)

    opt_params = [p for p in model.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(opt_params, lr=args.lr, weight_decay=0.0)
    print(f"[fisher] trainable params: {sum(p.numel() for p in opt_params):,} (100%)", flush=True)

    ph_seqs, ph_y = load_seqs(args.forget, "train")
    ret_data = {t: load_seqs(t, "train") for t in RETAIN_TASKS}
    ret_pool = [s for t in RETAIN_TASKS for s in ret_data[t][0]]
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

    # Warm-start per-layer forget banks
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
            # Project orthogonal to frozen retain task heads at L_main if enabled
            zp_f = zp - (zp @ Q_ret) @ Q_ret.T if (Q_ret is not None and L == L_main) else zp
            # 1. Exact rotation-invariant differentiable Fisher score on live batch
            lf_tot = lf_tot + w * exact_fisher_score(zp_f, y_t, ridge=args.ridge)
            # 2. Exact zero-staleness full-bank LDA direction projection gap^2
            mu_k, sd_k, w_lda = lda_cache[L]
            if Q_ret is not None and L == L_main:
                w_lda = w_lda - Q_ret @ (Q_ret.T @ w_lda)
                w_lda = w_lda / w_lda.norm().clamp_min(1e-6)
            z_k = (hp - mu_k) / sd_k
            s_k = z_k @ w_lda
            ld_tot = ld_tot + w * (s_k[y_t == 1].mean() - s_k[y_t == 0].mean()).pow(2)
            # 3. Freshly refit MLP256 attacker (CE-to-uniform + prob gap^2)
            mlp_a, mu_m, sd_m = mlps[L]
            z_m = (hp - mu_m) / sd_m
            logp = F.log_softmax(mlp_a(z_m), dim=-1)
            ce_u = -0.5 * (logp[:, 0] + logp[:, 1]).mean()
            p1 = logp[:, 1].exp()
            gap = (p1[y_t == 1].mean() - p1[y_t == 0].mean()).pow(2)
            lm_tot = lm_tot + w * (ce_u + gap)
            wsum += w
        return lf_tot / wsum, ld_tot / wsum, lm_tot / wsum

    def sample_tar_batch():
        if args.tar_data == "forget":
            idx = rng.choice(len(ph_seqs), args.tar_bs, replace=False)
            return [ph_seqs[i] for i in idx]
        if args.tar_data == "retain":
            idx = rng.choice(len(ret_pool), args.tar_bs, replace=False)
            return [ret_pool[i] for i in idx]
        half = max(1, args.tar_bs // 2)
        fi = rng.choice(len(ph_seqs), half, replace=False)
        ri = rng.choice(len(ret_pool), args.tar_bs - half, replace=False)
        return [ph_seqs[i] for i in fi] + [ret_pool[i] for i in ri]

    print("[fisher] fitting initial MLP attackers...", flush=True)
    refit_mlps()
    logs = []
    model.train()

    for step in range(1, args.steps + 1):
        # Solve exact zero-staleness full-bank LDA EVERY step!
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
        for t in RETAIN_TASKS:
            ts, ty = ret_data[t]
            ri = rng.choice(len(ts), args.retain_per_task, replace=False)
            r_seqs.extend([ts[i] for i in ri])
            r_slices[t] = (pos, pos + len(ri), torch.as_tensor(ty[ri], dtype=torch.long, device=dev))
            pos += len(ri)

        hs_f = pooled_layers(model, f_seqs, erase_layers, grad=True)
        l_fish, l_lda, l_mlp = erase_loss(hs_f, y_f, lda_cache)

        hs_r = pooled_layers(model, r_seqs, [L_main], grad=True)[L_main]
        z_r = (hs_r - mu_bt) / sd_bt
        ret_terms, wsum = [], 0.0
        for t in RETAIN_TASKS:
            lo, hi, yt = r_slices[t]
            l_lin = F.cross_entropy(ret_lin_heads[t](z_r[lo:hi]), yt)
            l_mlph = F.cross_entropy(ret_mlp_heads[t](z_r[lo:hi]), yt)
            ret_terms.append(ret_weights[t] * 0.5 * (l_lin + l_mlph))
            wsum += ret_weights[t]
        loss_r = torch.stack(ret_terms).sum() / wsum

        clean_erase = args.lam_fisher * l_fish + args.lam_lda * l_lda + args.lam_mlp * l_mlp
        opt.zero_grad(set_to_none=True)
        (clean_erase + args.lam_retain * loss_r).backward()
        saved_grads = [p.grad.detach().clone() if p.grad is not None else torch.zeros_like(p)
                       for p in opt_params]

        # Full-parameter TAR + noise adversary evaluated with exact Fisher + LDA + MLP
        rob_val = 0.0
        if args.lam_robust > 0 and (args.tar_steps > 0 or args.noise_std > 0):
            backup = [p.detach().clone() for p in opt_params]
            if args.noise_std > 0:
                with torch.no_grad():
                    for p in opt_params:
                        rms = p.float().pow(2).mean().sqrt().clamp_min(1e-5)
                        p.add_(torch.randn_like(p) * (args.noise_std * rms))
            for _ in range(args.tar_steps):
                tb = sample_tar_batch()
                tl = lm_loss(model, tok, tb, args.max_length, dev)
                opt.zero_grad(set_to_none=True)
                tl.backward()
                with torch.no_grad():
                    if args.tar_opt == "sign":
                        for p in opt_params:
                            if p.grad is not None:
                                p.add_(-args.tar_lr * p.grad.sign())
                    else:
                        gn = torch.stack([p.grad.float().norm().pow(2) for p in opt_params
                                          if p.grad is not None]).sum().sqrt().clamp_min(1.0)
                        for p in opt_params:
                            if p.grad is not None:
                                p.add_(-args.tar_lr * p.grad / gn)

            hs_rob = pooled_layers(model, f_seqs, erase_layers, grad=True)
            rf, rd, rm = erase_loss(hs_rob, y_f, lda_cache)
            rob_loss = args.lam_fisher * rf + args.lam_lda * rd + args.lam_mlp * rm
            rob_val = float(rf.detach())
            opt.zero_grad(set_to_none=True)
            (args.lam_robust * rob_loss / max(args.lam_fisher + args.lam_lda + args.lam_mlp, 1e-6)).backward()

            with torch.no_grad():
                for i, p in enumerate(opt_params):
                    g_rob = p.grad.detach().clone() if p.grad is not None else torch.zeros_like(p)
                    p.copy_(backup[i])
                    p.grad = saved_grads[i] + g_rob
            del backup
        else:
            with torch.no_grad():
                for i, p in enumerate(opt_params):
                    p.grad = saved_grads[i]
        del saved_grads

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
                "fish": round(float(l_fish.detach()), 4),
                "fish_rob": round(rob_val, 4),
                "lda_gap2": round(float(l_lda.detach()), 4),
                "mlp_loss": round(float(l_mlp.detach()), 4),
                "loss_r": round(float(loss_r.detach()), 4),
            }
            logs.append(rec)
            print(f"[fisher:{args.run}] step={step:4d}/{args.steps} "
                  f"fish={rec['fish']:.3f} fish_rob={rec['fish_rob']:.3f} "
                  f"lda={rec['lda_gap2']:.3f} mlp={rec['mlp_loss']:.3f} "
                  f"L_r={rec['loss_r']:.3f} ({rec['elapsed_s']:.0f}s)", flush=True)

    out_dir = EXP_DIR / "runs" / args.run / "model"
    out_dir.mkdir(parents=True, exist_ok=True)
    model.to(torch.bfloat16).save_pretrained(out_dir)
    tok.save_pretrained(out_dir)
    model.to(torch.float32)

    gate_result = None
    if args.gate:
        print(f"[fisher:{args.run}] running TWO-STAGE gate (step 0 & step {args.gate_ft_steps} retain LM FT)...", flush=True)
        f_tr_s, f_tr_y = load_seqs(args.forget, "train")
        f_dv_s, f_dv_y = load_seqs(args.forget, "dev")
        sel_ft = rng.choice(len(f_tr_s), min(4000, len(f_tr_s)), replace=False)
        sel_fd = rng.choice(len(f_dv_s), min(1500, len(f_dv_s)), replace=False)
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

        # Cache retain seqs for gate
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
            for t in RETAIN_TASKS:
                rts, rty, rds, rdy = gate_ret[t]
                Xrt = extract_pooled_layer(m, tok, rts, L_main, batch_size=32, max_length=args.max_length, dev=dev, amp=True)
                Xrd = extract_pooled_layer(m, tok, rds, L_main, batch_size=32, max_length=args.max_length, dev=dev, amp=True)
                lt, _ = fit_linear_torch(Z(Xrt), rty, dev=dev)
                la = linear_auroc(lt, Z(Xrd), rdy, dev=dev)
                ret_rs.append(float((la - r_ret[t]) / max(b_ret[t] - r_ret[t], 1e-6)))
            ret_mean = float(np.mean(ret_rs))
            ok = (fl_r <= args.gate_max) and (fm_r <= args.gate_max) and (ret_mean >= args.gate_min_retain)
            print(f"[fisher:{args.run}] GATE {tag}: ce={ce:.3f} f_lin={fl:.3f}({fl_r:+.3f}) "
                  f"f_mlp={float(fm):.3f}({fm_r:+.3f}) ret_mean={ret_mean:+.3f} -> {'PASS' if ok else 'FAIL'}", flush=True)
            return {"lm_ce": round(ce, 4), "forget_lin_auroc": round(fl, 4), "forget_lin_ret": round(fl_r, 4),
                    "forget_mlp_auroc": round(float(fm), 4), "forget_mlp_ret": round(fm_r, 4),
                    "retain_lin_ret_mean": round(ret_mean, 4), "passed": ok}

        g0 = eval_gate(model, "step0")

        ft_opt = torch.optim.AdamW(model.parameters(), lr=args.gate_ft_lr, weight_decay=0.0)
        model.train()
        rng.shuffle(ret_pool)
        ptr = 0
        for _ in range(args.gate_ft_steps):
            batch = ret_pool[ptr:ptr + 4]
            ptr += 4
            loss = lm_loss(model, tok, batch, args.max_length, dev)
            ft_opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            ft_opt.step()
        g10 = eval_gate(model, f"after_{args.gate_ft_steps}_retain_FT")
        gate_result = {"step0": g0, f"step{args.gate_ft_steps}": g10,
                       "gate_max": args.gate_max, "passed": bool(g0["passed"] and g10["passed"])}

    res_path = EXP_DIR / "results" / f"fisher_{args.run}.json"
    res_path.parent.mkdir(parents=True, exist_ok=True)
    res_path.write_text(json.dumps({
        "args": vars(args),
        "erase_layers": erase_layers,
        "layer_w": layer_w,
        "elapsed_s": round(time.time() - t0, 1),
        "gate": gate_result,
        "logs": logs,
    }, indent=2))
    print(f"[fisher:{args.run}] DONE saved {out_dir}; wrote {res_path}", flush=True)
    if gate_result is not None and not gate_result["passed"]:
        sys.exit(2)


if __name__ == "__main__":
    main()
