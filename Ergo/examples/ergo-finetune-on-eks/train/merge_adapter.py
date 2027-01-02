# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Merge a LoRA adapter into a copy of the Ergo weights.

The adapter must have been trained on the attention and dense feed-forward
projections only (`*.wqkv`, `*.wo`, `*.up`, `*.down`). Those tensors are stored
as ordinary floating point in every Ergo build, including the 4-bit one, so the
merge is `W + (alpha / r) * B @ A` and the result has the same files, names and
formats as the weights you started from. The 4-bit routed experts are copied
through byte for byte.

An adapter that also trained the routed experts (`*.experts`) can't be merged
this way, and the script refuses it.

Example:
    python merge_adapter.py --base /models/Ergo \
        --adapter /checkpoints/run1/epoch_0_step_500/model --out /models/Ergo-banking77
"""

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path

import torch
from safetensors import safe_open
from safetensors.torch import load_file, save_file

ADAPTER_PREFIX = "base_model.model."
LORA_KEY = re.compile(r"(?P<module>.+)\.lora_(?P<side>[AB])\.weight")
LAYER_MODULE = re.compile(r"model\.(?P<layer>layers\.\d+)\.(?P<leaf>.+)")

# Module inside a layer -> (tensor name in the published weights, stored as [input, output]).
# The shared expert's two matrices are published transposed; the others are [output, input].
PUBLISHED = {
    "attention.wqkv": ("attention.wqkv.weight", False),
    "attention.wo": ("attention.wo.weight", False),
    "feed_forward.up": ("feed_forward.up.weight", False),
    "feed_forward.down": ("feed_forward.down.weight", False),
    "feed_forward.shared.up": ("feed_forward.shared_up_proj", True),
    "feed_forward.shared.down": ("feed_forward.shared_down_proj", True),
}


class MergeError(Exception):
    """The adapter and the base weights can't be merged."""


def published_name(module: str) -> tuple[str, bool]:
    """Map an adapter module name to the base tensor it changes.

    Returns the tensor name and whether that tensor is stored as [input, output].
    """
    match = LAYER_MODULE.fullmatch(module)
    if match is None or match["leaf"] not in PUBLISHED:
        hint = " The routed experts are 4-bit and can't take a merged adapter." if ".experts" in module else ""
        raise MergeError(f"adapter module '{module}' is not one this script can merge.{hint}")
    name, transposed = PUBLISHED[match["leaf"]]
    return f"{match['layer']}.{name}", transposed


def read_adapter(adapter_dir: Path) -> tuple[dict[str, tuple[torch.Tensor, torch.Tensor, bool]], float]:
    """Read the adapter and pair up its A and B matrices.

    Returns base tensor name -> (A [r, in], B [out, r], transposed), and the scale alpha / r.
    """
    config = json.loads((adapter_dir / "adapter_config.json").read_text())
    if config.get("use_dora"):
        raise MergeError("the adapter uses DoRA; this script merges plain LoRA only")
    scale = float(config["lora_alpha"]) / float(config["r"])

    sides: dict[str, dict[str, torch.Tensor]] = {}
    for key, value in load_file(str(adapter_dir / "adapter_model.safetensors")).items():
        match = LORA_KEY.fullmatch(key.removeprefix(ADAPTER_PREFIX))
        if match is None:
            raise MergeError(f"unexpected tensor in the adapter: {key}")
        sides.setdefault(match["module"], {})[match["side"]] = value

    pairs = {}
    for module, pair in sides.items():
        if set(pair) != {"A", "B"}:
            raise MergeError(f"adapter module '{module}' is missing its lora_A or lora_B matrix")
        name, transposed = published_name(module)
        pairs[name] = (pair["A"], pair["B"], transposed)
    if not pairs:
        raise MergeError("the adapter holds no LoRA matrices")
    return pairs, scale


def merge_tensor(weight: torch.Tensor, a: torch.Tensor, b: torch.Tensor, scale: float, transposed: bool):
    """Add one adapter to one base tensor.

    Returns the merged tensor in the base dtype, and how much of the update was lost to
    rounding in that dtype (0 = none, 1 = all of it).
    """
    if not weight.is_floating_point():
        raise MergeError(f"base tensor is {weight.dtype}, not floating point")
    delta = scale * (b.float() @ a.float())
    if transposed:
        delta = delta.T
    if delta.shape != weight.shape:
        raise MergeError(f"adapter update is {tuple(delta.shape)} but the base tensor is {tuple(weight.shape)}")
    merged = (weight.float() + delta).to(weight.dtype)
    norm = delta.norm().item()
    lost = ((merged.float() - weight.float()) - delta).norm().item() / norm if norm else 0.0
    return merged, lost


def place(source: Path, target: Path, link: bool) -> None:
    """Put an unchanged file in the output folder: a hard link when asked and possible, otherwise a copy."""
    if link:
        try:
            os.link(source, target)
            return
        except OSError:
            pass
    shutil.copy2(source, target)


def merge(base_dir: Path, adapter_dir: Path, out_dir: Path, link_unchanged: bool = False) -> dict:
    """Write a merged copy of `base_dir` to `out_dir` and return a report."""
    pairs, scale = read_adapter(adapter_dir)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise MergeError(f"{out_dir} already has files in it; choose an empty folder")
    out_dir.mkdir(parents=True, exist_ok=True)

    remaining = set(pairs)
    rewritten, unchanged, losses = [], [], {}
    for source in sorted(p for p in base_dir.iterdir() if p.is_file()):
        target = out_dir / source.name
        if source.suffix != ".safetensors":
            place(source, target, link_unchanged)
            continue
        with safe_open(str(source), framework="pt") as handle:
            names = set(handle.keys())
            metadata = handle.metadata()
        hits = names & remaining
        if not hits:
            place(source, target, link_unchanged)
            unchanged.append(source.name)
            continue
        tensors = load_file(str(source))
        for name in sorted(hits):
            a, b, transposed = pairs[name]
            try:
                tensors[name], losses[name] = merge_tensor(tensors[name], a, b, scale, transposed)
            except MergeError as error:
                raise MergeError(f"{name}: {error}") from None
        save_file(tensors, str(target), metadata=metadata)
        del tensors
        remaining -= hits
        rewritten.append(source.name)
        print(f"merged {len(hits):4d} tensors in {source.name}", flush=True)

    if remaining:
        raise MergeError(
            f"{len(remaining)} adapter modules have no tensor in {base_dir}, for example {sorted(remaining)[0]}"
        )
    report = {
        "merged_tensors": len(pairs),
        "scale": scale,
        "files_rewritten": rewritten,
        "files_unchanged": len(unchanged),
        "update_lost_to_rounding_mean": sum(losses.values()) / len(losses),
        "update_lost_to_rounding_max": max(losses.values()),
    }
    (out_dir / "merge_report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", type=Path, required=True, help="folder with the Ergo weights")
    parser.add_argument("--adapter", type=Path, required=True, help="folder with adapter_model.safetensors")
    parser.add_argument("--out", type=Path, required=True, help="empty folder for the merged weights")
    parser.add_argument(
        "--link-unchanged",
        action="store_true",
        help="hard-link files the merge doesn't change instead of copying them (same disk only)",
    )
    args = parser.parse_args()
    try:
        report = merge(args.base, args.adapter, args.out, args.link_unchanged)
    except MergeError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
