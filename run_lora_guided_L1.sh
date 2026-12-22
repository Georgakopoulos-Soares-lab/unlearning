#!/bin/bash
# Layer-1 MLP-guided LoRA: stage A (q,k,v,o at the post-attention residual), then stage B (down_proj at the block output).
set -u
cd "$(dirname "$0")"
PY=../.venv/bin/python
$PY -u train_lora_guided.py --stage attn --steps 600 --log-every 50 --run lora_L1_attn > logs_lora_L1_attn.log 2>&1
$PY -u extract_features.py --model 100M --checkpoint runs/lora_L1_attn/model --tag lora_L1_attn_in --layers 0,1 \
   --tasks phage_fragments emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3 --overwrite > logs_extract_lora_L1_attn.log 2>&1
$PY -u eval_dev.py --features features/lora_L1_attn_in --layer 1 > logs_eval_lora_L1_attn.log 2>&1
$PY -u train_lora_guided.py --stage down --steps 600 --log-every 50 --init runs/lora_L1_attn/model --run lora_L1_down > logs_lora_L1_down.log 2>&1
$PY -u extract_features.py --model 100M --checkpoint runs/lora_L1_down/model --tag lora_L1_down_in --layers 0,1 \
   --tasks phage_fragments emp_H3 splice_reconstructed prom_300_all prom_300_tata nt_H3K9me3 --overwrite > logs_extract_lora_L1_down.log 2>&1
$PY -u eval_dev.py --features features/lora_L1_down_in --layer 1 > logs_eval_lora_L1_down.log 2>&1
echo done
