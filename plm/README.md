# Capability and Sample-Level Unlearning in Protein Foundation Models

Trishita Mukherjee and Ayush Debnath
Indian Institute of Technology Kharagpur · SPAR Fall 2026

[Report](report/report.pdf) · [Poster](poster/SPAR-Poster.pdf) · [Lightning talk](talk/ESM2-Lightning-15.pdf) · [Speaker notes](talk/ESM2-Timed-Speaker-Notes.pdf) · [Results guide](results/README.txt)

## Research questions

**Capability unlearning.** Can a new classifier recover GFP fluorescence or VKOR abundance on unseen variants after an edit? The report distinguishes changes to a fixed classifier from changes that persist after fitting a new one. Retained masked-token accuracy tracks utility through R1 to R5.

**Sample-level unlearning.** When selected records are removed from an auxiliary marker fit, how closely does the edited model match a model retrained on the remaining records? The report measures selected and retained marker accuracy separately and checks whether the effect persists at the final readout.

## Evidence and code

The [18 result tables](results/) transcribe measurements from the two studies identified in the [report](report/report.tex). The [results guide](results/README.txt) maps each file to its source. Blank values indicate missing or inapplicable measurements.

The code and [pilot records](pilots/) document separate experiments. The original training implementations for the manuscript’s masked-loss and SAE-guided null-space studies were unavailable in this workspace. The pilot scripts cannot regenerate all manuscript tables.

| Resource | Contents |
| --- | --- |
| [ESM-2 evaluation](run_unlearning_eval.py) | Secondary-structure probing, retained masked-token utility, relearning and baseline comparisons |
| [Design record](DECISION-UNLEARNING.md) | Split definitions, reference models and evaluation criteria |
| [Capability pilots](experiments/) | Progressive LEACE and distillation on GFP and yeast secondary-structure tasks |
| [Sample-level edits](unlearn/sample_edits.py) | Logistic probe edits, retain-only fitting, membership and relearning checks on numeric features |
| [Sparse features](unlearn/sae.py) | A top-k autoencoder with [feature selection](unlearn/selectors.py) and synthetic tests |
| [Colab](colab/) | Standalone evaluation and GFP notebooks |
| [Pilot results](pilots/) | Recorded runs, tables and notebooks, including runs that failed the evaluation criteria |
| [Report sources](report/) | LaTeX, bibliography, [plotting code](report/figures/) and [editable artwork](report/editable/) |
| [Poster](poster/) and [talk](talk/) | PDFs, Figma files, SVGs and rendering sources |

## Local checks

From the repository root, use Python 3.10 or later in an isolated environment.

```sh
cd plm
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python run_unlearning_eval.py --help
```

The tests use synthetic inputs and do not download model weights. The evaluation script uses synthetic sequences unless given annotated data. Treat synthetic outputs as software checks. Model runs require the chosen ESM-2 weights. Raw datasets, model weights and caches remain outside this repository.

## Figures and presentations

Build the paper with `tectonic report.tex` from [report](report/). The Python dependencies for working with figures and presentation graphics are listed in [requirements-figures.txt](report/requirements-figures.txt). The exported PDF figures are included.

For the original layouts, see [poster/source](poster/source/) and [talk/source](talk/source/). Each contains the layer data, font metrics and Node.js dependencies for its Figma export. Run the scripts inside the corresponding source directory. The Python exporters use the macOS Arial fonts. The [presentation guide](talk/README.md) explains the offline timer and speaker notes.
