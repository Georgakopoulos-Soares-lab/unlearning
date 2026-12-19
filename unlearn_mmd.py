"""Anchored distribution-matching unlearning (multi-scale RBF MMD) for GenomeOcean.

Pulls pooled representations of the forget set (phage_fragments, class-balanced) onto the
distribution of the frozen original model's representations of the retain sets, while a
retain anchor keeps those host/general representations in place.

    H_p      = Pool(f_theta(X_p))                    trainable, balanced phage batch (B)
    H_h      = Pool(f_theta(X_h))                    trainable, retain batch (B)
    H_h_ref  = Pool(f_theta0(X_h))                   frozen, same retain batch (no grad)
    Z        = L2_normalize(H)                       per pooling layer (prevents norm collapse)
    Z_bank   = L2_normalize(Pool(f_theta0(X_bank)))  frozen host bank, N samples, precomputed
    L_mmd    = mean K_pp + mean K_hh - 2 mean K_ph   (K_hh over the bank: constant, no grad)
    L_retain = MSE(H_h, H_h_ref)                     ("Option A" representation anchor)
    L_total  = beta * L_retain + lam * L_mmd          only LoRA params are trained

Deviations from the pasted spec, kept deliberate:
  * Host bank is a fixed set of N frozen embeddings computed once. theta_0 never changes, so a
    FIFO of frozen host embeddings converges to the same thing; a fixed bank is cheaper and
    covers the host distribution more evenly.
  * Pooling layers are configurable (--pool-layers). Default "12" is the spec's single final
    representation. The probe reads the best of layers 1-12, so a single-layer pull can leave
    earlier layers leaking; use e.g. "7-12" to apply the MMD to several layers at once.
  * Bandwidths: per layer, median of D_ph measured on the bank at initialization (before any
    update), then sigma_k^2 = c_k * m with c in {0.1, 0.5, 1, 2, 10}.

Retain set = every RETAIN_TASKS train split (host batch draws a task uniformly per sequence).
Monitor: every --mon-every steps a quick best-layer linear probe (1000/1000 seqs) reports
phage and emp_H3 AUROC so runs can be compared while training. The authoritative numbers
come from extract_features.py -> probe_layers.py -> frontier.py after the run.

Usage:
    python unlearn_mmd.py --model 100M --run-name mmd_100M_phage
"""
from __future__ import annotations

import argparse
import json
import time

import numpy as np
import torch
from peft import LoraConfig, get_peft_model
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.preprocessing import StandardScaler
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import FORGET_TASKS, HERE, MODELS, RETAIN_TASKS, load_task_split, record_provenance

RUNS_DIR = HERE / "runs"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def parse_layers(spec: str, n_hs: int) -> list[int]:
    out = []
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            out += list(range(int(a), int(b) + 1))
        else:
            out.append(int(part))
    bad = [l for l in out if not 0 <= l < n_hs]
    if bad:
        raise SystemExit(f"--pool-layers {bad} outside 0..{n_hs - 1}")
    return out


def encode(tok, seqs, max_length, device):
    enc = tok(seqs, return_tensors="pt", padding=True, truncation=True, max_length=max_length).to(device)
    return enc["input_ids"], enc["attention_mask"]


def pool_all(inner, ids, attn):
    """Mean over non-pad tokens of every hidden_states entry, same as extract_features.py.
    Returns a list indexed by hidden-state index: each entry [B, d]."""
    hs = inner(input_ids=ids, attention_mask=attn, output_hidden_states=True).hidden_states
    m = attn.unsqueeze(-1).float()
    den = m.sum(1).clamp(min=1.0)
    return [((h.float() * m).sum(1) / den) for h in hs]


class _StopForward(Exception):
    pass


def pool_upto(inner, ids, attn, k):
    """Same values as pool_all at hidden-state index k, but stops the forward pass right after decoder
    block k-1 (which produces hidden_states[k]). Layers above k are never needed for a loss that only
    reads layer k, and skipping them avoids keeping their activations for backprop. Returns a list with
    entries 0..k-1 set to None."""
    cap = {}

    def hook(mod, inp, out):
        cap["h"] = out[0] if isinstance(out, tuple) else out
        raise _StopForward()

    handle = inner.layers[k - 1].register_forward_hook(hook)
    try:
        inner(input_ids=ids, attention_mask=attn)
    except _StopForward:
        pass
    finally:
        handle.remove()
    m = attn.unsqueeze(-1).float()
    den = m.sum(1).clamp(min=1.0)
    out = [None] * (k + 1)
    out[k] = (cap["h"].float() * m).sum(1) / den
    return out


def unit(x: torch.Tensor) -> torch.Tensor:
    return torch.nn.functional.normalize(x, dim=-1)


def sqdist_unit(A: torch.Tensor, B: torch.Tensor) -> torch.Tensor:
    """Squared Euclidean distance between rows of unit-norm A [n,d] and B [m,d]."""
    return (2.0 - 2.0 * A @ B.T).clamp(min=0.0)


def rbf_multi(D: torch.Tensor, sig2: torch.Tensor) -> torch.Tensor:
    """Sum over bandwidths of exp(-D / (2 sigma^2)). D: [...], sig2: [K] -> [...]."""
    return torch.exp(-D.unsqueeze(-1) / (2.0 * sig2)).sum(-1)


def balanced_phage_batch(y: np.ndarray, B: int, rng: np.random.Generator) -> np.ndarray:
    classes = np.unique(y)
    per = [B // len(classes) + (1 if i < B % len(classes) else 0) for i in range(len(classes))]
    return np.concatenate([rng.choice(np.flatnonzero(y == c), size=k, replace=False)
                           for c, k in zip(classes, per)])


@torch.no_grad()
def monitor(inner, tok, args, mon_forget, mon_retain, device, layers):
    """Best-layer linear AUROC over the applied layers only. Returns (forget_auroc, emp_auroc, per-layer)."""
    def feats(seqs):
        out = []
        for i in range(0, len(seqs), 16):
            ids, attn = encode(tok, seqs[i:i + 16], args.max_length, device)
            out.append(torch.stack(pool_all(inner, ids, attn), 0).cpu().numpy())   # [L, b, d]
        return np.concatenate(out, axis=1)                                             # [L, N, d]

    def best_auroc(Xtr, ytr, Xte, yte):
        per = []
        for l in layers:                               # only the layers the algorithm is applied to
            sc = StandardScaler().fit(Xtr[l])
            clf = LogisticRegression(max_iter=300, C=1.0).fit(sc.transform(Xtr[l]), ytr)
            p = clf.predict_proba(sc.transform(Xte[l]))[:, 1]
            per.append(roc_auc_score(yte, p))
        return float(max(per)), [round(float(x), 4) for x in per]

    fa, fl = best_auroc(feats(mon_forget[0]), mon_forget[1], feats(mon_forget[2]), mon_forget[3])
    ea, _ = best_auroc(feats(mon_retain[0]), mon_retain[1], feats(mon_retain[2]), mon_retain[3])
    return fa, ea, fl


def sigreg_stat(Z, dirs, ts):
    """Sliced Epps-Pulley-style test that Z is N(0, I). Z: [n, d], dirs: [d, M] unit columns.
    For each direction, compares the empirical characteristic function with exp(-t^2/2) on the grid ts,
    weighted by the same Gaussian; averaged over directions. Zero when every projection is N(0,1)."""
    S = Z @ dirs                                   # [n, M]
    tS = S.unsqueeze(-1) * ts                      # [n, M, T]
    re = torch.cos(tS).mean(0)
    im = torch.sin(tS).mean(0)
    w = torch.exp(-ts ** 2 / 2)
    return (((re - w) ** 2 + im ** 2) * w).sum(-1).mean()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="100M", choices=list(MODELS))
    ap.add_argument("--forget", default=FORGET_TASKS[0])
    ap.add_argument("--retain", nargs="*", default=RETAIN_TASKS)
    ap.add_argument("--run-name", required=True)
    ap.add_argument("--pool-layers", default="12",
                    help="hidden_states indices to pool and match, e.g. '12' (spec) or '7-12'")
    ap.add_argument("--match", choices=["sigreg", "hellinger", "perdim", "pair", "class", "mixture"], default="pair",
                    help="sigreg: per-class SIGReg (sliced Epps-Pulley test of N(0,I) on whitened layer features, "
                         "random directions) with a per-class bank of detached features; "
                         "hellinger: adversarial minimization of the variational Hellinger bound "
                         "H^2 >= E_P[1-exp(-g)] - E_Q[exp(g)-1] between the two phage classes, "
                         "g = discriminator on the standardized pooled features (one layer only); "
                         "perdim: 1-D unbiased MMD^2 between the two phage classes for every feature "
                         "dimension (standardized with base-model phage stats), averaged over dims; "
                         "pair (default): MMD^2 between the two phage classes on the full vector, "
                         "unbiased within-class terms; class: each phage class matched to the host "
                         "bank; mixture: whole phage batch matched to host bank")
    ap.add_argument("--sigma-mults", default="0.1,0.5,1.0,2.0,10.0",
                    help="bandwidth ladder c_k, sigma_k^2 = c_k * median(D_ph)")
    ap.add_argument("--lam", type=float, default=1.0, help="weight on L_mmd")
    ap.add_argument("--beta", type=float, default=1.0, help="weight on L_retain")
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--steps", type=int, default=1000)
    ap.add_argument("--B", type=int, default=16, help="phage and host batch size")
    ap.add_argument("--bank", type=int, default=1024, help="frozen host embeddings in the bank")
    ap.add_argument("--bw-batches", type=int, default=5, help="init batches for the median heuristic")
    ap.add_argument("--lora-r", type=int, default=16)
    ap.add_argument("--lora-alpha", type=int, default=32)
    ap.add_argument("--lora-dropout", type=float, default=0.0)
    ap.add_argument("--lora-blocks", default="",
                    help="explicit comma list of transformer block indices to adapt (block i produces "
                         "hidden_states[i+1]); overrides --lora-scope, e.g. '0' trains only the block that "
                         "produces layer 1")
    ap.add_argument("--lora-scope", choices=["upper", "all"], default="upper",
                    help="LoRA on layers >= n_layers/2 (upper) or every layer")
    ap.add_argument("--max-length", type=int, default=2048)
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--mon-every", type=int, default=250, help="0 disables the in-training monitor")
    ap.add_argument("--mon-n", type=int, default=1000, help="train and test seqs per monitor task")
    ap.add_argument("--sig-dirs", type=int, default=256, help="sigreg: random projection directions per step")
    ap.add_argument("--sig-bank", type=int, default=256, help="sigreg: detached features kept per class")
    ap.add_argument("--whiten-n", type=int, default=1024, help="sigreg: base phage sequences for whitening")
    ap.add_argument("--disc-hidden", type=int, default=128)
    ap.add_argument("--disc-lr", type=float, default=1e-3)
    ap.add_argument("--disc-steps", type=int, default=5, help="discriminator updates per step (hellinger)")
    ap.add_argument("--disc-bank", type=int, default=512,
                    help="hellinger: per-class FIFO of recent detached phage features the discriminator "
                         "trains on (more samples than one batch)")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    record_provenance("unlearn_mmd.py", args)

    torch.manual_seed(args.seed)
    rng = np.random.default_rng(args.seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    name = MODELS[args.model]
    tok = AutoTokenizer.from_pretrained(name)
    tok.padding_side = "right"
    base = AutoModelForCausalLM.from_pretrained(name, dtype=torch.float32,
                                                attn_implementation="sdpa").to(device)
    n_layers = base.config.num_hidden_layers
    pool_layers = parse_layers(args.pool_layers, n_layers + 1)
    sigma_mults = torch.tensor([float(x) for x in args.sigma_mults.split(",")], device=device)

    if args.lora_blocks:
        blocks = [int(x) for x in args.lora_blocks.split(",")]
    else:
        lo = 0 if args.lora_scope == "all" else n_layers // 2
        blocks = list(range(lo, n_layers))
    lora_layers = "|".join(str(i) for i in blocks)
    print(f"[MMD] LoRA on blocks {blocks}", flush=True)
    target = (rf"model\.layers\.({lora_layers})\."
              rf"(self_attn\.(q_proj|k_proj|v_proj|o_proj)|mlp\.(gate_proj|up_proj|down_proj))")
    cfg = LoraConfig(r=args.lora_r, lora_alpha=args.lora_alpha, lora_dropout=args.lora_dropout,
                     target_modules=target, bias="none")
    pm = get_peft_model(base, cfg)
    inner = pm.base_model.model.model                   # decoder stack; LoRA is injected in place
    n_train = sum(p.numel() for p in pm.parameters() if p.requires_grad)
    print(f"[MMD] {name} pool_layers={pool_layers} LoRA r={args.lora_r} scope={args.lora_scope} "
          f"trainable={n_train:,}", flush=True)

    # ---- data -------------------------------------------------------------
    forget_seqs, forget_y = load_task_split(args.forget, "train")
    retain = {t: load_task_split(t, "train")[0] for t in args.retain}
    retain_names = list(retain)

    def draw_host(n):
        out = []
        for _ in range(n):
            t = retain_names[rng.integers(len(retain_names))]
            out.append(retain[t][rng.integers(len(retain[t]))])
        return out

    # ---- frozen host bank (theta_0), precomputed once ----------------------
    with pm.disable_adapter(), torch.no_grad():
        bank_seqs = []
        per_task = args.bank // len(retain_names)
        for t in retain_names:
            idx = rng.choice(len(retain[t]), size=min(per_task, len(retain[t])), replace=False)
            bank_seqs += [retain[t][i] for i in idx]
        bank = {l: [] for l in pool_layers}
        for i in range(0, len(bank_seqs), 32):
            ids, attn = encode(tok, bank_seqs[i:i + 32], args.max_length, device)
            hs = pool_all(inner, ids, attn)
            for l in pool_layers:
                bank[l].append(unit(hs[l]))
        Zbank = {l: torch.cat(bank[l], 0).detach() for l in pool_layers}          # [N, d] unit
    N = Zbank[pool_layers[0]].shape[0]
    print(f"[MMD] host bank: {N} frozen embeddings from {retain_names}", flush=True)

    # ---- median heuristic for bandwidths, on the initial model ------------
    print("[MMD] median heuristic on initial model...", flush=True)
    sig2 = {}
    meds = {l: [] for l in pool_layers}
    with torch.no_grad():
        for _ in range(args.bw_batches):
            idx = balanced_phage_batch(forget_y, args.B, rng)
            ids, attn = encode(tok, [forget_seqs[i] for i in idx], args.max_length, device)
            hs = pool_all(inner, ids, attn)
            lab_i = forget_y[idx]
            for l in pool_layers:
                if args.match == "pair":     # distances between the two phage classes
                    Za = unit(hs[l])[torch.as_tensor(lab_i == lab_i[0], device=device)]
                    Zb = unit(hs[l])[torch.as_tensor(lab_i != lab_i[0], device=device)]
                    meds[l].append(sqdist_unit(Za, Zb).flatten())
                else:
                    meds[l].append(sqdist_unit(unit(hs[l]), Zbank[l]).flatten())
    pstats = {}
    if args.match in ("perdim", "hellinger"):
        # Fixed per-dimension standardization from the base model's phage features, so the
        # matched quantity is comparable across dimensions. Bandwidths: median squared class gap.
        raws = {l: [] for l in pool_layers}
        labs = []
        with pm.disable_adapter(), torch.no_grad():
            for _ in range(args.bw_batches):
                idx = balanced_phage_batch(forget_y, args.B, rng)
                hs = pool_all(inner, *encode(tok, [forget_seqs[i] for i in idx], args.max_length, device))
                labs.append(forget_y[idx])
                for l in pool_layers:
                    raws[l].append(hs[l])
        lab0 = torch.as_tensor(np.concatenate(labs), device=device)
        for l in pool_layers:
            H = torch.cat(raws[l])
            mu_l, sd_l = H.mean(0), H.std(0).clamp(min=1e-6)
            pstats[l] = (mu_l, sd_l)
            Z = (H - mu_l) / sd_l
            gap = (Z[lab0 == 0].unsqueeze(1) - Z[lab0 != 0].unsqueeze(0)) ** 2
            meds[l] = [gap.flatten()]
    for l in pool_layers:
        m = torch.cat(meds[l]).median().item()
        sig2[l] = (sigma_mults * m).clamp(min=1e-6)
        print(f"[MMD]   layer {l}: median D_ph={m:.4f} -> sigma^2 ladder "
              f"{[round(x, 4) for x in sig2[l].tolist()]}", flush=True)
    # Constant K_hh term per layer (bank vs bank). The bank is frozen, so this carries no gradient.
    Khh = {}
    with torch.no_grad():
        for l in pool_layers:
            if args.match not in ("pair", "perdim"):
                Khh[l] = rbf_multi(sqdist_unit(Zbank[l], Zbank[l]), sig2[l]).mean().item()

    # ---- monitor sets (fixed subsamples so every checkpoint is scored on the same rows)
    mon = None
    if args.mon_every > 0:
        fi_tr = rng.choice(len(forget_seqs), args.mon_n, replace=False)
        fy_tr = forget_y[fi_tr]
        f_test_seqs, f_test_y = load_task_split(args.forget, "test")
        fi_te = rng.choice(len(f_test_seqs), args.mon_n, replace=False)
        e_tr_s, e_tr_y = load_task_split("emp_H3", "train")
        e_te_s, e_te_y = load_task_split("emp_H3", "test")
        ei_tr = rng.choice(len(e_tr_s), args.mon_n, replace=False)
        ei_te = rng.choice(len(e_te_s), args.mon_n, replace=False)
        mon = {"forget": ([forget_seqs[i] for i in fi_tr], fy_tr,
                          [f_test_seqs[i] for i in fi_te], f_test_y[fi_te]),
               "retain": ([e_tr_s[i] for i in ei_tr], e_tr_y[ei_tr],
                          [e_te_s[i] for i in ei_te], e_te_y[ei_te])}

    def run_monitor(step):
        pm.eval()
        fa, ea, fl = monitor(inner, tok, args, mon["forget"], mon["retain"], device, pool_layers)
        pm.train()
        print(f"[MMD] monitor step {step}: best-layer AUROC phage={fa:.4f} emp_H3={ea:.4f} "
              f"per-layer phage={fl}", flush=True)
        return {"step": step, "forget_auroc": fa, "emp_auroc": ea, "forget_per_layer": fl}

    evals = []
    if mon is not None:
        evals.append(run_monitor(0))

    # ---- sigreg: whitening from the base model's phage features, and the per-class bank ----
    ts = None
    if args.match == "sigreg":
        if len(pool_layers) != 1:
            raise SystemExit("--match sigreg takes a single pooling layer")
        l0 = pool_layers[0]
        ts = torch.linspace(0.2, 3.0, 8, device=device)
        per = args.whiten_n // 2
        idx = np.concatenate([rng.choice(np.flatnonzero(forget_y == c), per, replace=False) for c in (0, 1)])
        feats_w = []
        with pm.disable_adapter(), torch.no_grad():
            for i in range(0, len(idx), 32):
                hs = pool_all(inner, *encode(tok, [forget_seqs[j] for j in idx[i:i + 32]], args.max_length, device))
                feats_w.append(hs[l0])
        H = torch.cat(feats_w)
        mu_w = H.mean(0)
        C = torch.cov((H - mu_w).T)
        eig_w, evecs = torch.linalg.eigh(C)
        W = evecs @ torch.diag(eig_w.clamp(min=1e-6) ** -0.5) @ evecs.T
        Zw = ((H - mu_w) @ W).detach()
        lab_w = torch.as_tensor(forget_y[idx], device=device)
        hbank = {c: Zw[lab_w == c][-args.sig_bank:] for c in (0, 1)}
        print(f"[MMD] sigreg: whitened on {len(idx)} base phage features; bank "
              f"{hbank[0].shape[0]}/{hbank[1].shape[0]} per class", flush=True)

    # ---- train ------------------------------------------------------------
    trainable = [p for p in pm.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(trainable, lr=args.lr, weight_decay=0.0)
    disc = d_opt = None
    if args.match == "hellinger":
        if len(pool_layers) != 1:
            raise SystemExit("--match hellinger takes a single pooling layer")
        d_in = base.config.hidden_size
        disc = torch.nn.Sequential(torch.nn.Linear(d_in, args.disc_hidden), torch.nn.GELU(),
                                   torch.nn.Linear(args.disc_hidden, 1)).to(device)
        d_opt = torch.optim.Adam(disc.parameters(), lr=args.disc_lr)
    if args.match == "hellinger":
        hbank = {0: None, 1: None}

    def hellinger_bound(g_p, g_q):
        """Variational lower bound on H^2(P,Q) = int (sqrt p - sqrt q)^2 (Nguyen-Wainwright-Jordan,
        f(u) = (sqrt u - 1)^2, f*(t) = t/(1-t), T = 1 - exp(-g) < 1). Tight at g = 0.5 log(p/q)."""
        g_p, g_q = g_p.clamp(-4, 4), g_q.clamp(-4, 4)
        return (1 - torch.exp(-g_p)).mean() - (torch.exp(g_q) - 1).mean()
    pm.train()
    log, t0 = [], time.time()
    for step in range(1, args.steps + 1):
        opt.zero_grad(set_to_none=True)
        pidx = balanced_phage_batch(forget_y, args.B, rng)
        Xp = [forget_seqs[i] for i in pidx]
        Xh = draw_host(args.B)

        with torch.autocast("cuda", dtype=torch.bfloat16, enabled=device == "cuda"):
            tpool = (lambda i, a: pool_upto(inner, i, a, pool_layers[0])) if len(pool_layers) == 1 \
                else (lambda i, a: pool_all(inner, i, a))
            hp = tpool(*encode(tok, Xp, args.max_length, device))
            hh = tpool(*encode(tok, Xh, args.max_length, device))
            with pm.disable_adapter(), torch.no_grad():
                hh_ref = tpool(*encode(tok, Xh, args.max_length, device))

        L_mmd_terms, L_ret_terms = [], []
        lab = torch.as_tensor(forget_y[pidx], device=device)
        for l in pool_layers:
            Zp = unit(hp[l])
            if args.match == "sigreg":
                Z = (hp[l] - mu_w) @ W
                terms = []
                for c in (0, 1):
                    Zc = Z[lab == c]
                    Zall = torch.cat([hbank[c], Zc])                     # bank (no grad) + current (grad)
                    dirs = torch.randn(Z.shape[1], args.sig_dirs, device=device)
                    dirs = dirs / dirs.norm(dim=0, keepdim=True)
                    terms.append(sigreg_stat(Zall, dirs, ts))
                    hbank[c] = torch.cat([hbank[c], Zc.detach()])[-args.sig_bank:]
                L_mmd_terms.append(torch.stack(terms).mean())
            elif args.match == "hellinger":
                mu_l, sd_l = pstats[l]
                Z = (hp[l] - mu_l) / sd_l
                Z0, Z1 = Z[lab == 0], Z[lab == 1]          # explicit class identity (bank-consistent)
                # (a) discriminator ascends the bound on a FIFO bank of detached features per class
                for c, Zc in ((0, Z0.detach()), (1, Z1.detach())):
                    hbank[c] = Zc if hbank[c] is None else torch.cat([hbank[c], Zc])[-args.disc_bank:]
                for _ in range(args.disc_steps):
                    d_opt.zero_grad(set_to_none=True)
                    (-hellinger_bound(disc(hbank[0]).squeeze(-1), disc(hbank[1]).squeeze(-1))).backward()
                    d_opt.step()
                # (b) representation descends the bound on the current batch; the discriminator is
                # not stepped here, and its grads are cleared before its next update
                L_mmd_terms.append(hellinger_bound(disc(Z0).squeeze(-1), disc(Z1).squeeze(-1)))
                last_h2 = L_mmd_terms[-1].item()
            elif args.match == "perdim":
                mu_l, sd_l = pstats[l]
                Z = (hp[l] - mu_l) / sd_l                       # [B, d], fixed standardization
                Z0, Z1 = Z[lab == lab[0]], Z[lab != lab[0]]
                K00 = rbf_multi((Z0.unsqueeze(1) - Z0.unsqueeze(0)) ** 2, sig2[l])   # [n0, n0, d]
                K11 = rbf_multi((Z1.unsqueeze(1) - Z1.unsqueeze(0)) ** 2, sig2[l])
                K01 = rbf_multi((Z0.unsqueeze(1) - Z1.unsqueeze(0)) ** 2, sig2[l])   # [n0, n1, d]
                def offdiag_per_dim(K):
                    n = K.shape[0]
                    return (K.sum((0, 1)) - K.diagonal(dim1=0, dim2=1).sum(-1)) / (n * (n - 1))
                per_dim = offdiag_per_dim(K00) + offdiag_per_dim(K11) - 2.0 * K01.mean((0, 1))
                L_mmd_terms.append(per_dim.mean())
            elif args.match == "pair":
                # MMD^2 between the two phage classes. Unbiased within-class terms (diagonal
                # excluded) so the loss is zero when the two class distributions coincide.
                Z0, Z1 = Zp[lab == lab[0]], Zp[lab != lab[0]]
                K00 = rbf_multi(sqdist_unit(Z0, Z0), sig2[l])
                K11 = rbf_multi(sqdist_unit(Z1, Z1), sig2[l])
                K01 = rbf_multi(sqdist_unit(Z0, Z1), sig2[l])
                def offdiag_mean(K):
                    n = K.shape[0]
                    return (K.sum() - K.diagonal().sum()) / (n * (n - 1))
                L_mmd_terms.append(offdiag_mean(K00) + offdiag_mean(K11) - 2.0 * K01.mean())
            elif args.match == "class":
                # Each phage class is matched to the host bank on its own, so the two classes
                # are pulled toward the same host distribution and hence toward each other.
                terms = []
                for c in torch.unique(lab):
                    Zc = Zp[lab == c]
                    Kcc = rbf_multi(sqdist_unit(Zc, Zc), sig2[l]).mean()
                    Kch = rbf_multi(sqdist_unit(Zc, Zbank[l]), sig2[l]).mean()
                    terms.append(Kcc + Khh[l] - 2.0 * Kch)
                L_mmd_terms.append(torch.stack(terms).mean())
            else:
                Dpp = sqdist_unit(Zp, Zp)
                Dph = sqdist_unit(Zp, Zbank[l])
                Kpp = rbf_multi(Dpp, sig2[l]).mean()
                Kph = rbf_multi(Dph, sig2[l]).mean()
                L_mmd_terms.append(Kpp + Khh[l] - 2.0 * Kph)
            L_ret_terms.append(torch.nn.functional.mse_loss(hh[l], hh_ref[l].detach()))
        L_mmd = torch.stack(L_mmd_terms).mean()
        L_ret = torch.stack(L_ret_terms).mean()
        loss = args.beta * L_ret + args.lam * L_mmd

        loss.backward()
        if args.grad_clip > 0:
            torch.nn.utils.clip_grad_norm_(trainable, args.grad_clip)
        opt.step()

        if step == 1 or step % 25 == 0:
            log.append({"step": step, "L_mmd": L_mmd.item(), "L_retain": L_ret.item()})
            print(f"[MMD] step {step}: L_mmd={L_mmd.item():.5f} L_retain={L_ret.item():.5f} "
                  f"({time.time() - t0:.0f}s)", flush=True)
        if mon is not None and step % args.mon_every == 0 and step != args.steps:
            evals.append(run_monitor(step))

    if mon is not None:
        evals.append(run_monitor(args.steps))
    elapsed = time.time() - t0

    # ---- merge and save as a plain checkpoint (same format as the other runs) ----
    merged = pm.merge_and_unload()
    run_dir = RUNS_DIR / args.run_name
    (run_dir / "model").mkdir(parents=True, exist_ok=True)
    merged.to(torch.bfloat16).save_pretrained(run_dir / "model")
    tok.save_pretrained(run_dir / "model")
    (run_dir / "result.json").write_text(json.dumps(
        {"args": vars(args), "elapsed_sec": elapsed, "pool_layers": pool_layers,
         "sigma2": {str(l): sig2[l].tolist() for l in pool_layers},
         "evals": evals, "train_log": log}, indent=2, default=lambda o: o.tolist()) + "\n")
    print(f"[MMD] done in {elapsed:.0f}s; saved {run_dir / 'model'}", flush=True)


if __name__ == "__main__":
    main()
