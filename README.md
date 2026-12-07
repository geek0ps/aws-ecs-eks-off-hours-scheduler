# AWS off-hours scheduler for ECS and EKS

A Terraform module that turns non-production **Amazon ECS** services and **Amazon EKS** managed node groups off outside working hours and back on in the morning. **EventBridge Scheduler** triggers **AWS Lambda**, which records each resource's real size in **Amazon DynamoDB** before scaling it to zero, then restores exactly that size.

![Architecture: EventBridge Scheduler invokes four Lambda functions that save sizes to DynamoDB and scale ECS services and EKS managed node groups, with CloudWatch alarms to SNS](images/architecture.svg)

With the default schedule (off 19:00–07:00 on weekdays and all weekend), resources are off for **108 of the 168 hours in a week, about 64%**. For example, a dev EKS node group of 3 × `m5.large` on demand in us-east-1 saves roughly $135/month on EC2 alone.

## AWS services used

| Service | What it does here |
|---|---|
| **EventBridge Scheduler** | Runs scale-down and scale-up in a named time zone, so 07:00 stays 07:00 across daylight saving. Schedules can be paused with `enabled = false`. |
| **AWS Lambda** (Python 3.12, arm64) | Four functions from one file, [`lambda/scheduler.py`](lambda/scheduler.py): `ecs-scale-down`, `ecs-scale-up`, `eks-scale-down`, `eks-scale-up`. |
| **Amazon ECS** | Every service in the named clusters goes to `desiredCount = 0`, then back to its saved count. Fargate and EC2 launch types. |
| **Amazon EKS** | Every managed node group goes to `minSize = 0, desiredSize = 0` through `UpdateNodegroupConfig`, then back to its saved min/max/desired. |
| **Amazon DynamoDB** | On-demand table holding the saved sizes, with point-in-time recovery. Conditional writes mean a second scale-down never overwrites a real size with zero. |
| **Amazon CloudWatch** | Log groups with retention, and an `Errors` alarm per function when `alarm_sns_topic_arn` is set. |
| **Amazon SNS** | Your topic, notified when a run fails for any resource. |
| **AWS IAM** | Two least-privilege roles. The Scheduler role can only invoke these four functions. The Lambda role can only touch the named clusters, this table and these log groups. |

### Why EKS node groups go through the EKS API

A managed node group's Auto Scaling group belongs to EKS. Editing it directly leaves the node group's own scaling config out of step, and EKS can put the group back on its next update. `eks:UpdateNodegroupConfig` changes the node group itself, so EKS and the Auto Scaling group agree.

## Usage

```hcl
module "off_hours" {
  source = "github.com/geek0ps/aws-ecs-eks-off-hours-scheduler"

  enable_ecs        = true
  ecs_cluster_names = ["dev-services"]

  enable_eks        = true
  eks_cluster_names = ["dev-platform"]

  timezone            = "Europe/London"
  schedule_scale_down = "cron(0 19 ? * MON-FRI *)"
  schedule_scale_up   = "cron(0 7 ? * MON-FRI *)"

  alarm_sns_topic_arn = aws_sns_topic.ops.arn # optional
}
```

A runnable version is in [`examples/basic`](examples/basic/main.tf).

Try it by hand before trusting the schedule:

```bash
aws lambda invoke --function-name off-hours-scheduler-eks-scale-down out.json && cat out.json
```

```bash
aws dynamodb scan --table-name off-hours-scheduler-state
```

```bash
aws lambda invoke --function-name off-hours-scheduler-eks-scale-up out.json && cat out.json
```

Each run returns and logs `{"action", "changed", "skipped", "failed"}`. If any resource fails, the invocation fails too, so the alarm fires, and the saved record stays in DynamoDB for the next scale-up.

## Inputs

| Name | Description | Default |
|---|---|---|
| `name` | Prefix for every resource | `"off-hours-scheduler"` |
| `enable_ecs` | Scale ECS services | `false` |
| `ecs_cluster_names` | ECS clusters to scale | `[]` |
| `enable_eks` | Scale EKS managed node groups | `false` |
| `eks_cluster_names` | EKS clusters to scale | `[]` |
| `schedule_scale_down` | EventBridge Scheduler `cron()` / `rate()` expression | `"cron(0 19 ? * MON-FRI *)"` |
| `schedule_scale_up` | Same, for scale-up | `"cron(0 7 ? * MON-FRI *)"` |
| `timezone` | IANA time zone for both schedules | `"UTC"` |
| `enabled` | `false` pauses both schedules | `true` |
| `log_retention_days` | CloudWatch Logs retention | `30` |
| `alarm_sns_topic_arn` | SNS topic for failure alarms | `null` |
| `tags` | Tags for every resource | `{}` |

## Outputs

| Name | Description |
|---|---|
| `dynamodb_table` | Name of the table holding saved sizes |
| `lambda_functions` | Function names, keyed by handler |
| `schedules` | EventBridge Scheduler schedule ARNs, keyed by handler |

## What it doesn't cover

- **ECS Service Auto Scaling:** if a service has a scalable target with `MinCapacity > 0`, Application Auto Scaling will raise it again. Set the minimum to 0 for those services, or suspend scaling.
- **EKS beyond managed node groups:** self-managed node groups, Karpenter nodes and Fargate profiles aren't touched. With Karpenter, scale the workloads down instead and let it remove the nodes.
- **The EKS control plane** still bills $0.10/h. Only the worker nodes stop.
- **Pod disruption budgets** can slow down draining when a node group scales to zero.

The module itself costs cents a month: a few Lambda invocations, a handful of DynamoDB requests and the logs.

## Testing

```bash
python3 tests/test_scheduler.py
```

The test runs all four handlers against in-memory fakes of ECS, EKS and DynamoDB, so it needs no AWS account and no boto3. It covers:
- more than one page of ECS services
- a second scale-down run
- a partial failure that is retried on the next scale-up
- EKS restore of min/max/desired

CI also runs `terraform fmt` and `terraform validate`.

## License

Apache 2.0. See [LICENSE](LICENSE).
