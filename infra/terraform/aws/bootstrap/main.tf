# One-time bootstrap, applied by hand with your own AWS credentials (local state).
# Creates what the main stack and GitHub Actions need before they can run:
#   - S3 bucket for Terraform state (versioned, encrypted, private; S3-native locking)
#   - GitHub Actions OIDC provider + IAM role, so CI gets short-lived credentials
#     instead of long-lived access keys stored as secrets
#
#   cd infra/terraform/aws/bootstrap
#   terraform init && terraform apply

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.74"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project   = "sentinel-sre-platform"
      ManagedBy = "terraform"
      Stack     = "bootstrap"
    }
  }
}

data "aws_caller_identity" "current" {}

# ---------------------------------------------------------------- state bucket

resource "aws_s3_bucket" "tfstate" {
  # Account ID keeps the globally unique bucket name predictable.
  bucket = "sentinel-sre-tfstate-${data.aws_caller_identity.current.account_id}"
}

resource "aws_s3_bucket_versioning" "tfstate" {
  bucket = aws_s3_bucket.tfstate.id
  versioning_configuration {
    status = "Enabled"
  }
}

# SSE-S3 instead of a customer-managed KMS key: a CMK costs ~$1/month even while the
# rest of the project is destroyed. The bucket is private, versioned and only reachable
# by the account and the CI role. For production state, use SSE-KMS with a CMK.
#trivy:ignore:AWS-0132
resource "aws_s3_bucket_server_side_encryption_configuration" "tfstate" {
  bucket = aws_s3_bucket.tfstate.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_public_access_block" "tfstate" {
  bucket                  = aws_s3_bucket.tfstate.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "tfstate" {
  bucket = aws_s3_bucket.tfstate.id
  rule {
    id     = "expire-old-state-versions"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days = 30
    }
  }
}

# ---------------------------------------------------------------- GitHub OIDC

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "github_trust" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    # Only workflow jobs that run in the repo's "aws" GitHub environment can assume
    # the role: not forks, not other branches' jobs, not other repos.
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${var.github_repository}:environment:aws"]
    }
  }
}

resource "aws_iam_role" "github_actions" {
  name                 = "sentinel-sre-github-actions"
  assume_role_policy   = data.aws_iam_policy_document.github_trust.json
  max_session_duration = 3600
}

# Creating a VPC + EKS cluster touches EC2, EKS, IAM, KMS, CloudWatch, ECR and S3,
# so a hand-written least-privilege policy would be long and brittle for a learning
# project. Trade-off: broad permissions, but only reachable from this repo's "aws"
# environment, and the account itself is a sandbox with a budget alert.
resource "aws_iam_role_policy_attachment" "github_actions_admin" {
  role       = aws_iam_role.github_actions.name
  policy_arn = "arn:aws:iam::aws:policy/AdministratorAccess"
}
