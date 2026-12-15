# 4. Build the training image and rehearse on a small model

previous: [3. Measure the baseline](03-measure-the-baseline.md) · next: [5. Prepare the cluster and the jobs](05-prepare-the-cluster-and-the-jobs.md)

The full Ergo weights need a node with 8 large GPUs, which you reserve and pay for by the day. Before you do that,
this chapter builds the training image and runs every later step on a small stand-in model: train, save, resume,
merge, serve and score. The stand-in has random weights in the same file layout as the 4-bit Ergo weights, so it
exercises the same code for a few dollars.

If a step fails here, you fix it on a small GPU instance, not on the reserved node.

## Time and cost

- About 2 hours 30 minutes: 1 hour 45 minutes for the image build, the rest for the rehearsal.
- One GPU instance with 4 GPUs for that time. A `g6e.12xlarge` (4 NVIDIA L40S) is $10.49 an hour on demand in
  us-east-2, so about $30. See [Amazon EC2 On-Demand pricing](https://aws.amazon.com/ec2/pricing/on-demand/).
- The image stays in Amazon ECR: 16.9 GB, under $2 a month.

## Before you start

- [Chapter 2](02-choose-the-use-case-and-prepare-the-data.md) is done on your own machine.
- You have a Linux GPU instance with:
  - 4 NVIDIA GPUs that can run CUDA 13 (the L40S, A10G and L4 can);
  - Docker with the NVIDIA Container Toolkit, for example the *Deep Learning Base OSS Nvidia Driver GPU AMI*;
  - 300 GB of disk. The two images and the build cache used 166 GB;
  - outbound internet access, to reach `nvcr.io`, GitHub, Docker Hub and Hugging Face. If your account uses
    [VPC Block Public Access](https://docs.aws.amazon.com/vpc/latest/userguide/security-vpc-bpa.html), the
    instance needs a NAT gateway;
  - permission to push to one Amazon ECR repository.
- The commands below run on that instance as `root`, in `/work`.

GPU instances can be hard to get on demand. If your Region has none, try another: the rehearsal can run in any
Region, and the image can be pushed to the Region where you train.

## The design choice that makes the rest possible

In the 4-bit Ergo weights, only the routed experts are 4-bit. The attention layers and the dense feed-forward layers
are ordinary BF16 numbers.

| LoRA trains | Can the adapter be merged into the weights? | Can vLLM serve the result? |
|---|---|---|
| Attention, dense feed-forward **and** the routed experts (NVIDIA's recipe) | No. NeMo AutoModel has no merged export for 4-bit experts | No |
| Attention and dense feed-forward only (**this cookbook**) | Yes, by adding the update to the BF16 tensors | Yes. The files keep the same names and formats |

This cookbook leaves the routed experts out of LoRA. The cost is that fine-tuning can't change them. The gain is a
fine-tuned model that you can serve exactly as the [inference sample](../../ergo-on-eks/README.md) serves the
original.

## Step 1: Test the merge script

On your own machine, in the sample's folder with the virtual environment from chapter 2 active:

```bash
pip install -r train/requirements.txt
python -m pytest train -q
```

**Expected output:**

> `15 passed in 2.18s`

The tests build small weight files and check, for example, that the update is added to every target tensor, that the
shared expert's two matrices are merged transposed, that every other tensor is byte-identical afterwards, and that an
adapter trained on the routed experts is refused.

## Step 2: Build the training image

The image is [NVIDIA NeMo AutoModel](https://github.com/NVIDIA-NeMo/Automodel) at one fixed commit. On the GPU
instance:

```bash
mkdir -p /work && cd /work
git clone https://github.com/NVIDIA-NeMo/Automodel.git
cd Automodel && git checkout 6f989ad8176cd9c2859d27e4af2026489ac498b3

DOCKER_BUILDKIT=1 docker build -f docker/Dockerfile \
  --build-arg BASE_IMAGE=pytorch --build-arg TE_WITH_NCCL_EP=1 \
  --build-arg 'TE_CUDA_ARCHS=80;100' \
  --build-arg TE_BUILD_MAX_JOBS=24 --build-arg TE_BUILD_THREADS_PER_JOB=2 \
  --build-arg FA3_MAX_JOBS=24 --build-arg UV_SYNC_MAX_JOBS=24 \
  -t ergo-finetune:nemo-6f989ad . > /work/build.log 2>&1
docker images ergo-finetune
```

**Example output:**

> ```
> REPOSITORY      TAG            SIZE
> ergo-finetune   nemo-6f989ad   52.9GB
> ```

The build took 1 hour 45 minutes on 48 vCPUs. Its longest steps:

| Step | Time |
|---|---|
| Transformer Engine | 28 minutes |
| Attention kernel wheels | 28 minutes |
| Python packages | 21 minutes |
| DeepEP and HybridEP | 12 minutes |

| Build argument | Why |
|---|---|
| `BASE_IMAGE=pytorch`, `TE_WITH_NCCL_EP=1` | the arguments NVIDIA's own build uses. Without `BASE_IMAGE=pytorch` the build stops with `pip: command not found` |
| `TE_CUDA_ARCHS=80;100` | compile Transformer Engine for two GPU generations: the rehearsal's (L40S) and the B200's. The default compiles four |
| the `*_JOBS` arguments | use more of the instance's CPUs. Lower them on a smaller instance |

## Step 3: Push the image to Amazon ECR

```bash
export AWS_REGION=us-east-2
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REG=$ACCOUNT.dkr.ecr.$AWS_REGION.amazonaws.com
aws ecr create-repository --repository-name ergo-finetune --region $AWS_REGION \
  --image-scanning-configuration scanOnPush=true --tags Key=project,Value=ergo-finetune
aws ecr get-login-password --region $AWS_REGION | docker login --username AWS --password-stdin $REG
docker tag ergo-finetune:nemo-6f989ad $REG/ergo-finetune:nemo-6f989ad
docker push $REG/ergo-finetune:nemo-6f989ad
```

**Expected output:** the push ends with a line that starts `nemo-6f989ad: digest: sha256:`. It took under 10 minutes.

## Step 4: Put the sample and the data on the instance

```bash
cd /work
git clone https://github.com/aws-samples/amazon-ai-samples.git
export SAMPLE=/work/amazon-ai-samples/Ergo/examples/ergo-finetune-on-eks

python3 -m venv /work/venv && /work/venv/bin/pip install -q -r $SAMPLE/requirements.txt
/work/venv/bin/python $SAMPLE/data/prepare_dataset.py --out /work/data/prepared
head -n 64 /work/data/prepared/validation.jsonl > /work/data/small-validation.jsonl
```

**Expected output:** the same four hashes as in [chapter 2](02-choose-the-use-case-and-prepare-the-data.md), for
example `train.jsonl 37034 rows sha256 b9c3b11c1e16923e`.

Then download the small files of the Ergo release (38 MB; no weights):

```bash
mkdir -p /work/meta && cd /work/meta
for f in config.json chat_template.jinja tokenizer.model tokenizer.json tokenizer_config.json generation_config.json; do
  curl -sfL -o $f https://huggingface.co/Amazon-FMR/Ergo/resolve/main/$f
done
```

## Step 5: Build the small stand-in model

```bash
docker run --rm -v /work:/work ergo-finetune:nemo-6f989ad bash -c \
  "cd /opt/Automodel && PYTHONPATH=/opt/Automodel python $SAMPLE/train/rehearsal/make_tiny_checkpoint.py \
     /work/meta /work/tiny-ergo 8 && cp /work/meta/tokenizer.json /work/tiny-ergo/"
ls -1 /work/tiny-ergo
```

**Expected output:**

> ```
> wrote /work/tiny-ergo tensors 75 params 275880984
> chat_template.jinja
> config.json
> generation_config.json
> model-00001-of-00002.safetensors
> model-00002-of-00002.safetensors
> model.safetensors.index.json
> tokenizer.json
> tokenizer.model
> tokenizer_config.json
> ```

The stand-in is 560 MB: 4 layers, 8 routed experts stored as 4-bit codes, and Ergo's real tokenizer.

## Step 6: Train on 4 GPUs

This runs the recipe that later trains the full model, [`train/ergo_cypher_lora_mxfp4.yaml`](../train/ergo_cypher_lora_mxfp4.yaml),
with the values after the file name replaced for the small model:

```bash
train() {  # usage: train <number of steps>
  docker run --rm --gpus all --ipc=host --shm-size=16g -v /work:/work ergo-finetune:nemo-6f989ad bash -c "
    cd /opt/Automodel && automodel $SAMPLE/train/ergo_cypher_lora_mxfp4.yaml --nproc-per-node 4 \
      --model.pretrained_model_name_or_path /work/tiny-ergo \
      --model.backend.dispatcher torch \
      --distributed.ep_size 4 \
      --step_scheduler.global_batch_size 8 \
      --step_scheduler.max_steps $1 \
      --step_scheduler.ckpt_every_steps 20 --step_scheduler.val_every_steps 20 \
      --optimizer.lr 0.001 \
      --checkpoint.checkpoint_dir /work/ckpt \
      --dataset.path_or_dataset_id /work/data/prepared/train.jsonl \
      --validation_dataset.path_or_dataset_id /work/data/small-validation.jsonl"
}
train 40 > /work/train-1.log 2>&1
cut -c1-110 /work/ckpt/validation.jsonl
ls -1 /work/ckpt /work/ckpt/epoch_0_step_39/model
```

**Example output** (40 steps took 36 seconds):

> ```
> {"step": 19, "epoch": 0, "timestamp": "2026-12-15T07:07:28.585Z", "val_loss": 10.664386749267578, "lr": 0.001,
> {"step": 39, "epoch": 0, "timestamp": "2026-12-15T07:07:43.669Z", "val_loss": 9.883034706115723, "lr": 0.001,
>
> /work/ckpt:
> LATEST
> LOWEST_VAL
> epoch_0_step_19
> epoch_0_step_39
> training.jsonl
> validation.jsonl
>
> /work/ckpt/epoch_0_step_39/model:
> adapter_config.json
> adapter_model.safetensors
> automodel_peft_config.json
> chat_template.jinja
> tokenizer.model
> tokenizer_config.json
> ```

`adapter_model.safetensors` is the adapter: 1 MB here. A checkpoint also holds the optimizer state and the position
in the data, and never the base weights.

## Step 7: Resume from the checkpoint

Run the same command with a higher step limit. It finds the last checkpoint and continues:

```bash
train 300 > /work/train-2.log 2>&1
tr '\r' '\n' < /work/train-2.log | grep -o -E "Training: +[0-9]+%\|[^|]*\| [0-9]+/300" | sed -n '1p;$p'
cut -d, -f1,4 /work/ckpt/validation.jsonl | sed -n '3p;8p;15p'
```

**Example output** (the remaining 260 steps took about 3 minutes 30 seconds, start-up included):

> ```
> Training:  13%|█▎        | 40/300
> Training: 100%|██████████| 300/300
> {"step": 59, "val_loss": 9.092206954956055
> {"step": 159, "val_loss": 7.057990550994873
> {"step": 299, "val_loss": 6.103529930114746
> ```

The progress bar starts at step 40, not 0, and the validation loss carries on down from 9.88.

## Step 8: Merge the adapter into the weights

```bash
docker run --rm -v /work:/work ergo-finetune:nemo-6f989ad \
  python $SAMPLE/train/merge_adapter.py --base /work/tiny-ergo \
    --adapter /work/ckpt/epoch_0_step_299/model --out /work/tiny-merged
```

**Example output:**

> ```
> merged    8 tensors in model-00001-of-00002.safetensors
> merged    8 tensors in model-00002-of-00002.safetensors
> {
>   "merged_tensors": 16,
>   "scale": 2.0,
>   "files_rewritten": [
>     "model-00001-of-00002.safetensors",
>     "model-00002-of-00002.safetensors"
>   ],
>   "files_unchanged": 0,
>   "update_lost_to_rounding_mean": 0.005337746526007547,
>   "update_lost_to_rounding_max": 0.006723331905527017
> }
> ```

`/work/tiny-merged` now has the same files as `/work/tiny-ergo`, plus `merge_report.json`. The base folder is not
changed.

Then check the merged weights against the base weights with the adapter attached:

```bash
docker run --rm -e CUDA_VISIBLE_DEVICES= -v /work:/work ergo-finetune:nemo-6f989ad bash -c \
  "cd /opt/Automodel && PYTHONPATH=/opt/Automodel python $SAMPLE/train/rehearsal/check_merged.py /work/tiny-ergo \
     /work/ckpt/epoch_0_step_299/model /work/tiny-merged /work/data/small-validation.jsonl" 2>&1 | tail -n 3
```

**Example output:**

> ```
> adapter moved the logits by up to 18.3360
> merged vs base+adapter: max logit difference 3.8068, same top token at 1646/1674 positions
> CHECK PASS
> ```

The two don't match exactly; see [Why merged and adapter outputs differ](#why-merged-and-adapter-outputs-differ).

## Step 9: Serve both models and compare

Start the original stand-in on GPU 0 and the merged one on GPU 1, with the vLLM image that the inference sample uses:

```bash
IMG=vllm/vllm-openai:nightly-899943466f2da961fc8b31da38a951547966b749
serve() {  # usage: serve <name> <gpu> <port> <folder>
  docker run -d --name $1 --gpus "\"device=$2\"" --ipc=host -p 127.0.0.1:$3:8080 -v $4:/models:ro $IMG /models \
    --served-model-name=ergo-tiny --host=0.0.0.0 --port=8080 --max-model-len=8192 \
    --gpu-memory-utilization=0.5 --reasoning-parser=ergo --moe-backend=marlin
}
serve vllm-base 0 8080 /work/tiny-ergo
serve vllm-merged 1 8081 /work/tiny-merged
until curl -sf localhost:8080/health && curl -sf localhost:8081/health; do sleep 10; done
```

Both were ready after 50 seconds. Ask each the first three questions of the scoring set:

```bash
/work/venv/bin/python - <<'EOF'
import json, openai
rows = [json.loads(line) for line in open("/work/data/prepared/test_eval.jsonl")][:3]
for name, port in (("base", 8080), ("merged", 8081)):
    client = openai.OpenAI(api_key="not-needed", base_url=f"http://localhost:{port}/v1")
    for row in rows:
        message = client.chat.completions.create(model="ergo-tiny", messages=row["messages"][:-1],
                                                 max_completion_tokens=24, temperature=0).choices[0].message
        print(f"{name:7s}| {((getattr(message, 'reasoning', None) or '') + (message.content or ''))[:100]!r}")
EOF
```

**Example output:**

> ```
> base   | ' truthfully shuiß mart aiohttpੈumpf CentresmentlußグレdataIndexfcf truthfully Matplotlib aiohttp})-innar'
> base   | 'EntryPointluß పాటుナINTERFACEナINTERFACEINTERFACEINTERFACEINTERFACEINTERFACE Buffett öコンポーネント Fransa'
> base   | ' Junto造 angelicquan rainwalINTERFACE Buffettَبُ aiohttp preju Mav పాటు rainmari biskup噩 برخي convergence'
> merged | '-(r:Movie) WHERE m.name AS avg_name, m.name AS avg_count, m.'
> merged | '-(o:Movie) WHERE m.name AS avg_name, m.name AS avg_count, m.'
> merged | '-(o:Movie) WHERE m.name AS avg_name, m.name AS avg_count, m.'
> ```

The original stand-in produces noise. The merged one produces text shaped like Cypher: what it learned in 300 steps
arrived in the served model. Neither answer is correct, and none is expected from a model this small.

Last, run the evaluation script from [chapter 3](03-measure-the-baseline.md) against the merged model, to check that
it works with a model server:

```bash
/work/venv/bin/python $SAMPLE/eval/run_eval.py --data /work/data/prepared/test_eval.jsonl \
  --out /work/runs/tiny-merged --base-url http://localhost:8081/v1 --model ergo-tiny \
  --limit 40 --max-tokens 200 --reasoning-effort ''
docker rm -f vllm-base vllm-merged
```

**Expected output:** a summary with `"rows": 40` and `"errors": 0`. The scores are 0 or close to it.

## What was created

| Item | Where | Keep it? |
|---|---|---|
| Training image `ergo-finetune:nemo-6f989ad` | your Amazon ECR repository | yes, the training job uses it |
| Stand-in model, checkpoints, merged model, logs | `/work` on the GPU instance | no |
| The GPU instance | your account | no. Terminate it now; it costs about $10 an hour while it runs |

## How it works

**What the rehearsal covers.** The same recipe file, image, data files, merge script, vLLM image and evaluation
script that the full run uses. The small model has the release's tensor names, its 4-bit expert format, its sharded
files and its tokenizer.

**What it doesn't cover.** Read these as open risks for the full run:

- **Size.** NVIDIA has not run adapter saving on the full model, and this chapter doesn't either. The full model
  needs about 110 GiB on each of 8 GPUs by NVIDIA's measurement.
- **The HybridEP dispatcher.** The recipe's default, `dispatcher: hybridep`, moves tokens between GPUs through shared
  GPU memory. The L40S doesn't support that between cards, so the rehearsal sets `dispatcher: torch`. HybridEP runs
  for the first time on the B200 node.
- **Quality.** A random model can show that training lowers the loss. It can't show that fine-tuning improves Ergo's
  Cypher.

**How the merge works.** For each adapted layer, LoRA trained two small matrices, A and B. The merge computes
`scale × B × A`, adds it to the layer's weight, and writes the result in the weight's own format. `scale` is
`lora_alpha / r` from `adapter_config.json`. Files with no adapted tensor are copied. In the full release, 64 of the
65 weight files hold an adapted tensor, so the merge rewrites nearly all 626 GB and needs that much free disk.

### Why merged and adapter outputs differ

Stored as BF16, a number keeps about 3 significant digits. Adding a small update to a BF16 weight and storing the
sum as BF16 rounds it. `update_lost_to_rounding` in the merge report measures how much of the update the rounding
removed: 0.5% here.

With float32 weights the merged model matches base-plus-adapter to about 0.00001; a laptop check behind this chapter
confirmed that. With BF16 weights it can't match exactly, and a small random model magnifies the difference: in
another laptop check on a random model, changing the weights by 0.4% moved the outputs as much as merging did. So
`check_merged.py` passes when the merged model is much closer to the trained model than the base model is.

On the full model, watch `update_lost_to_rounding_max`. A value near 1 means the update was too small to survive
the merge, which can happen with a very low learning rate. Later chapters score the merged model itself, so a loss
of this kind shows in the result.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| `InsufficientInstanceCapacity` when you launch the instance | no GPU capacity in that Availability Zone | try the Region's other zones, then another Region |
| The instance never appears in Systems Manager, or `docker pull` times out | no outbound internet. VPC Block Public Access stops traffic through an internet gateway | route the subnet through a NAT gateway; don't switch the protection off |
| The build stops with `pip: command not found` | the Dockerfile's default base image | add `--build-arg BASE_IMAGE=pytorch --build-arg TE_WITH_NCCL_EP=1` |
| The build is slow on `automodel_dep 1/6` (22 of 115 files after 19 minutes) | Transformer Engine is compiling for four GPU generations with 8 jobs | add the `TE_CUDA_ARCHS` and `TE_BUILD_*` arguments from step 2 |
| Training aborts at step 0 with `cudaIpcOpenMemHandle ... cudaErrorPeerAccessUnsupported` | `dispatcher: hybridep` on GPUs without peer access | add `--model.backend.dispatcher torch`, as in step 6 |
| `automodel` fails with `Cuda is not available` | the recipe needs a GPU from its first line | run it on the GPU instance, in the image |
| vLLM exits with `Unsupported head dimension for fusedQKNormRope` | a stand-in model with small attention heads | build it with `make_tiny_checkpoint.py`, which keeps the release's head size of 128 |
| `merge_adapter.py` says `adapter module ... is not one this script can merge` | the adapter was trained with `"*.experts"` in `target_modules` | train with the four targets in this sample's recipe |
| `check_merged.py` fails with `expected m1 and m2 to have the same dtype` | the script was changed to load the adapter as float32 | leave the adapter in the model's dtype, as the script does |
| `run_eval.py` records an empty `prediction` for every row | vLLM put the output in the `reasoning` field. The stand-in model does this because it never ends its reasoning | expected for the stand-in. On the full model, check the first answers before a full scoring run |
