data "aws_caller_identity" "current" {}
data "aws_region" "current" {}
data "aws_partition" "current" {}

locals {
  account = data.aws_caller_identity.current.account_id
  region  = data.aws_region.current.region
  arn     = "arn:${data.aws_partition.current.partition}"

  # handler name => which schedule triggers it
  functions = merge(
    var.enable_ecs ? { ecs_scale_down = "down", ecs_scale_up = "up" } : {},
    var.enable_eks ? { eks_scale_down = "down", eks_scale_up = "up" } : {},
  )
}

# ---------------------------------------------------------------- DynamoDB
# Holds each resource's original size between scale-down and scale-up.

resource "aws_dynamodb_table" "state" {
  name         = "${var.name}-state"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "resource_type"
  range_key    = "resource_arn"

  attribute {
    name = "resource_type"
    type = "S"
  }

  attribute {
    name = "resource_arn"
    type = "S"
  }

  point_in_time_recovery {
    enabled = true
  }

  tags = var.tags
}

# ---------------------------------------------------------------- Lambda

data "archive_file" "scheduler" {
  type        = "zip"
  source_file = "${path.module}/lambda/scheduler.py"
  output_path = "${path.module}/.build/scheduler.zip"
}

resource "aws_cloudwatch_log_group" "fn" {
  for_each = local.functions

  name              = "/aws/lambda/${var.name}-${replace(each.key, "_", "-")}"
  retention_in_days = var.log_retention_days
  tags              = var.tags
}

resource "aws_lambda_function" "fn" {
  for_each = local.functions

  function_name    = "${var.name}-${replace(each.key, "_", "-")}"
  description      = "Off-hours scheduler: ${replace(each.key, "_", " ")}"
  role             = aws_iam_role.lambda.arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = "scheduler.${each.key}"
  timeout          = 300
  memory_size      = 256
  filename         = data.archive_file.scheduler.output_path
  source_code_hash = data.archive_file.scheduler.output_base64sha256

  environment {
    variables = {
      CONFIG_TABLE      = aws_dynamodb_table.state.name
      ECS_CLUSTER_NAMES = join(",", var.ecs_cluster_names)
      EKS_CLUSTER_NAMES = join(",", var.eks_cluster_names)
    }
  }

  depends_on = [aws_cloudwatch_log_group.fn]
  tags       = var.tags
}

# ---------------------------------------------------------------- IAM: Lambda
# Least privilege: only the named clusters, only this table, only these log groups.

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "lambda" {
  name               = "${var.name}-lambda"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
  tags               = var.tags
}

data "aws_iam_policy_document" "lambda" {
  statement {
    sid       = "State"
    actions   = ["dynamodb:PutItem", "dynamodb:Query", "dynamodb:DeleteItem"]
    resources = [aws_dynamodb_table.state.arn]
  }

  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = [for g in aws_cloudwatch_log_group.fn : "${g.arn}:*"]
  }

  dynamic "statement" {
    for_each = var.enable_ecs ? [1] : []
    content {
      sid       = "EcsList"
      actions   = ["ecs:ListServices"]
      resources = ["*"]
      condition {
        test     = "ArnEquals"
        variable = "ecs:cluster"
        values   = [for c in var.ecs_cluster_names : "${local.arn}:ecs:${local.region}:${local.account}:cluster/${c}"]
      }
    }
  }

  dynamic "statement" {
    for_each = var.enable_ecs ? [1] : []
    content {
      sid     = "EcsServices"
      actions = ["ecs:DescribeServices", "ecs:UpdateService"]
      resources = [
        for c in var.ecs_cluster_names : "${local.arn}:ecs:${local.region}:${local.account}:service/${c}/*"
      ]
    }
  }

  dynamic "statement" {
    for_each = var.enable_eks ? [1] : []
    content {
      sid       = "EksList"
      actions   = ["eks:ListNodegroups"]
      resources = [for c in var.eks_cluster_names : "${local.arn}:eks:${local.region}:${local.account}:cluster/${c}"]
    }
  }

  dynamic "statement" {
    for_each = var.enable_eks ? [1] : []
    content {
      sid     = "EksNodegroups"
      actions = ["eks:DescribeNodegroup", "eks:UpdateNodegroupConfig"]
      resources = [
        for c in var.eks_cluster_names : "${local.arn}:eks:${local.region}:${local.account}:nodegroup/${c}/*/*"
      ]
    }
  }
}

resource "aws_iam_role_policy" "lambda" {
  name   = "scheduler"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.lambda.json
}

# ---------------------------------------------------------------- EventBridge Scheduler
# EventBridge Scheduler (not an EventBridge rule), so schedules follow a time
# zone, including daylight saving changes.

data "aws_iam_policy_document" "scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account]
    }
  }
}

resource "aws_iam_role" "scheduler" {
  name               = "${var.name}-scheduler"
  assume_role_policy = data.aws_iam_policy_document.scheduler_assume.json
  tags               = var.tags
}

resource "aws_iam_role_policy" "scheduler" {
  name = "invoke"
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "lambda:InvokeFunction"
      Resource = [for f in aws_lambda_function.fn : f.arn]
    }]
  })
}

resource "aws_scheduler_schedule_group" "this" {
  name = var.name
  tags = var.tags
}

resource "aws_scheduler_schedule" "fn" {
  for_each = local.functions

  name                         = replace(each.key, "_", "-")
  group_name                   = aws_scheduler_schedule_group.this.name
  schedule_expression          = each.value == "down" ? var.schedule_scale_down : var.schedule_scale_up
  schedule_expression_timezone = var.timezone
  state                        = var.enabled ? "ENABLED" : "DISABLED"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_lambda_function.fn[each.key].arn
    role_arn = aws_iam_role.scheduler.arn

    retry_policy {
      maximum_retry_attempts = 2
    }
  }
}

# ---------------------------------------------------------------- Alarms

resource "aws_cloudwatch_metric_alarm" "errors" {
  for_each = var.alarm_sns_topic_arn == null ? {} : local.functions

  alarm_name          = "${var.name}-${replace(each.key, "_", "-")}-errors"
  alarm_description   = "Off-hours scheduler ${replace(each.key, "_", " ")} failed for at least one resource"
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.fn[each.key].function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [var.alarm_sns_topic_arn]
  tags                = var.tags
}
