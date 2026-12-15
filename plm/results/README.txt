Capability and Sample-Level Unlearning in Protein Foundation Models
Data accompanying the SPAR paper by Trishita Mukherjee and Ayush Debnath

All measurements come from the supplied manuscripts. C and S refer to the capability and sample-level tables in the source studies. Column names ending in pct use percentages. AUROC, fractional balanced accuracy, micro-F1 and Spearman correlations retain their source scales. Blank fields and dashes indicate unavailable or inapplicable measurements. They never stand for a measured zero.

00   Retained masked-token accuracy at R1 through R5. C05, C29 and C40. GFP and VKOR are after replay. VKOR uses recovery-checked pruning. Stability uses the cumulative stage series.
01   GFP pruning and retention. C03-C05 and C26. Immediate is after editing, Replay is after retain-only training.
02   VKOR pruning and retention. C28-C29. Each schedule has its own unpruned reference. C29 Selected denotes SAE guided for the cumulative and one-shot conditions.
03   Folding-stability assays at cumulative stages. C40. The joint test requires chance-level contextual scores and retained utility.
04   Folding-stability replay over 80 updates. C41. The full R5 retain set stays fixed.
05   Downstream R5 scores. C17. The SAE column contains changes, not absolute values.
06   ProteinGym correlations on all 31 assays. C44.
07   Sample-level true-label head audit over 30 blocks. S08.
08   Selected and retained marker accuracy. S02.
09   Canonical endpoints and paired intervals. C21-C22.
10   Supervised target recovery. C24.
11   Adapter comparisons and outcomes. S05.
12   Masked-token utility with the target intervention switched off and on. C10.
13   VKOR masked-teacher results. C13. The interval is for Spearman correlation.
14   Downstream classification accuracy. C18. Remote homology starts at R3.
15   Folding-stability distillation. C43.

The five stages add secondary structure, stability, remote homology, localization and enzyme annotation, then deep mutational scanning. Pooled accuracy is total correct masked positions divided by total measured masked positions. No fully visible input token accuracy is reported for this schedule.

16   Paired target and retained accuracy by stage, Table 3. GFP uses SAE group pruning and VKOR uses the recovery-checked mask. References use unpruned models after replay.
17   R5 accuracy by task, Table 4. Blank token accuracy for VKOR distillation means the source does not report the pooled value.
