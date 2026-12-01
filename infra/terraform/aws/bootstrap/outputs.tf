output "state_bucket" {
  description = "Set as GitHub repo variable TF_STATE_BUCKET"
  value       = aws_s3_bucket.tfstate.bucket
}

output "github_actions_role_arn" {
  description = "Set as GitHub repo variable AWS_ROLE_ARN"
  value       = aws_iam_role.github_actions.arn
}

output "region" {
  description = "Set as GitHub repo variable AWS_REGION"
  value       = var.region
}
