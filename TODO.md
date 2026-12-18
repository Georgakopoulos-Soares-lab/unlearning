# TODO — REGEDIT / erasure line

## 1. Re-run `rel_hvb5_gc` (500M, forget = `hvue_big`)
Stopped 12-17 12:40 after 1 h 26 m, partway through layer 1 of 14. **Nothing was saved** —
`regedit_layerwise.py` only calls `save_pretrained` after the whole layer loop, so there is no
partial checkpoint and the restart is from scratch.

Command (from `run_hvb5.sh`):

    ../.venv/bin/python regedit_layerwise.py --model 500M --forget hvue_big \
      --fit-outside-scorer --n 30000 --probe-n 20000 --n-eval 4000 --n-reg-forget 2000 \
      --min-gain 0.002 --max-inner 10 --ridge 1e-6 --recapture-top \
      --floor-csv results/probe_hvb_GenomeOcean-500M_randinit_s0.csv \
      --out runs/rel_hvb5_gc/model

Then score with `MODEL=500M BASE=GenomeOcean-500M RANDINIT=GenomeOcean-500M_randinit_s0
FRONTIER=FRONTIER_HVUE_BIG_500M.tsv ./evalall.sh`.

Budget: ~3.6 h per inner round (56,000 sequences captured per round vs 47,500 for the phage run),
14 layers. Needs ~40 GB free disk and an uncontended GPU — note that another session's waiter
(`mmdpair_100M_L12`) took the GPU within 30 s of this run exiting.

## 2. Stopping epsilon in `regedit_layerwise.py`
`while trail[-1][0] > target` has no tolerance band, so a round whose gain `--min-gain` will
reject still costs a full ~3 h recapture. L14 burned round 7 this way (0.758 -> 0.756 against a
target of 0.757). Agreed patch, at the end of the recapture branch:

    if trail[-1][0] <= target + (args.min_gain or 0.0):
        break
    continue

## 3. Recapture recomputes W-independent invariants
On the top block only the RMSNorm gain `g` changes between rounds; `G`, `HR`, `H1`, `mr`, `mH`
are all independent of `W`. The post-bisect recapture currently redoes all of them. Caching the
invariants and refreshing only `g` would cut most of the recapture cost.

## 4. `rel_hvb_sp` L12 is still an unverified top-block value
The original recapture is gated behind `rounds < args.max_inner`, so a layer that exhausts its
budget skips verification. `rel_hvb_sp` hit `--max-inner 10`; its editor-vs-scorer diff is +0.024.
Small enough that it changes no verdict, but it is the last soft spot in the published tables.
Fix is either to lift the gate or to redo L12 from the edited checkpoint, as was done for
`rel_ho5_gc` L14.

## 5. `ok_layers` eligibility filter still reads the test column
`frontier_all.py`'s base-floor gap filter uses the reported (`auroc`) column rather than
`dev_auroc`. Defensible — the gap is a property of two fixed reference models, not of the edited
run — but it is the one place test values still touch layer selection.

## 6. Orphaned files, safe to delete (~3.6 GB)
`features/GenomeOcean-100M_f`, `features/GenomeOcean-100M_randinit_s0_f`, `runs/hvn_saliency.pt` —
unused since the `dsw_*_f` and `hvn_*` deletions.

## 7. Stale branches
`origin/regedit-erasure` is at `07de920`, 2 behind. Local `master` is 15 behind
`origin/genomeocean-bench`.
