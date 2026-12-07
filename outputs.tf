output "dynamodb_table" {
  description = "Table holding each resource's original size while it is scaled down."
  value       = aws_dynamodb_table.state.name
}

output "lambda_functions" {
  description = "Lambda function names, keyed by handler (ecs_scale_down, ecs_scale_up, eks_scale_down, eks_scale_up)."
  value       = { for k, f in aws_lambda_function.fn : k => f.function_name }
}

output "schedules" {
  description = "EventBridge Scheduler schedule ARNs, keyed by handler."
  value       = { for k, s in aws_scheduler_schedule.fn : k => s.arn }
}
