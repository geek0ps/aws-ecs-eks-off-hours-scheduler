variable "name" {
  type        = string
  default     = "off-hours-scheduler"
  description = "Prefix for every resource the module creates."
}

variable "enable_ecs" {
  type        = bool
  default     = false
  description = "Scale the services in ecs_cluster_names."
}

variable "enable_eks" {
  type        = bool
  default     = false
  description = "Scale the managed node groups in eks_cluster_names."
}

variable "ecs_cluster_names" {
  type        = list(string)
  default     = []
  description = "ECS clusters whose services are scaled to 0 off-hours."
}

variable "eks_cluster_names" {
  type        = list(string)
  default     = []
  description = "EKS clusters whose managed node groups are scaled to 0 off-hours."
}

variable "schedule_scale_down" {
  type        = string
  default     = "cron(0 19 ? * MON-FRI *)"
  description = "When to scale down, as an EventBridge Scheduler cron() or rate() expression, in var.timezone."
}

variable "schedule_scale_up" {
  type        = string
  default     = "cron(0 7 ? * MON-FRI *)"
  description = "When to scale back up, in var.timezone."
}

variable "timezone" {
  type        = string
  default     = "UTC"
  description = "IANA time zone for both schedules, e.g. Europe/London. Daylight saving is handled."
}

variable "enabled" {
  type        = bool
  default     = true
  description = "Set to false to pause both schedules without destroying anything."
}

variable "log_retention_days" {
  type        = number
  default     = 30
  description = "CloudWatch Logs retention for the Lambda functions."
}

variable "alarm_sns_topic_arn" {
  type        = string
  default     = null
  description = "If set, a CloudWatch alarm per function notifies this SNS topic when a run fails."
}

variable "tags" {
  type        = map(string)
  default     = {}
  description = "Tags for every resource."
}
