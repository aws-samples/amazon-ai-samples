# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Check a merged checkpoint against base + adapter, using NeMo AutoModel's own model code on CPU.

Loads (1) base + adapter with LoRA modules and (2) the merged folder with no LoRA modules, and compares
logits on real prompts. It is for the small rehearsal checkpoint: it runs on CPU and loads whole models.

Run it inside the training image, from /opt/Automodel, with CUDA_VISIBLE_DEVICES set to empty: it uses the
CPU stand-in for the grouped expert kernel from NeMo AutoModel's unit tests.

Usage: python check_merged.py <base-dir> <adapter-dir> <merged-dir> <prompts.jsonl>
"""
import json
import sys
from pathlib import Path

import torch

from nemo_automodel import NeMoAutoTokenizer
from nemo_automodel.components._peft.lora import PeftConfig, apply_lora_to_linear_modules
from nemo_automodel.components.checkpoint.checkpointing import Checkpointer
from nemo_automodel.components.checkpoint.config import CheckpointingConfig
from nemo_automodel.components.models.common import BackendConfig
from nemo_automodel.components.models.ergo.config import ErgoConfig
from nemo_automodel.components.models.ergo.model import ErgoForCausalLM
from nemo_automodel.components.moe.quantized_experts import apply_mxfp4_to_moe_experts
from tests.unit_tests.models.ergo import conftest as ergo_conftest

torch._grouped_mm = ergo_conftest._cpu_grouped_mm
torch.compiler.set_stance("force_eager")

base, adapter, merged, prompts = (Path(p) for p in sys.argv[1:5])
raw = json.loads((base / "config.json").read_text())
config = ErgoConfig(**{k: v for k, v in raw.items() if k not in ("architectures", "model_type")})
meta = json.loads((adapter / "adapter_config.json").read_text())
peft = PeftConfig(dim=meta["r"], alpha=meta["lora_alpha"], target_modules=["*.wqkv", "*.wo", "*.up", "*.down"],
                  expert_weight_format="mxfp4")
backend = BackendConfig(attn="sdpa", linear="torch", experts="torch_mm", dispatcher="torch", rope_fusion=False)


def build(path: Path, lora: bool, tmp: str):
    with torch.device("meta"):
        model = ErgoForCausalLM(config, backend=backend)
        if lora:
            apply_lora_to_linear_modules(model, peft)
        apply_mxfp4_to_moe_experts(model)
    Checkpointer.initialize_model_weights(model, torch.device("cpu"), peft_init_method="xavier")
    ckpt = Checkpointer(
        CheckpointingConfig(enabled=True, checkpoint_dir=f"/tmp/check-{tmp}", model_save_format="safetensors",
                            model_cache_dir="/tmp", model_repo_id=str(path), save_consolidated=False, is_peft=True),
        dp_rank=0, tp_rank=0, pp_rank=0, moe_mesh=None,
    )
    ckpt.load_model(model, model_path=str(path), is_init_step=True)
    return model, ckpt


tok = NeMoAutoTokenizer.from_pretrained(str(base))
rows = [json.loads(line) for line in prompts.read_text().splitlines()[:4]]
batches = [torch.tensor([tok.apply_chat_template(r["messages"], tokenize=True)[:512]]) for r in rows]

with_lora, ckpt = build(base, True, "lora")
with torch.no_grad():
    untrained = [with_lora(ids).logits.float() for ids in batches]
ckpt.load_model(with_lora, model_path=str(adapter))
plain, _ = build(merged, False, "merged")
with torch.no_grad():
    trained = [with_lora(ids).logits.float() for ids in batches]
    after = [plain(ids).logits.float() for ids in batches]

moved = max((a - b).abs().max().item() for a, b in zip(untrained, trained))
gap = max((a - b).abs().max().item() for a, b in zip(after, trained))
agree = sum((a.argmax(-1) == b.argmax(-1)).sum().item() for a, b in zip(after, trained))
total = sum(a.shape[1] for a in trained)
print(f"adapter moved the logits by up to {moved:.4f}")
print(f"merged vs base+adapter: max logit difference {gap:.4f}, same top token at {agree}/{total} positions")
# BF16 storage rounds the merged weights; a random tiny model amplifies that, so the bar is "much closer to the
# trained model than the base is", not equality. Exact equality is tested in float32 on the laptop.
print("CHECK", "PASS" if gap < moved / 2 else "FAIL")
