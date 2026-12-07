provider "aws" {
  region = "eu-west-2"
}

module "off_hours" {
  source = "../.."
  # source = "github.com/geek0ps/aws-ecs-eks-off-hours-scheduler"

  enable_ecs        = true
  ecs_cluster_names = ["dev-services"]

  enable_eks        = true
  eks_cluster_names = ["dev-platform"]

  # Off 19:00–07:00 on weekdays and all weekend, London time.
  timezone            = "Europe/London"
  schedule_scale_down = "cron(0 19 ? * MON-FRI *)"
  schedule_scale_up   = "cron(0 7 ? * MON-FRI *)"

  tags = { Environment = "dev", ManagedBy = "terraform" }
}

output "functions" {
  value = module.off_hours.lambda_functions
}
