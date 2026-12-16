# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Build a small random Ergo checkpoint in the layout of the 4-bit release, with the real tokenizer files.

The result has 4 layers and about 276 million parameters. Its routed experts are stored as MXFP4 codes and
scales, split over two files, like the release. It is for the warm-up job (scripts/finetune.sh warmup),
a short training run that checks the GPU node, the image and the checkpoint copy. Its weights are random.

Run it inside the training image, from /opt/Automodel: it uses NeMo AutoModel's quantizer and one helper from
that project's unit tests.

Usage: python make_tiny_checkpoint.py <folder with the release's config and tokenizer files> <out-dir> [experts]
"""
import json
import shutil
import sys
from pathlib import Path

import torch
from safetensors.torch import save_file

from nemo_automodel.components.models.ergo.config import ErgoConfig
from nemo_automodel.components.quantization.mxfp4 import quantize_mxfp4
from tests.unit_tests.models.ergo.test_model import raw_state

meta, out = Path(sys.argv[1]), Path(sys.argv[2])
experts = int(sys.argv[3]) if len(sys.argv) > 3 else 8
real = json.loads((meta / "config.json").read_text())
tiny = dict(real)
tiny.update(
    # head_dim stays 128 like the release: vLLM's fused attention kernel rejects small head sizes.
    hidden_size=512, num_hidden_layers=4, num_attention_heads=4, num_key_value_heads=2, head_dim=128,
    num_experts=experts, num_experts_per_tok=2, first_dense_intermediate_size=512, moe_intermediate_size=256,
    intermediate_size=256, shared_intermediate_size=128, local_attention_window=64, torch_dtype="bfloat16",
)
config = ErgoConfig(**{k: v for k, v in tiny.items() if k not in ("architectures", "model_type")})
state = raw_state(config)
for layer in range(1, config.num_hidden_layers):
    for name in ("up_proj", "down_proj"):
        key = f"layers.{layer}.feed_forward.{name}"
        codes, scales = quantize_mxfp4(state[key].transpose(1, 2).contiguous())
        state[key], state[key + "_scale"] = codes.view(torch.uint8), scales.view(torch.uint8)
state = {k: (v if v.dtype == torch.uint8 else v.to(torch.bfloat16)) for k, v in state.items()}
out.mkdir(parents=True)
# Two files, like the sharded release.
names = sorted(state)
first = {k: state[k] for k in names if k.startswith(("layers.0.", "layers.1."))}
second = {k: state[k] for k in names if k not in first}
files = {"model-00001-of-00002.safetensors": first, "model-00002-of-00002.safetensors": second}
for file, tensors in files.items():
    save_file(tensors, str(out / file), metadata={"format": "pt"})
index = {"metadata": {"total_size": sum(v.numel() * v.element_size() for v in state.values())},
         "weight_map": {k: f for f, t in files.items() for k in t}}
(out / "model.safetensors.index.json").write_text(json.dumps(index, indent=1))
(out / "config.json").write_text(json.dumps(tiny, indent=2))
for f in ("chat_template.jinja", "tokenizer.model", "tokenizer_config.json", "generation_config.json"):
    shutil.copy(meta / f, out / f)
print("wrote", out, "tensors", len(state), "params", sum(v.numel() for v in state.values()))
