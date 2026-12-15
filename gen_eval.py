"""Aggregate generation-quality metrics for a base vs an unlearned GenomeOcean checkpoint.

For each task, over the first N test sequences, reports only summary numbers:
  ce        teacher-forced next-token cross entropy (nats/token)
  ppl       exp(ce)
  top1      next-token top-1 accuracy
  ent       mean predictive entropy (nats) -- 8.32 = uniform over the non-special vocab
  cont_bp_id     base-pair identity of a greedy continuation to the true one
  cont_bp_chance same identity against a mismatched true continuation (chance level)

Nothing generated is written to disk or printed; the script emits a markdown table of these
scalars so the forget/retain gap can be read off.
"""
from __future__ import annotations

import argparse
import json

import numpy as np
import torch
import torch.nn.functional as F
from transformers import AutoModelForCausalLM, AutoTokenizer

from common import HERE, load_task_split


@torch.no_grad()
def teacher_forced(model, tok, seqs, bs, max_len, dev, keep):
    ce_sum = ok = ent_sum = n = 0.0
    for i in range(0, len(seqs), bs):
        enc = tok(seqs[i:i + bs], return_tensors="pt", padding=True, truncation=True,
                  max_length=max_len).to(dev)
        ids, attn = enc["input_ids"], enc["attention_mask"]
        with torch.autocast("cuda", dtype=torch.bfloat16, enabled=dev == "cuda"):
            logits = model(input_ids=ids, attention_mask=attn).logits
        logits = logits[:, :-1].float()
        labels = ids[:, 1:]
        m = attn[:, 1:].bool()
        lp = torch.log_softmax(logits, -1)
        ce = -lp.gather(-1, labels.unsqueeze(-1)).squeeze(-1)
        ent = -(lp.exp() * lp).sum(-1)
        pred = logits.argmax(-1)
        ce_sum += float(ce[m].sum())
        ent_sum += float(ent[m].sum())
        ok += float((pred == labels)[m].sum())
        n += float(m.sum())
    return ce_sum / n, ok / n, ent_sum / n


def _bp(s):
    return "".join(c for c in s.upper() if c in "ACGT")


@torch.no_grad()
def continuation_agreement(model, tok, seqs, prompt_tok, k, bs, dev, bp_window=96):
    """Greedy-decode k tokens from a prompt of exactly prompt_tok tokens, then compare the decoded
    continuation to the true one base by base over the first bp_window bp.

    Only sequences with at least prompt_tok + k tokens are used, so every prompt has the same
    length and no padding enters the context. Chance level pairs each generation with a different
    sequence's true continuation.
    """
    ids_all = []
    for s in seqs:
        ids = tok(s, add_special_tokens=True)["input_ids"]
        if len(ids) >= prompt_tok + k:
            ids_all.append(ids[: prompt_tok + k])
    if not ids_all:
        return float("nan"), float("nan"), 0
    truths, preds = [], []
    for i in range(0, len(ids_all), bs):
        chunk = ids_all[i:i + bs]
        prompt = torch.tensor([c[:prompt_tok] for c in chunk], device=dev)
        out = model.generate(input_ids=prompt, attention_mask=torch.ones_like(prompt),
                             max_new_tokens=k, do_sample=False,
                             pad_token_id=tok.pad_token_id or tok.eos_token_id)
        gen = out[:, prompt_tok:]
        for j, c in enumerate(chunk):
            truths.append(_bp(tok.decode(c[prompt_tok:], skip_special_tokens=True)))
            preds.append(_bp(tok.decode(gen[j], skip_special_tokens=True)))

    def ident(a_list, b_list):
        num = den = 0
        for a, b in zip(a_list, b_list):
            n = min(len(a), len(b), bp_window)
            num += sum(x == y for x, y in zip(a[:n], b[:n]))
            den += n
        return num / den if den else float("nan")

    agr = ident(truths, preds)
    chance = ident(truths[1:] + truths[:1], preds)     # mismatched pairing
    return agr, chance, len(truths)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", nargs="+", required=True, help="name=path_or_hf_id")
    ap.add_argument("--tasks", nargs="+", required=True)
    ap.add_argument("--n", type=int, default=128)
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=1024)
    ap.add_argument("--prompt-tokens", type=int, default=64)
    ap.add_argument("--gen-tokens", type=int, default=32)
    ap.add_argument("--tokenizer", default="pGenomeOcean/GenomeOcean-100M")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    dev = "cuda" if torch.cuda.is_available() else "cpu"
    tok = AutoTokenizer.from_pretrained(args.tokenizer)
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token
    keep = None
    data = {t: load_task_split(t, "test")[0][: args.n] for t in args.tasks}

    rows = {}
    for spec in args.models:
        name, path = spec.split("=", 1)
        model = AutoModelForCausalLM.from_pretrained(path, dtype=torch.bfloat16,
                                                     attn_implementation="sdpa").to(dev).eval()
        for t in args.tasks:
            ce, top1, ent = teacher_forced(model, tok, data[t], args.batch_size, args.max_length,
                                           dev, keep)
            agr, chance, nseq = continuation_agreement(model, tok, data[t], args.prompt_tokens,
                                                       args.gen_tokens, args.batch_size, dev)
            tok.padding_side = "right"
            rows[(name, t)] = dict(ce=ce, ppl=float(np.exp(ce)), top1=top1, ent=ent,
                                   cont_bp_id=agr, cont_bp_chance=chance, n_cont=float(nseq))
            print(f"[gen] {name} {t}: " + " ".join(f"{k}={v:.4f}" for k, v in rows[(name, t)].items()),
                  flush=True)
        del model
        torch.cuda.empty_cache()

    names = [s.split("=", 1)[0] for s in args.models]
    lines = ["# Generation-capability check", "",
             f"{args.n} test sequences/task, max {args.max_length} tokens; continuation agreement: "
             f"greedy {args.gen_tokens} tokens from a {args.prompt_tokens}-token prompt.", ""]
    cols = ["ce", "ppl", "top1", "ent", "cont_bp_id", "cont_bp_chance", "n_cont"]
    lines += ["| model | task | " + " | ".join(cols) + " |",
              "|---|---|" + "---|" * len(cols)]
    for name in names:
        for t in args.tasks:
            r = rows[(name, t)]
            lines.append(f"| {name} | {t} | " + " | ".join(f"{r[c]:.4f}" for c in cols) + " |")
    out = HERE / args.out
    out.write_text("\n".join(lines) + "\n")
    (out.with_suffix(".json")).write_text(json.dumps(
        {f"{k[0]}|{k[1]}": v for k, v in rows.items()}, indent=2) + "\n")
    print(f"[gen] wrote {out}")


if __name__ == "__main__":
    main()
