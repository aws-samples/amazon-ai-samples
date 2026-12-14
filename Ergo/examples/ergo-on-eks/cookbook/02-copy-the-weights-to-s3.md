# 2. Copy the weights to S3

[Home](../README.md) · previous: [1. Before you start](01-before-you-start.md) · next: [3. Create the EKS cluster](03-create-the-eks-cluster.md)

Ergo's weights in a private S3 bucket in your account, in the same region as the cluster. The serving pod copies them from there every
time a GPU node starts. Pods never download weights from the internet.

## Time and cost

- A few hours, almost all of it waiting for the download and the upload.
- A temporary `c6in.4xlarge` with an 800 GB disk for those hours (a few dollars), and about $15 a month for 626 GB in
  S3 Standard.

## The model

| Repository on Hugging Face | Format | Size | Fits on one 8-GPU node |
|---|---|---|---|
| [`Amazon-FMR/Ergo`](https://huggingface.co/Amazon-FMR/Ergo) | MXFP4 (4-bit) | 626 GB | yes: this is the one to copy |
| `Amazon-FMR/Ergo-mxfp8` | MXFP8 | 1,167 GB | no |
| `Amazon-FMR/Ergo-bf16` | BF16 | 2,216 GB | no |

The repositories are not gated. The weights are released under the
[Amazon Ergo Open-Weights License](https://huggingface.co/Amazon-FMR/Ergo/blob/main/LICENSE.md); read it first. The copy in step 4
includes `LICENSE.md`, so the license stays with the weights in your bucket.

## Step 1: Create the bucket

Replace `<a-globally-unique-bucket-name>` with a bucket name of your choice, then run:

```bash
export ERGO_WEIGHTS_BUCKET=<a-globally-unique-bucket-name>
aws s3 mb s3://$ERGO_WEIGHTS_BUCKET --region $AWS_REGION
```

New buckets are private and encrypted (SSE-S3) by default. Confirm it:

```bash
aws s3api get-public-access-block --bucket $ERGO_WEIGHTS_BUCKET     # all four settings should be true
aws s3api get-bucket-encryption   --bucket $ERGO_WEIGHTS_BUCKET     # AES256
```

## Step 2: Create a role for the copy instance

The instance that does the copy gets a role that can write to the weights prefix of this bucket and nothing else, plus the AWS
managed policy that lets you connect with AWS Systems Manager Session Manager.

Run all of these on your machine, in the same shell as step 1:

```bash
cat > /tmp/ergo-copy-trust.json <<'EOF'
{ "Version": "2012-10-17", "Statement": [ { "Effect": "Allow", "Principal": { "Service": "ec2.amazonaws.com" }, "Action": "sts:AssumeRole" } ] }
EOF
cat > /tmp/ergo-copy-policy.json <<EOF
{ "Version": "2012-10-17", "Statement": [
  { "Effect": "Allow", "Action": ["s3:ListBucket"], "Resource": "arn:aws:s3:::$ERGO_WEIGHTS_BUCKET" },
  { "Effect": "Allow", "Action": ["s3:PutObject", "s3:AbortMultipartUpload"], "Resource": "arn:aws:s3:::$ERGO_WEIGHTS_BUCKET/ergo-mxfp4/*" } ] }
EOF
aws iam create-role --role-name ergo-weights-copy --assume-role-policy-document file:///tmp/ergo-copy-trust.json
aws iam put-role-policy --role-name ergo-weights-copy --policy-name write-weights-prefix \
  --policy-document file:///tmp/ergo-copy-policy.json
aws iam attach-role-policy --role-name ergo-weights-copy \
  --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
aws iam create-instance-profile --instance-profile-name ergo-weights-copy
aws iam add-role-to-instance-profile --instance-profile-name ergo-weights-copy --role-name ergo-weights-copy
```

## Step 3: Start a temporary EC2 instance

A laptop is too slow for 600 GB, and copying inside the Region avoids data-transfer charges. This cookbook used:

| Setting | Value | Why |
|---|---|---|
| Instance type | `c6in.4xlarge` | network-optimized; the copy is limited by network speed |
| Disk | one 800 GB gp3 volume, 6,000 IOPS, 1,000 MiB/s, encrypted | holds the 626 GB of weights between download and upload |
| Operating system | Amazon Linux 2023 | has Python and the AWS CLI |
| Network | your default VPC: a public subnet with a route to an internet gateway, and a public address | the instance needs outbound internet access to reach Hugging Face. No NAT gateway is needed |
| Security group | no inbound rules | nothing can connect to the instance; you reach it through Session Manager |
| Instance metadata | IMDSv2 required | |

Wait about 15 seconds after step 2 so that the new instance profile is visible to Amazon EC2. Then launch the instance and wait
until it is ready, which takes about 3 minutes:

```bash
AMI=$(aws ssm get-parameter --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
  --query Parameter.Value --output text)
SG=$(aws ec2 create-security-group --group-name ergo-weights-copy \
  --description "Ergo weights copy, no inbound rules" --query GroupId --output text)
INSTANCE_ID=$(aws ec2 run-instances --image-id $AMI --instance-type c6in.4xlarge \
  --iam-instance-profile Name=ergo-weights-copy --security-group-ids $SG --metadata-options HttpTokens=required \
  --block-device-mappings 'DeviceName=/dev/xvda,Ebs={VolumeSize=800,VolumeType=gp3,Iops=6000,Throughput=1000,Encrypted=true,DeleteOnTermination=true}' \
  --tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=ergo-weights-copy},{Key=project,Value=ergo-on-eks}]' \
  --query 'Instances[0].InstanceId' --output text)
aws ec2 wait instance-status-ok --instance-ids $INSTANCE_ID
```

Check that Session Manager can reach the instance:

```bash
aws ssm describe-instance-information --filters Key=InstanceIds,Values=$INSTANCE_ID \
  --query 'InstanceInformationList[0].PingStatus' --output text
```

**Expected output**:

> `Online`

> These commands use your default VPC. If your account has no default VPC, or has VPC Block Public Access turned on (chapter 1,
> step 3), the instance cannot reach Session Manager, Amazon S3 or Hugging Face from a public subnet. Use a private subnet behind a
> NAT gateway instead: add `--vpc-id <vpc>` to `create-security-group` and `--subnet-id <subnet>` to `run-instances`.

> If the launch fails with `InsufficientInstanceCapacity`, try another Availability Zone with `--subnet-id`, or a similar instance
> type such as `m6in.4xlarge` or `c6in.8xlarge`.

## Step 4: Download from Hugging Face and upload to S3

Open a shell on the instance. This needs the
[Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html)
for the AWS CLI; the EC2 console's **Connect** button with the **Session Manager** tab does the same without it:

```bash
aws ssm start-session --target $INSTANCE_ID
```

On the instance, replace `<your-bucket-name>` with the bucket name from step 1, then run this to start the copy:

```bash
export ERGO_WEIGHTS_BUCKET=<your-bucket-name>
sudo mkdir -p /data && sudo chown "$(id -un)" /data
python3 -m venv /data/venv
/data/venv/bin/pip install -U huggingface_hub
nohup sh -c "/data/venv/bin/hf download Amazon-FMR/Ergo --local-dir /data/ergo && aws s3 sync /data/ergo s3://$ERGO_WEIGHTS_BUCKET/ergo-mxfp4/ --exclude '.cache/*'" > /data/copy.log 2>&1 &
```

The copy runs in the background and continues when you close the session. The `--exclude` keeps the download tool's own bookkeeping
folder out of the bucket. To watch the progress, run this on the instance (Ctrl-C stops watching, not the copy):

```bash
tail -f /data/copy.log
```

The copy is finished when the checks in step 5 pass. If it is interrupted, run the `nohup` line again; both tools continue
where they stopped.

## Step 5: Check the upload

Do this before you terminate the instance. Run these on your machine. Check how much was uploaded:

```bash
aws s3 ls s3://$ERGO_WEIGHTS_BUCKET/ergo-mxfp4/ --recursive --summarize --human-readable | tail -2
```

**Expected output**:

> `Total Objects: 80`<br>
> `   Total Size: 583.1 GiB`

583.1 GiB is the same amount as 626 GB. A smaller number means the upload is incomplete. The model's `config.json` should be at the top
of the prefix:

```bash
aws s3 cp s3://$ERGO_WEIGHTS_BUCKET/ergo-mxfp4/config.json - | head -4
```

**Expected output**:

> `{`<br>
> `  "architectures": [`<br>
> `    "ErgoForCausalLM"`<br>
> `  ],`

The two checks from step 1 answer like this:

> `"BlockPublicAcls": true, "IgnorePublicAcls": true, "BlockPublicPolicy": true, "RestrictPublicBuckets": true`<br>
> `"SSEAlgorithm": "AES256"`

Keep `ERGO_WEIGHTS_BUCKET` exported; chapter 5 uses it.

## Step 6: Terminate the instance and delete the role

When the checks in step 5 pass, run these on your machine to remove the instance, its disk, the security group and the
role:

```bash
aws ec2 terminate-instances --instance-ids $INSTANCE_ID
aws ec2 wait instance-terminated --instance-ids $INSTANCE_ID
aws ec2 delete-security-group --group-id $SG
aws iam remove-role-from-instance-profile --instance-profile-name ergo-weights-copy --role-name ergo-weights-copy
aws iam delete-instance-profile --instance-profile-name ergo-weights-copy
aws iam detach-role-policy --role-name ergo-weights-copy \
  --policy-arn arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore
aws iam delete-role-policy --role-name ergo-weights-copy --policy-name write-weights-prefix
aws iam delete-role --role-name ergo-weights-copy
```

## How it works

The weights take this path later, when a GPU node starts:

```text
S3 bucket ──► S3 gateway endpoint ──► init container (aws s3 sync) ──► the node's disk ──► GPU memory
```

- The **S3 gateway endpoint** (created in chapter 5) keeps the copy on the AWS network. Without it the 626 GB would go through the NAT
  gateway and cost about $28 per copy.
- Only one identity in the cluster can read the weights: the service account `ergo-vllm`, through EKS Pod Identity, and only the
  `ergo-mxfp4/` prefix. Nodes and other pods cannot.
- A full copy from S3 to the node takes about 17 minutes on a p6-b200.48xlarge with the disk settings from chapter 5.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| `hf download` stops with "No space left on device" | the disk is smaller than the model | use about 1 TB; run the command again, it resumes |
| `aws s3 sync` fails with `AccessDenied` | the instance role does not allow the bucket or the prefix | check the policy from step 2; the prefix is `ergo-mxfp4/` |
| The object count or size is lower than expected | an interrupted upload | run `aws s3 sync` again |
