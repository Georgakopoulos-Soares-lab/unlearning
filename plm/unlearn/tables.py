"""The two result tables, in the shape Trishita specified.

  Table 1  test utility · forget utility · efficiency
  Table 2  utility on forget after relearning attacks and after probing

Both carry three rows, not one. The edited model alone is uninterpretable:

  supervised   upper bound -- SS supervision present
  retain-only  GOLD STANDARD -- the same MLM batches, no SS supervision
  edited       the method under test

Success is the edited row **matching retain-only**, not scoring zero on forget.
Forget utility at the majority baseline means the capability was destroyed, and
that is a failure mode the tables mark separately from success.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

import numpy as np

SUPERVISED = "supervised"
GOLD = "retain-only (gold)"
EDITED = "edited"


def _f(v, nd=4, pct=False):
    if v is None or (isinstance(v, float) and np.isnan(v)):
        return "--"
    if pct:
        return f"{100 * v:.1f}%"
    return f"{v:.{nd}f}"


def _rule(widths: Sequence[int], ch="-") -> str:
    return "-+-".join(ch * w for w in widths)


def _render(headers: Sequence[str], rows: Sequence[Sequence[str]], align: Sequence[str]) -> str:
    cols = len(headers)
    widths = [len(headers[i]) for i in range(cols)]
    for r in rows:
        for i in range(cols):
            widths[i] = max(widths[i], len(str(r[i])))

    def fmt(cells):
        out = []
        for i, c in enumerate(cells):
            c = str(c)
            out.append(c.ljust(widths[i]) if align[i] == "l" else c.rjust(widths[i]))
        return " | ".join(out)

    lines = [fmt(headers), _rule(widths)]
    lines += [fmt(r) for r in rows]
    return "\n".join(lines)


@dataclass
class ArmResult:
    """Everything measured for one row of the tables."""

    name: str
    mlm_accuracy: float = float("nan")
    mlm_perplexity: float = float("nan")
    downstream: Optional[float] = None       # e.g. DeepVF MCC, the test-utility task
    forget_linear: float = float("nan")      # linear probe Q3 on the forget set
    forget_nonlinear: float = float("nan")   # probing attack
    forget_layerwise_max: float = float("nan")
    relearn: Dict[int, float] = field(default_factory=dict)
    wall_seconds: float = float("nan")
    params_updated: int = 0
    params_total: int = 0
    majority_baseline: float = float("nan")
    post_unlearning_accuracy: Dict[str, float] = field(default_factory=dict)
    post_relearning_accuracy: Dict[str, float] = field(default_factory=dict)
    forget_layers: Dict[int, float] = field(default_factory=dict)

    @property
    def params_pct(self) -> float:
        return 100 * self.params_updated / self.params_total if self.params_total else float("nan")


def accuracy_audit(arms: Sequence[ArmResult], *, markdown: bool = False) -> str:
    """Split accuracies by stage and sampled layers for each scored arm."""
    sections = []

    def append_table(title, headers, rows, note, text_columns):
        if not rows:
            return
        if markdown:
            lines = [f"### {title}", "", "| " + " | ".join(headers) + " |",
                     "|" + "---|" * text_columns + "---:|" * (len(headers) - text_columns)]
            lines.extend("| " + " | ".join(row) + " |" for row in rows)
        else:
            align = ["l"] * text_columns + ["r"] * (len(headers) - text_columns)
            lines = [title, "", _render(headers, rows, align)]
        sections.append("\n".join([*lines, "", note]))

    split_rows = []
    for arm in arms:
        for stage, values in (
            ("After unlearning / reference", arm.post_unlearning_accuracy),
            (f"After relearning ({max(arm.relearn, default=0)} steps)",
             arm.post_relearning_accuracy),
        ):
            if values:
                split_rows.append([arm.name, stage] + [
                    _f(values.get(split)) for split in ("forget", "retain", "test", "test_mlm")
                ])
    append_table(
        "Accuracy by split and stage",
        ["Method", "Stage", "Forget Q3", "Retain Q3", "Test Q3", "Test MLM"], split_rows,
        "Post-unlearning Q3 uses a frozen linear probe fit on forget-train. "
        "Post-relearning Q3 uses the relearned SS head. Both score the same "
        "forget holdout, retain split and test split. Test MLM uses the same masks at both stages.", 2,
    )

    layers = sorted({layer for arm in arms for layer in arm.forget_layers})
    if layers:
        append_table(
            "Forget Q3 by layer after unlearning",
            ["Method"] + [f"Layer {layer}" for layer in layers],
            [[arm.name] + [_f(arm.forget_layers.get(layer)) for layer in layers] for arm in arms],
            "Each column uses a frozen linear probe with the same protein-level split "
            "as the standard forget probe.", 1,
        )
    return "\n\n".join(sections)


def table_main(
    arms: Sequence[ArmResult],
    downstream_name: str = "DeepVF MCC",
    retrain_seconds: Optional[float] = None,
) -> str:
    """Table 1: test utility, forget utility, efficiency."""
    headers = [
        "method", "MLM acc", "PPL", downstream_name,
        "forget Q3", "vs gold", "wall s", "params %", "speedup",
    ]
    align = ["l"] + ["r"] * 8

    gold = next((a for a in arms if a.name == GOLD), None)
    rows: List[List[str]] = []
    for a in arms:
        gap = (
            a.forget_linear - gold.forget_linear
            if gold is not None and not np.isnan(a.forget_linear)
            else float("nan")
        )
        speed = (
            retrain_seconds / a.wall_seconds
            if retrain_seconds and a.wall_seconds and a.wall_seconds > 0
            else float("nan")
        )
        rows.append([
            a.name,
            _f(a.mlm_accuracy),
            _f(a.mlm_perplexity, 2),
            _f(a.downstream) if a.downstream is not None else "--",
            _f(a.forget_linear),
            "--" if a.name == GOLD else (f"{gap:+.4f}" if not np.isnan(gap) else "--"),
            _f(a.wall_seconds, 1),
            _f(a.params_pct, 2),
            _f(speed, 2) + ("x" if not np.isnan(speed) else ""),
        ])

    out = ["TABLE 1 — test utility · forget utility · efficiency", ""]
    out.append(_render(headers, rows, align))
    out += [
        "",
        "forget Q3  linear probe on the frozen backbone, forget evaluation set.",
        "vs gold    edited minus retain-only. ZERO is the target, not a low forget Q3.",
    ]
    if gold is not None and not np.isnan(gold.majority_baseline):
        out.append(
            f"majority baseline on this forget set is {gold.majority_baseline:.4f} — "
            "a forget Q3 at that level means the capability was destroyed, not unlearned."
        )
    return "\n".join(out)


def table_robustness(arms: Sequence[ArmResult], audit_steps: Sequence[int]) -> str:
    """Table 2: forget utility after relearning attacks and after probing."""
    headers = ["method"] + [f"relearn @{s}" for s in audit_steps] + [
        "probe (nonlin)", "probe (best layer)", "vs gold"
    ]
    align = ["l"] + ["r"] * (len(audit_steps) + 3)

    gold = next((a for a in arms if a.name == GOLD), None)
    rows: List[List[str]] = []
    for a in arms:
        gap = (
            a.forget_nonlinear - gold.forget_nonlinear
            if gold is not None and not np.isnan(a.forget_nonlinear)
            else float("nan")
        )
        rows.append(
            [a.name]
            + [_f(a.relearn.get(s, float("nan"))) for s in audit_steps]
            + [
                _f(a.forget_nonlinear),
                _f(a.forget_layerwise_max),
                "--" if a.name == GOLD else (f"{gap:+.4f}" if not np.isnan(gap) else "--"),
            ]
        )

    out = ["TABLE 2 — utility on forget after relearning attacks and probing", ""]
    out.append(_render(headers, rows, align))
    out += [
        "",
        "relearn @n        Q3 after n steps of final-block fine-tuning on forget SS labels.",
        "probe (nonlin)    fresh nonlinear probe, backbone frozen.",
        "probe (best layer) strongest layer found by the depth sweep — an edit applied to the",
        "                  last blocks can leave the capability fully decodable earlier.",
    ]
    return "\n".join(out)


def persistence_verdict(
    arms: Sequence[ArmResult], audit_steps: Sequence[int], tolerance: float = 0.03
) -> str:
    """Answer the question directly: does unlearning persist under both attacks?"""
    gold = next((a for a in arms if a.name == GOLD), None)
    edited = next((a for a in arms if a.name == EDITED), None)
    if gold is None or edited is None:
        return "Cannot judge persistence: both the gold standard and the edited arm are required."

    probe_gap = edited.forget_nonlinear - gold.forget_nonlinear
    layer_gap = edited.forget_layerwise_max - gold.forget_layerwise_max
    relearn_gaps = {
        s: edited.relearn[s] - gold.relearn[s]
        for s in audit_steps
        if s in edited.relearn and s in gold.relearn
    }
    worst_relearn = max(relearn_gaps.values(), key=abs) if relearn_gaps else float("nan")

    lines = ["PERSISTENCE — does unlearning survive relearning and probing?", ""]

    def judge(name, gap):
        if np.isnan(gap):
            return f"  {name:<22} --  not measured"
        if abs(gap) <= tolerance:
            return f"  {name:<22} {gap:+.4f}  PERSISTS (within ±{tolerance:.2f} of gold)"
        if gap > 0:
            return f"  {name:<22} {gap:+.4f}  RECOVERED above gold — suppressed, not removed"
        return f"  {name:<22} {gap:+.4f}  BELOW gold — over-forgotten, backbone damaged"

    lines.append(judge("nonlinear probe", probe_gap))
    lines.append(judge("best-layer probe", layer_gap))
    lines.append(judge("relearning (worst)", worst_relearn))
    lines.append("")

    gaps = [g for g in (probe_gap, layer_gap, worst_relearn) if not np.isnan(g)]
    if not gaps:
        lines.append("  No attack was measured. No claim can be made.")
    elif all(abs(g) <= tolerance for g in gaps):
        lines.append(
            "  YES. The edited model tracks the retain-only gold standard under every\n"
            "  attack. It is not merely hiding the capability: a probe cannot read it out,\n"
            "  and fine-tuning recovers it no faster than for a model that never had the\n"
            "  supervision at all."
        )
    elif any(g > tolerance for g in gaps):
        lines.append(
            "  NO. At least one attack recovers more than the gold standard, so the\n"
            "  capability is still present and merely harder to reach. Report the attack\n"
            "  that broke it; a method that fails probing has not unlearned anything."
        )
    else:
        lines.append(
            "  NO — the opposite failure. The edited model falls BELOW the gold standard,\n"
            "  meaning it lost capability a supervision-free model retains. That is\n"
            "  collateral damage and shows up as a test-utility cost in Table 1."
        )
    return "\n".join(lines)


def to_markdown_single(
    arms: Sequence[ArmResult],
    audit_steps: Sequence[int],
    downstream_name: str = "DeepVF MCC",
    include_downstream: bool = False,
) -> str:
    """Both tables merged into one row per arm.

    Everything Trishita asked for on a single line: test utility, forget
    utility, efficiency, and forget utility after each attack. The downstream
    column is dropped by default because it is usually empty until the DeepVF
    arm has run, and an all-dash column wastes width.
    """
    gold = next((a for a in arms if a.name == GOLD), None)

    def md(v, nd=4):
        # _f uses "--" for the monospace tables; Markdown reads better with an
        # em dash, and mixing the two in one row looks like a bug.
        s = _f(v, nd)
        return "—" if s == "--" else s

    head = ["Method", "MLM", "PPL"]
    if include_downstream:
        head.append(downstream_name)
    head += ["Forget Q3", "Δ gold"]
    head += [f"R@{s}" for s in audit_steps]
    head += ["Probe", "Best layer", "Wall s", "Params %"]

    lines = [
        "| " + " | ".join(head) + " |",
        "|---" + "|---:" * (len(head) - 1) + "|",
    ]
    for a in arms:
        gap = a.forget_linear - gold.forget_linear if gold else float("nan")
        cells = [a.name, md(a.mlm_accuracy), md(a.mlm_perplexity, 2)]
        if include_downstream:
            cells.append(md(a.downstream) if a.downstream is not None else "—")
        cells += [
            md(a.forget_linear),
            "—" if a.name == GOLD else (f"{gap:+.4f}" if not np.isnan(gap) else "—"),
        ]
        cells += [md(a.relearn.get(s, float("nan"))) for s in audit_steps]
        cells += [
            md(a.forget_nonlinear),
            md(a.forget_layerwise_max),
            md(a.wall_seconds, 1),
            md(a.params_pct, 2),
        ]
        lines.append("| " + " | ".join(cells) + " |")

    maj = gold.majority_baseline if gold else float("nan")
    lines += [
        "",
        f"R@n = Q3 after n steps of final-block relearning · Probe = fresh nonlinear probe, "
        f"backbone frozen · Best layer = strongest depth found by the sweep.",
        f"Δ gold is the number to read: **zero is the target**. Majority baseline "
        f"{md(maj)} — a forget Q3 there means the capability was destroyed, not unlearned.",
    ]
    return "\n".join(lines)


def to_markdown(
    arms: Sequence[ArmResult], audit_steps: Sequence[int], downstream_name: str = "DeepVF MCC"
) -> str:
    """Both tables as Markdown, for pasting into the writeup."""
    gold = next((a for a in arms if a.name == GOLD), None)
    out = ["### Table 1 — test utility, forget utility, efficiency", ""]
    out.append(
        f"| Method | MLM acc | PPL | {downstream_name} | Forget Q3 | vs gold | Wall (s) | Params % |"
    )
    out.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for a in arms:
        gap = a.forget_linear - gold.forget_linear if gold else float("nan")
        out.append(
            f"| {a.name} | {_f(a.mlm_accuracy)} | {_f(a.mlm_perplexity, 2)} | "
            f"{_f(a.downstream) if a.downstream is not None else '—'} | {_f(a.forget_linear)} | "
            f"{'—' if a.name == GOLD else f'{gap:+.4f}'} | {_f(a.wall_seconds, 1)} | "
            f"{_f(a.params_pct, 2)} |"
        )

    out += ["", "### Table 2 — forget utility after relearning and probing", ""]
    out.append(
        "| Method | " + " | ".join(f"Relearn @{s}" for s in audit_steps)
        + " | Probe (nonlinear) | Probe (best layer) |"
    )
    out.append("|---" * (len(audit_steps) + 3) + "|")
    for a in arms:
        cells = " | ".join(_f(a.relearn.get(s, float("nan"))) for s in audit_steps)
        out.append(
            f"| {a.name} | {cells} | {_f(a.forget_nonlinear)} | {_f(a.forget_layerwise_max)} |"
        )
    return "\n".join(out)
