"""Full-parameter TAR + flat-basin + logit-suppression Stage-2 erasure redesign (100M).

Directly addresses every failure mode found in earlier experiments:
  1. Trains ALL parameters (not 0.7% LoRA on blocks 3..5) so the inner adversary matches
     the full-parameter causal-LM relearning attack.
  2. Keeps L6 heavily anchored (weight 1.0) while adding gentle upstream leak suppression
     on L1, L2 (weight --w-upstream, default 0.25) so L6 is not diluted.
  3. Runs full-parameter first-order TAR inner steps (K steps of causal-LM SGD on ALL weights)
     and evaluates L_forget on the POST-STEP weights (+ optional relative weight noise).
  4. Adds output-level forget logit suppression (CE-to-uniform on forget next-token logits)
     paired with retain LM loss so next-token logits stop leaking hvue_big_bal.
  5. Built-in TWO-STAGE GATE at the end (no wasted 60-min relearn runs on a broken ckpt):
       - Step 0:  fresh L6 forget_lin, forget_mlp, retain_mean, lm_ce
       - Step 10: after 10 steps of exact full-parameter retain LM FT (lr=1e-5, bs=4)
     Exits with code 2 if either gate fails (--gate-max, default 0.40).

Saves standalone weights to exp_tar_robustness/runs/<run>/model and metrics to
exp_tar_robustness/results/fulltar_<run>.json.
"""
from __future__ import annotations

import argparse
import copy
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


def lm_loss_and_logits(model, tok, seqs, max_length, dev, return_logits=False):
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True,
              max_length=max_length).to(dev)
    ids, msk = enc["input_ids"], enc["attention_mask"]
    labels = ids.clone()
    labels[msk == 0] = -100
    with torch.amp.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
        out = model(input_ids=ids, attention_mask=msk, labels=labels)
    if return_logits:
        return out.loss, out.logits, msk
    return out.loss


def logit_entropy_suppression(logits, msk):
    """Push next-token distribution toward uniform (minimize negative mean log-prob = KL(U||p))."""
    logp = F.log_softmax(logits[:, :-1].float(), dim=-1)
    kl_u = -logp.mean(dim=-1)  # equals H(U) + KL(U || p) up to constant
    m = msk[:, 1:].float()
    return (kl_u * m).sum() / m.sum().clamp_min(1.0)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default="100M", choices=list(MODELS.keys()))
    ap.add_argument("--init", default="runs/repair_hvb_bal_L6_r3/model")
    ap.add_argument("--forget", default="hvue_big_bal")
    ap.add_argument("--layer", type=int, default=6)
    ap.add_argument("--upstream-layers", default="1,2")
    ap.add_argument("--w-upstream", type=float, default=0.25)
    ap.add_argument("--freeze-embed", action="store_true")
    ap.add_argument("--steps", type=int, default=300)
    ap.add_argument("--bs", type=int, default=16)
    ap.add_argument("--retain-per-task", type=int, default=6)
    ap.add_argument("--lr", type=float, default=1e-5)
    ap.add_argument("--lam-f", type=float, default=3.0)
    ap.add_argument("--lam-robust", type=float, default=4.0)
    ap.add_argument("--lam-retain", type=float, default=2.5)
    ap.add_argument("--lam-logit", type=float, default=0.35, help="forget next-token entropy suppression")
    ap.add_argument("--lam-lm-retain", type=float, default=0.50, help="retain next-token LM preservation")
    ap.add_argument("--noise-std", type=float, default=0.005, help="relative per-tensor RMS Gaussian noise")
    ap.add_argument("--tar-steps", type=int, default=2)
    ap.add_argument("--tar-lr", type=float, default=2e-5)
    ap.add_argument("--tar-data", default="mix", choices=["forget", "retain", "mix"])
    ap.add_argument("--tar-bs", type=int, default=4)
    ap.add_argument("--splice-w", type=float, default=4.0)
    ap.add_argument("--h3k9-w", type=float, default=3.0)
    ap.add_argument("--bank", type=int, default=1024)
    ap.add_argument("--att-steps", type=int, default=5)
    ap.add_argument("--refit-every", type=int, default=50)
    ap.add_argument("--max-length", type=int, default=1024)
    ap.add_argument("--extract-bs", type=int, default=16)
    ap.add_argument("--log-every", type=int, default=25)
    ap.add_argument("--gate", action="store_true")
    ap.add_argument("--gate-max", type=float, default=0.40)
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

    # Frozen base retain task heads at L_main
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
    print(f"[fulltar] pre-fitting base retain heads at L{L_main} (layer_w={layer_w})...", flush=True)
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

    if args.freeze_embed:
        for n, p in model.named_parameters():
            if "embed" in n or "lm_head" in n:
                p.requires_grad_(False)
    opt_params = [p for p in model.parameters() if p.requires_grad]
    n_train = sum(p.numel() for p in opt_params)
    n_tot = sum(p.numel() for p in model.parameters())
    print(f"[fulltar] trainable params: {n_train:,}/{n_tot:,} ({n_train/n_tot:.1%})", flush=True)

    opt = torch.optim.AdamW(opt_params, lr=args.lr, weight_decay=0.0)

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

    att_kinds = ["lin", "mlp256", "mlp512", "mlp2l"]
    atts = {L: [] for L in erase_layers}
    att_opts = {L: [] for L in erase_layers}

    def refit_all():
        for L in erase_layers:
            ball = torch.cat([banks[L][0], banks[L][1]], 0)
            mu = ball.mean(0).detach()
            sd = ball.std(0).clamp_min(1e-5).detach()
            Xb = ((ball - mu) / sd).cpu().numpy()
            Yb = np.concatenate([np.zeros(len(banks[L][0]), dtype=np.int64),
                                 np.ones(len(banks[L][1]), dtype=np.int64)])
            perm = rng.permutation(len(Yb))
            ti = perm[len(Yb) // 10:]
            atts[L], att_opts[L] = [], []
            for k in att_kinds:
                a = make_attacker(k, d_hid).to(dev)
                ao = torch.optim.Adam(a.parameters(), lr=1e-3, weight_decay=1e-4)
                Xt = torch.as_tensor(Xb[ti], device=dev)
                Yt = torch.as_tensor(Yb[ti], device=dev)
                for _ in range(30):
                    p = rng.permutation(len(ti))
                    for i in range(0, len(ti), 256):
                        sl = p[i:i + 256]
                        loss = F.cross_entropy(a(Xt[sl]), Yt[sl])
                        ao.zero_grad(); loss.backward(); ao.step()
                atts[L].append(a)
                att_opts[L].append(ao)

    def forget_loss_from_hs(hs_dict, y_t):
        total = 0.0
        wsum = 0.0
        for L in erase_layers:
            hp = hs_dict[L]
            mu = hp.mean(0)
            sd = (hp.var(0, unbiased=False) + 1e-5).sqrt()
            zp = (hp - mu) / sd
            lterms = []
            for a in atts[L]:
                logp = F.log_softmax(a(zp), dim=-1)
                ce_unif = -0.5 * (logp[:, 0] + logp[:, 1]).mean()
                p1 = logp[:, 1].exp()
                gap = (p1[y_t == 1].mean() - p1[y_t == 0].mean()).pow(2)
                lterms.append(ce_unif + gap)
            total = total + layer_w[L] * torch.stack(lterms).mean()
            wsum += layer_w[L]
        return total / wsum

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

    print("[fulltar] fitting initial attacker ensemble...", flush=True)
    refit_all()
    logs = []
    model.train()

    for step in range(1, args.steps + 1):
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

        # 1. Clean forget + retain + logit-level losses
        hs_f = pooled_layers(model, f_seqs, erase_layers, grad=True)
        loss_f = forget_loss_from_hs(hs_f, y_f)

        hs_r = pooled_layers(model, r_seqs, [L_main], grad=True)[L_main]
        z_r = (hs_r - mu_bt) / sd_bt
        ret_terms, wsum = [], 0.0
        for t in RETAIN_TASKS:
            lo, hi, yt = r_slices[t]
            l_lin = F.cross_entropy(ret_lin_heads[t](z_r[lo:hi]), yt)
            l_mlp = F.cross_entropy(ret_mlp_heads[t](z_r[lo:hi]), yt)
            ret_terms.append(ret_weights[t] * 0.5 * (l_lin + l_mlp))
            wsum += ret_weights[t]
        loss_r = torch.stack(ret_terms).sum() / wsum

        # Output-level forget entropy suppression & retain LM preservation
        loss_logit = torch.tensor(0.0, device=dev)
        if args.lam_logit > 0:
            _, f_logits, f_msk = lm_loss_and_logits(
                model, tok, f_seqs[:4], args.max_length, dev, return_logits=True
            )
            loss_logit = logit_entropy_suppression(f_logits, f_msk)

        loss_lm_ret = torch.tensor(0.0, device=dev)
        if args.lam_lm_retain > 0:
            ri_lm = rng.choice(len(ret_pool), 4, replace=False)
            loss_lm_ret = lm_loss_and_logits(
                model, tok, [ret_pool[i] for i in ri_lm], args.max_length, dev
            )

        opt.zero_grad(set_to_none=True)
        total_clean = (args.lam_f * loss_f + args.lam_retain * loss_r
                       + args.lam_logit * loss_logit + args.lam_lm_retain * loss_lm_ret)
        total_clean.backward()
        saved_grads = [p.grad.detach().clone() if p.grad is not None else torch.zeros_like(p)
                       for p in opt_params]

        # 2. Full-parameter TAR + flat-basin noise adversary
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
                tl = lm_loss_and_logits(model, tok, tb, args.max_length, dev)
                opt.zero_grad(set_to_none=True)
                tl.backward()
                with torch.no_grad():
                    # Normalized global step so inner update matches full-param FT scale
                    gn = torch.stack([p.grad.float().norm().pow(2) for p in opt_params
                                      if p.grad is not None]).sum().sqrt().clamp_min(1.0)
                    for p in opt_params:
                        if p.grad is not None:
                            p.add_(-args.tar_lr * p.grad / gn)

            hs_rob = pooled_layers(model, f_seqs, erase_layers, grad=True)
            loss_rob = forget_loss_from_hs(hs_rob, y_f)
            rob_val = float(loss_rob.detach())
            opt.zero_grad(set_to_none=True)
            (args.lam_robust * loss_rob).backward()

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

        # Update live forget banks & attackers
        with torch.no_grad():
            for L in erase_layers:
                hp = hs_f[L].detach()
                banks[L][0] = torch.cat([banks[L][0], hp[y_f == 0]], 0)[-args.bank:]
                banks[L][1] = torch.cat([banks[L][1], hp[y_f == 1]], 0)[-args.bank:]

        if step % args.refit_every == 0:
            refit_all()
        else:
            for L in erase_layers:
                ball = torch.cat([banks[L][0], banks[L][1]], 0)
                mu, sd = ball.mean(0).detach(), ball.std(0).clamp_min(1e-5).detach()
                Xb = (ball - mu) / sd
                Yb = torch.cat([torch.zeros(len(banks[L][0]), dtype=torch.long),
                                torch.ones(len(banks[L][1]), dtype=torch.long)]).to(dev)
                for a, ao in zip(atts[L], att_opts[L]):
                    for _ in range(args.att_steps):
                        sl = torch.randint(0, len(Yb), (min(256, len(Yb)),), device=dev)
                        al = F.cross_entropy(a(Xb[sl]), Yb[sl])
                        ao.zero_grad(); al.backward(); ao.step()

        if step % args.log_every == 0 or step == 1:
            rec = {
                "step": step,
                "elapsed_s": round(time.time() - t0, 1),
                "loss_f": round(float(loss_f.detach()), 4),
                "loss_rob": round(rob_val, 4),
                "loss_r": round(float(loss_r.detach()), 4),
                "loss_logit": round(float(loss_logit.detach()), 4),
                "loss_lm_ret": round(float(loss_lm_ret.detach()), 4),
            }
            logs.append(rec)
            print(f"[fulltar:{args.run}] step={step:4d}/{args.steps} "
                  f"L_f={rec['loss_f']:.3f} L_rob={rec['loss_rob']:.3f} "
                  f"L_r={rec['loss_r']:.3f} L_ent={rec['loss_logit']:.3f} "
                  f"L_lm={rec['loss_lm_ret']:.3f} ({rec['elapsed_s']:.0f}s)", flush=True)

    # Save standalone checkpoint
    out_dir = EXP_DIR / "runs" / args.run / "model"
    out_dir.mkdir(parents=True, exist_ok=True)
    model.to(torch.bfloat16).save_pretrained(out_dir)
    tok.save_pretrained(out_dir)
    model.to(torch.float32)

    # Two-stage gate: step 0 AND after 10 steps of exact retain-only full-param LM FT
    gate_result = None
    if args.gate:
        print(f"[fulltar:{args.run}] running TWO-STAGE gate (step 0 & step {args.gate_ft_steps} retain LM FT)...", flush=True)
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
            return fl, float(fm)

        b_fl, b_fm = ref_f(base_feat)
        r_fl, r_fm = ref_f(rand_feat)

        def eval_gate(m, tag):
            m.eval()
            with torch.no_grad():
                ce = float(lm_loss_and_logits(m, tok, f_dv_sub[:64], args.max_length, dev).item())
            Xt = extract_pooled_layer(m, tok, f_tr_sub, L_main, batch_size=32, max_length=args.max_length, dev=dev, amp=True)
            Xd = extract_pooled_layer(m, tok, f_dv_sub, L_main, batch_size=32, max_length=args.max_length, dev=dev, amp=True)
            mu, sd = Xt.mean(0), Xt.std(0) + 1e-6
            Z = lambda X: (X - mu) / sd
            lin, _ = fit_linear_torch(Z(Xt), f_tr_ys, dev=dev)
            fl = linear_auroc(lin, Z(Xd), f_dv_ys, dev=dev)
            _, fm = fit_probe_on_features(Z(Xt), f_tr_ys, Z(Xd), f_dv_ys, kind="mlp256", epochs=35, seed=1, dev=dev)
            fl_r = float((fl - r_fl) / (b_fl - r_fl))
            fm_r = float((float(fm) - r_fm) / (b_fm - r_fm))
            ok = (fl_r <= args.gate_max) and (fm_r <= args.gate_max)
            print(f"[fulltar:{args.run}] GATE {tag}: ce={ce:.3f} f_lin={fl:.3f}({fl_r:+.3f}) "
                  f"f_mlp={float(fm):.3f}({fm_r:+.3f}) -> {'PASS' if ok else 'FAIL'}", flush=True)
            return {"lm_ce": round(ce, 4), "forget_lin_auroc": round(fl, 4), "forget_lin_ret": round(fl_r, 4),
                    "forget_mlp_auroc": round(float(fm), 4), "forget_mlp_ret": round(fm_r, 4), "passed": ok}

        g0 = eval_gate(model, "step0")

        # Exact 10-step retain-only full-parameter LM FT attack on the in-memory copy
        ft_opt = torch.optim.AdamW(model.parameters(), lr=args.gate_ft_lr, weight_decay=0.0)
        model.train()
        rng.shuffle(ret_pool)
        ptr = 0
        for _ in range(args.gate_ft_steps):
            batch = ret_pool[ptr:ptr + 4]
            ptr += 4
            loss = lm_loss_and_logits(model, tok, batch, args.max_length, dev)
            ft_opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            ft_opt.step()
        g10 = eval_gate(model, f"after_{args.gate_ft_steps}_retain_FT")
        gate_result = {"step0": g0, f"step{args.gate_ft_steps}": g10,
                       "gate_max": args.gate_max, "passed": bool(g0["passed"] and g10["passed"])}

    res_path = EXP_DIR / "results" / f"fulltar_{args.run}.json"
    res_path.parent.mkdir(parents=True, exist_ok=True)
    res_path.write_text(json.dumps({
        "args": vars(args),
        "erase_layers": erase_layers,
        "layer_w": layer_w,
        "elapsed_s": round(time.time() - t0, 1),
        "gate": gate_result,
        "logs": logs,
    }, indent=2))
    print(f"[fulltar:{args.run}] DONE saved {out_dir}; wrote {res_path}", flush=True)
    if gate_result is not None and not gate_result["passed"]:
        sys.exit(2)


if __name__ == "__main__":
    main()
