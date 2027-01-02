# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Offline tests for merge_adapter.py. They build small weight files; nothing is downloaded."""

import json
import os
from pathlib import Path

import pytest
import torch
from safetensors.torch import load_file, save_file

from merge_adapter import MergeError, merge, merge_tensor, published_name

HIDDEN, QKV, SHARED, RANK, ALPHA = 8, 12, 6, 2, 4
SCALE = ALPHA / RANK

# Adapter module -> (base tensor name, shape of the base tensor, stored as [input, output]).
MODULES = {
    "model.layers.0.attention.wqkv": ("layers.0.attention.wqkv.weight", (QKV, HIDDEN), False),
    "model.layers.0.attention.wo": ("layers.0.attention.wo.weight", (HIDDEN, HIDDEN), False),
    "model.layers.0.feed_forward.up": ("layers.0.feed_forward.up.weight", (SHARED, HIDDEN), False),
    "model.layers.0.feed_forward.down": ("layers.0.feed_forward.down.weight", (HIDDEN, SHARED), False),
    "model.layers.1.attention.wqkv": ("layers.1.attention.wqkv.weight", (QKV, HIDDEN), False),
    "model.layers.1.attention.wo": ("layers.1.attention.wo.weight", (HIDDEN, HIDDEN), False),
    "model.layers.1.feed_forward.shared.up": ("layers.1.feed_forward.shared_up_proj", (HIDDEN, SHARED), True),
    "model.layers.1.feed_forward.shared.down": ("layers.1.feed_forward.shared_down_proj", (SHARED, HIDDEN), True),
}


def make_base(folder: Path, dtype: torch.dtype = torch.float32) -> dict[str, dict[str, torch.Tensor]]:
    """Write a two-file base: layer 0 in one file, layer 1 (with 4-bit experts) in another, plus an untouched file."""
    torch.manual_seed(0)
    folder.mkdir()
    files: dict[str, dict[str, torch.Tensor]] = {
        "model-00001-of-00003.safetensors": {},
        "model-00002-of-00003.safetensors": {
            "layers.1.feed_forward.up_proj": torch.randint(0, 256, (4, 6, 4), dtype=torch.uint8),
            "layers.1.feed_forward.up_proj_scale": torch.randint(0, 256, (4, 6, 1), dtype=torch.uint8),
            "layers.1.attention_norm.weight": torch.ones(HIDDEN, dtype=dtype),
        },
        "model-00003-of-00003.safetensors": {"tok_embeddings.weight": torch.randn(16, HIDDEN).to(dtype)},
    }
    for module, (name, shape, _) in MODULES.items():
        file = "model-00001-of-00003.safetensors" if ".layers.0." in module else "model-00002-of-00003.safetensors"
        files[file][name] = (torch.randn(shape) * 0.05).to(dtype)
    for file, tensors in files.items():
        save_file(tensors, str(folder / file), metadata={"format": "pt"})
    (folder / "config.json").write_text('{"model_type": "ergo"}')
    return files


def make_adapter(folder: Path, extra: dict[str, torch.Tensor] | None = None, **config) -> dict[str, torch.Tensor]:
    """Write an adapter in the layout NeMo AutoModel saves; returns module -> expected [output, input] update."""
    torch.manual_seed(1)
    folder.mkdir()
    tensors, updates = {}, {}
    for module, (_, shape, transposed) in MODULES.items():
        out_dim, in_dim = (shape[1], shape[0]) if transposed else shape
        a, b = torch.randn(RANK, in_dim) * 0.1, torch.randn(out_dim, RANK) * 0.1
        tensors[f"base_model.model.{module}.lora_A.weight"] = a
        tensors[f"base_model.model.{module}.lora_B.weight"] = b
        updates[module] = SCALE * (b @ a)
    tensors.update(extra or {})
    save_file(tensors, str(folder / "adapter_model.safetensors"))
    settings = {"r": RANK, "lora_alpha": ALPHA, "peft_type": "LORA", "use_dora": False, **config}
    (folder / "adapter_config.json").write_text(json.dumps(settings))
    return updates


def read_all(folder: Path) -> dict[str, torch.Tensor]:
    merged = {}
    for file in sorted(folder.glob("*.safetensors")):
        merged.update(load_file(str(file)))
    return merged


def test_merge_adds_the_update_to_every_target(tmp_path):
    files = make_base(tmp_path / "base")
    updates = make_adapter(tmp_path / "adapter")
    report = merge(tmp_path / "base", tmp_path / "adapter", tmp_path / "out")

    before = {k: v for tensors in files.values() for k, v in tensors.items()}
    after = read_all(tmp_path / "out")
    assert set(after) == set(before)
    for module, (name, _, transposed) in MODULES.items():
        expected = before[name] + (updates[module].T if transposed else updates[module])
        torch.testing.assert_close(after[name], expected)
    assert report["merged_tensors"] == len(MODULES)
    assert report["scale"] == SCALE


def test_shared_expert_matrices_are_merged_transposed(tmp_path):
    files = make_base(tmp_path / "base")
    updates = make_adapter(tmp_path / "adapter")
    merge(tmp_path / "base", tmp_path / "adapter", tmp_path / "out")
    name = "layers.1.feed_forward.shared_up_proj"
    before = files["model-00002-of-00003.safetensors"][name]
    change = read_all(tmp_path / "out")[name] - before
    update = updates["model.layers.1.feed_forward.shared.up"]
    assert change.shape == (HIDDEN, SHARED) and update.shape == (SHARED, HIDDEN)
    torch.testing.assert_close(change, update.T, atol=1e-7, rtol=1e-5)


def test_everything_else_is_byte_identical(tmp_path):
    files = make_base(tmp_path / "base")
    make_adapter(tmp_path / "adapter")
    merge(tmp_path / "base", tmp_path / "adapter", tmp_path / "out")
    after = read_all(tmp_path / "out")
    targets = {name for name, _, _ in MODULES.values()}
    for tensors in files.values():
        for name, value in tensors.items():
            if name not in targets:
                assert after[name].dtype == value.dtype
                assert torch.equal(after[name], value), name
    untouched = "model-00003-of-00003.safetensors"
    assert (tmp_path / "out" / untouched).read_bytes() == (tmp_path / "base" / untouched).read_bytes()
    assert (tmp_path / "out" / "config.json").read_text() == '{"model_type": "ergo"}'


def test_report_lists_rewritten_and_unchanged_files(tmp_path):
    make_base(tmp_path / "base")
    make_adapter(tmp_path / "adapter")
    report = merge(tmp_path / "base", tmp_path / "adapter", tmp_path / "out")
    assert report["files_rewritten"] == ["model-00001-of-00003.safetensors", "model-00002-of-00003.safetensors"]
    assert report["files_unchanged"] == 1
    assert json.loads((tmp_path / "out" / "merge_report.json").read_text()) == report


def test_base_dtype_is_kept_and_rounding_loss_is_reported(tmp_path):
    make_base(tmp_path / "base", dtype=torch.bfloat16)
    make_adapter(tmp_path / "adapter")
    report = merge(tmp_path / "base", tmp_path / "adapter", tmp_path / "out")
    after = read_all(tmp_path / "out")
    assert after["layers.0.attention.wo.weight"].dtype == torch.bfloat16
    assert after["layers.1.feed_forward.up_proj"].dtype == torch.uint8
    assert 0 < report["update_lost_to_rounding_max"] < 0.2


def test_an_update_too_small_for_the_dtype_shows_as_lost():
    weight = torch.ones(4, 4, dtype=torch.bfloat16)
    a, b = torch.full((1, 4), 1e-3), torch.full((4, 1), 1e-3)
    merged, lost = merge_tensor(weight, a, b, 1.0, transposed=False)
    assert torch.equal(merged, weight)
    assert lost == pytest.approx(1.0)


def test_link_unchanged_hard_links_untouched_files(tmp_path):
    make_base(tmp_path / "base")
    make_adapter(tmp_path / "adapter")
    merge(tmp_path / "base", tmp_path / "adapter", tmp_path / "out", link_unchanged=True)
    untouched = "model-00003-of-00003.safetensors"
    assert os.path.samefile(tmp_path / "out" / untouched, tmp_path / "base" / untouched)
    rewritten = "model-00001-of-00003.safetensors"
    assert not os.path.samefile(tmp_path / "out" / rewritten, tmp_path / "base" / rewritten)


def test_base_folder_is_not_modified(tmp_path):
    make_base(tmp_path / "base")
    make_adapter(tmp_path / "adapter")
    before = {p.name: p.read_bytes() for p in (tmp_path / "base").iterdir()}
    merge(tmp_path / "base", tmp_path / "adapter", tmp_path / "out", link_unchanged=True)
    assert {p.name: p.read_bytes() for p in (tmp_path / "base").iterdir()} == before


def test_adapter_on_routed_experts_is_refused(tmp_path):
    make_base(tmp_path / "base")
    extra = {
        "base_model.model.model.layers.1.feed_forward.experts.lora_A.weight": torch.zeros(RANK, HIDDEN),
        "base_model.model.model.layers.1.feed_forward.experts.lora_B.weight": torch.zeros(HIDDEN, RANK),
    }
    make_adapter(tmp_path / "adapter", extra=extra)
    with pytest.raises(MergeError, match="4-bit"):
        merge(tmp_path / "base", tmp_path / "adapter", tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_dora_adapter_is_refused(tmp_path):
    make_base(tmp_path / "base")
    make_adapter(tmp_path / "adapter", use_dora=True)
    with pytest.raises(MergeError, match="DoRA"):
        merge(tmp_path / "base", tmp_path / "adapter", tmp_path / "out")


def test_missing_half_of_a_pair_is_refused(tmp_path):
    make_base(tmp_path / "base")
    make_adapter(tmp_path / "adapter")
    path = tmp_path / "adapter" / "adapter_model.safetensors"
    tensors = load_file(str(path))
    del tensors["base_model.model.model.layers.0.attention.wo.lora_B.weight"]
    save_file(tensors, str(path))
    with pytest.raises(MergeError, match="missing"):
        merge(tmp_path / "base", tmp_path / "adapter", tmp_path / "out")


def test_adapter_for_a_layer_the_base_lacks_is_refused(tmp_path):
    make_base(tmp_path / "base")
    extra = {
        "base_model.model.model.layers.9.attention.wo.lora_A.weight": torch.zeros(RANK, HIDDEN),
        "base_model.model.model.layers.9.attention.wo.lora_B.weight": torch.zeros(HIDDEN, RANK),
    }
    make_adapter(tmp_path / "adapter", extra=extra)
    with pytest.raises(MergeError, match="layers.9.attention.wo.weight"):
        merge(tmp_path / "base", tmp_path / "adapter", tmp_path / "out")


def test_shape_mismatch_names_the_tensor(tmp_path):
    make_base(tmp_path / "base")
    make_adapter(tmp_path / "adapter")
    path = tmp_path / "adapter" / "adapter_model.safetensors"
    tensors = load_file(str(path))
    tensors["base_model.model.model.layers.0.attention.wo.lora_A.weight"] = torch.zeros(RANK, HIDDEN + 1)
    save_file(tensors, str(path))
    with pytest.raises(MergeError, match="layers.0.attention.wo.weight"):
        merge(tmp_path / "base", tmp_path / "adapter", tmp_path / "out")


def test_non_empty_output_folder_is_refused(tmp_path):
    make_base(tmp_path / "base")
    make_adapter(tmp_path / "adapter")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "keep.txt").write_text("mine")
    with pytest.raises(MergeError, match="already has files"):
        merge(tmp_path / "base", tmp_path / "adapter", tmp_path / "out")
    assert (tmp_path / "out" / "keep.txt").read_text() == "mine"


def test_published_name_mapping():
    assert published_name("model.layers.12.attention.wqkv") == ("layers.12.attention.wqkv.weight", False)
    assert published_name("model.layers.3.feed_forward.shared.down") == (
        "layers.3.feed_forward.shared_down_proj",
        True,
    )
    with pytest.raises(MergeError):
        published_name("model.lm_head")
