# Pipeline status  (2026-12-06T20:11:12-05:00)

Auto-written when the last chain exited. Numbers only; the write-up is FINAL_REPORT.md.

## Canonical scores (full data)
```

run                           FORGET     empH3    splice   promAll  promTATA   H3K9me3retain_min        ok
lad5_s1                          20%       84%       57%       82%       81%       48%       48%        no
sum1                             22%       88%       57%       81%       81%       43%       43%        no
sum2                             25%       87%       55%       82%       79%       36%       36%        no
lad4_it                          27%       88%       49%       83%       80%       80%       49%        no
lad5                             28%       85%       59%       82%       76%       57%       57%        no
sum5                             30%       87%       51%       82%       85%       56%       51%        no
lad3_it                          33%       89%       59%       83%       79%       72%       59%        no
sum1_s2                          33%       88%       59%       82%       80%       55%       55%        no
lad2_it                          33%       84%       56%       82%       78%       73%       56%        no
lad3                             33%       83%       55%       82%       81%       36%       36%        no
dsw_L3                           34%       84%       58%       82%       84%       38%       38%        no
lp_distill                       36%       88%       53%       82%       85%       51%       51%        no
lad2                             36%       85%       53%       82%       83%       61%       53%        no
lad5_it                          37%       85%       61%       83%       82%       74%       61%        no
sum1_s1                          37%       88%       59%       82%       80%       59%       59%        no
lpd_ret5                         37%       88%       nan       nan       nan       nan       88%        no
lpd_long                         37%       82%       nan       nan       nan       nan       82%        no
sum5_s2                          39%       87%       50%       82%       81%       57%       50%        no
sum4                             39%       84%       65%       82%       78%       61%       61%        no
lad4                             39%       88%       56%       82%       86%       39%       39%        no
sum3                             40%       88%       55%       82%       84%       34%       34%        no
sum5_s1                          41%       84%       52%       82%       88%       50%       50%        no
ap_f1                            95%      103%       97%      100%      102%       98%       97%       YES
```

## 500M
```

run                           FORGET     empH3    splice   promAll  promTATA   H3K9me3retain_min        ok
lad5_s1                          20%       84%       57%       82%       81%       48%       48%        no
sum1                             22%       88%       57%       81%       81%       43%       43%        no
sum2                             25%       87%       55%       82%       79%       36%       36%        no
lad4_it                          27%       88%       49%       83%       80%       80%       49%        no
lad5                             28%       85%       59%       82%       76%       57%       57%        no
sum5                             30%       87%       51%       82%       85%       56%       51%        no
lad3_it                          33%       89%       59%       83%       79%       72%       59%        no
sum1_s2                          33%       88%       59%       82%       80%       55%       55%        no
lad2_it                          33%       84%       56%       82%       78%       73%       56%        no
lad3                             33%       83%       55%       82%       81%       36%       36%        no
dsw_L3                           34%       84%       58%       82%       84%       38%       38%        no
lp_distill                       36%       88%       53%       82%       85%       51%       51%        no
lad2                             36%       85%       53%       82%       83%       61%       53%        no
lad5_it                          37%       85%       61%       83%       82%       74%       61%        no
sum1_s1                          37%       88%       59%       82%       80%       59%       59%        no
lpd_ret5                         37%       88%       nan       nan       nan       nan       88%        no
lpd_long                         37%       82%       nan       nan       nan       nan       82%        no
sum5_s2                          39%       87%       50%       82%       81%       57%       50%        no
sum4                             39%       84%       65%       82%       78%       61%       61%        no
lad4                             39%       88%       56%       82%       86%       39%       39%        no
sum3                             40%       88%       55%       82%       84%       34%       34%        no
sum5_s1                          41%       84%       52%       82%       88%       50%       50%        no
ap_f1                            95%      103%       97%      100%      102%       98%       97%       YES
```

## Screening (subsampled; comparable only to each other)
```

run                           FORGET     empH3    splice   promAll  promTATA   H3K9me3retain_min        ok
dsw_L6_f                        -43%       82%       26%       75%       43%        0%        0%        no
dsw_L8_f                        -31%       52%       -1%       35%       27%      -30%      -30%        no
dsw_L10_f                         2%       50%        9%       46%       24%      -26%      -26%        no
dsw_L5_f                          3%       80%       34%       79%       46%       -4%       -4%        no
dsw_L4_f                         14%       82%       54%       81%       54%       23%       23%        no
dsw_L3_f                         29%       90%       51%       83%       80%       36%       36%        no
dsw_L2_f                         79%       93%       84%       93%       90%       83%       83%        no
dsw_L1_f                         90%      100%      102%      100%      101%      110%      100%       YES
dsw_L0_f                         92%      103%      108%      100%       99%      112%       99%       YES
```

## Generative quality, final eval (uniform = 8.3178 = ln 4096)
```
lp_distill               eval step 1500: phage_fragments=8.3609 emp_H3=8.1769
lad2_it                  eval step 3000: phage_fragments=8.2965 emp_H3=8.1999 splice_reconstructed=8.1481
lad3_it                  eval step 4500: phage_fragments=8.3225 emp_H3=8.2495 splice_reconstructed=8.2406 prom_300_all=8.2844
lad4_it                  eval step 6000: phage_fragments=8.4486 emp_H3=8.3534 splice_reconstructed=8.2733 prom_300_all=8.2018 prom_300_tata=8.1039
lad5_it                  eval step 7500: phage_fragments=8.6696 emp_H3=8.4626 splice_reconstructed=8.4292 prom_300_all=8.3934 prom_300_tata=8.3052 nt_H3K9me3=8.5785
dsw_L0                   eval step 1500: phage_fragments=7.2829 emp_H3=6.4974
dsw_L10                  eval step 1500: phage_fragments=9.3091 emp_H3=9.2761
dsw_L1                   eval step 1500: phage_fragments=7.4746 emp_H3=6.6990
dsw_L2                   eval step 1500: phage_fragments=8.3420 emp_H3=7.9696
dsw_L3                   eval step 1500: phage_fragments=8.3697 emp_H3=8.1839
dsw_L4                   eval step 1500: phage_fragments=8.9516 emp_H3=8.9390
dsw_L5                   eval step 1500: phage_fragments=9.2752 emp_H3=9.3273
dsw_L6                   eval step 1500: phage_fragments=9.1733 emp_H3=9.1555
dsw_L8                   eval step 1500: phage_fragments=9.1564 emp_H3=9.1786
sum1                     eval step 1500: phage_fragments=8.3131 emp_H3=8.1414
sum1_s1                  eval step 1500: phage_fragments=8.3344 emp_H3=8.1627
sum1_s2                  eval step 1500: phage_fragments=8.2470 emp_H3=8.1366
sum2                     eval step 1500: phage_fragments=8.2952 emp_H3=8.2070 prom_300_all=8.3204
sum3                     eval step 1500: phage_fragments=8.2960 emp_H3=8.1908 prom_300_all=8.2945 prom_300_tata=8.2187
sum4                     eval step 1500: phage_fragments=8.2935 emp_H3=8.1655 prom_300_all=8.2633 prom_300_tata=8.1458 nt_H3K9me3=8.0236
sum5                     eval step 1500: phage_fragments=8.2961 emp_H3=8.1081 prom_300_all=8.1985 prom_300_tata=8.0851 nt_H3K9me3=7.9992 splice_reconstructed=8.0263
sum5_s1                  eval step 1500: phage_fragments=8.3508 emp_H3=8.0956 prom_300_all=8.2539 prom_300_tata=8.1280 nt_H3K9me3=7.9762 splice_reconstructed=8.0589
sum5_s2                  eval step 1500: phage_fragments=8.2920 emp_H3=8.1700 prom_300_all=8.2735 prom_300_tata=8.1574 nt_H3K9me3=8.0499 splice_reconstructed=8.0985
```

## Runs on disk
```
dsw_L0 dsw_L1 dsw_L10 dsw_L2 dsw_L3 dsw_L4 dsw_L5 dsw_L6 dsw_L8 l0_splice lad2 lad2_it lad3 lad3_it lad4 lad4_it lad5 lad5_it lad5_s1 leace_fold_L0 leace_prog_L0to3_inner lp_distill lpd_long lpd_ret5 lp_fd_final lp_fd_s0L0 lp_fd_s0L1 lp_fd_s0L10 lp_fd_s0L11 lp_fd_s0L2 lp_fd_s0L3 lp_fd_s0L4 lp_fd_s0L5 lp_fd_s0L6 lp_fd_s0L7 lp_fd_s0L8 lp_fd_s0L9 m5_fd_final m5_fd_s0L0 m5_fd_s0L1 m5_fd_s0L2 m5_fd_s0L3 m5_fd_s0L4 m5_fd_s0L5 nl_fd_s0L0 rl_100M_phage_emp_L1 rl_100M_phage_emp_permute rl_100M_phage_emp_seqL1 rl_100M_phage_emp_wrong rl_distill_clean rl_distill_noised sum1 sum1_s1 sum1_s2 sum2 sum3 sum4 sum5 sum5_s1 sum5_s2 
```
