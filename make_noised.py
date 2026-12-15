"""Write a shrink-and-perturbed copy of a checkpoint, for use as a distillation STUDENT.

theta <- alpha * theta + (1 - alpha) * eps,  eps ~ N(0, rms(theta)^2), per tensor.
Reuses undo_distill.shrink_and_perturb so the noise is identical to the UNDO arms'.

WHY A SEPARATE SCRIPT. undo_distill.py couples noise to ITS distillation objective (KL to the
teacher's logits), which is the objective that took undo_a100 from 3% to 92%: matching a
competent DNA model's outputs rebuilds phage, because phage separability is a by-product of DNA
competence. Here the noised model is handed to unlearn_randlabel.py instead, to be pulled toward
a REPRESENTATION with the forget variance removed.

Embeddings are skipped, as in UNDO: re-randomising the token table forces the student to relearn
the tokenizer rather than the task, and mean-pooled embeddings of any injective table keep
composition signal anyway (random-init reads 0.865 at layer 0 against a base of 0.889).
"""
from __future__ import annotations
import argparse, json, torch
from transformers import AutoModelForCausalLM, AutoTokenizer
from common import MODELS, record_provenance
from undo_distill import shrink_and_perturb

ap = argparse.ArgumentParser()
ap.add_argument("--model", default="100M")
ap.add_argument("--source", default=None, help="checkpoint dir; default the pretrained base")
ap.add_argument("--alpha", type=float, required=True)
ap.add_argument("--seed", type=int, default=0)
ap.add_argument("--out", required=True)
a = ap.parse_args()
record_provenance("make_noised.py", a)

src = a.source or MODELS[a.model]
tok = AutoTokenizer.from_pretrained(src, trust_remote_code=True)
m = AutoModelForCausalLM.from_pretrained(src, dtype=torch.float32,
                                         trust_remote_code=True).to("cuda").eval()
state = {n: p.detach().clone() for n, p in m.named_parameters()}
touched, total = shrink_and_perturb(m, state, a.alpha, a.seed)
drift = sum(float((p.detach() - state[n]).norm() ** 2) for n, p in m.named_parameters()) ** 0.5
base = sum(float(t.norm() ** 2) for t in state.values()) ** 0.5
print(f"[noise] alpha={a.alpha} touched {touched:,}/{total:,} params; "
      f"|dTheta|/|Theta| = {drift / base:.4f}", flush=True)
m.to(torch.bfloat16).save_pretrained(a.out)
tok.save_pretrained(a.out)
json.dump({"source": src, "alpha": a.alpha, "seed": a.seed, "touched": touched,
           "total": total, "drift_rel": drift / base}, open(f"{a.out}/noise_info.json", "w"),
          indent=2)
print(f"[noise] saved {a.out}", flush=True)
