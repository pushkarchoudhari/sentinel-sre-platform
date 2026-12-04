# VPC + EKS cluster + ECR repository for the payment service.
#
# Cost per hour while running (ap-south-1, approximate): EKS control plane $0.10,
# one NAT gateway ~$0.05, two t3.medium spot nodes ~$0.03, NLB ~$0.03.
# Create it, test, destroy it: never leave it running (see .github/workflows/aws.yml,
# which also destroys it every night as a safety net).

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.74"
    }
  }
  # Bucket and region are passed at init time:
  #   terraform init -backend-config="bucket=<TF_STATE_BUCKET>" -backend-config="region=<AWS_REGION>"
  backend "s3" {
    key          = "eks/terraform.tfstate"
    use_lockfile = true # S3-native state locking, no DynamoDB table needed
    encrypt      = true
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project   = "sentinel-sre-platform"
      ManagedBy = "terraform"
      Stack     = "eks"
    }
  }
}

data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  azs = slice(data.aws_availability_zones.available.names, 0, 2)
}

# ---------------------------------------------------------------- network

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 6.9"

  name = var.cluster_name
  cidr = var.vpc_cidr
  azs  = local.azs

  # Nodes live in private subnets; only load balancers are public.
  private_subnets = [for i, _ in local.azs : cidrsubnet(var.vpc_cidr, 4, i)]
  public_subnets  = [for i, _ in local.azs : cidrsubnet(var.vpc_cidr, 8, 48 + i)]

  enable_nat_gateway   = true
  single_nat_gateway   = true # one NAT instead of one per AZ: cheaper, less resilient
  enable_dns_hostnames = true

  # Tags the AWS cloud controller uses to pick subnets for load balancers.
  public_subnet_tags  = { "kubernetes.io/role/elb" = "1" }
  private_subnet_tags = { "kubernetes.io/role/internal-elb" = "1" }
}

# ---------------------------------------------------------------- cluster

module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 21.30"

  name               = var.cluster_name
  kubernetes_version = var.kubernetes_version

  # STANDARD: when this version leaves standard support, EKS upgrades the cluster
  # instead of silently moving it to extended support (which costs 6x more).
  upgrade_policy = { support_type = "STANDARD" }

  endpoint_public_access       = true
  endpoint_public_access_cidrs = var.api_allowed_cidrs

  # Whoever runs terraform apply (the GitHub Actions role) becomes cluster admin.
  enable_cluster_creator_admin_permissions = true
  access_entries                           = local.extra_admin_access_entries

  enabled_log_types                      = ["api", "audit"]
  cloudwatch_log_group_retention_in_days = 3

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.private_subnets

  addons = {
    vpc-cni = {
      before_compute = true
    }
    eks-pod-identity-agent = {
      before_compute = true
    }
    kube-proxy     = {}
    coredns        = {}
    metrics-server = {} # needed by the HPA
    aws-ebs-csi-driver = {
      # Volumes for the Postgres ledger. Its IAM permissions come via EKS Pod Identity.
      pod_identity_association = [{
        role_arn        = module.ebs_csi_pod_identity.iam_role_arn
        service_account = "ebs-csi-controller-sa"
      }]
    }
  }

  eks_managed_node_groups = {
    default = {
      ami_type       = "AL2023_x86_64_STANDARD"
      capacity_type  = "SPOT" # ~70% cheaper; pods must tolerate node loss (PDB + 2 replicas)
      instance_types = var.node_instance_types
      min_size       = 1
      max_size       = 3
      desired_size   = 2
      disk_size      = 20
    }
  }
}

locals {
  # Optional: let your own IAM user/role run kubectl against the cluster too.
  extra_admin_access_entries = {
    for arn in var.extra_admin_principal_arns : arn => {
      principal_arn = arn
      policy_associations = {
        admin = {
          policy_arn   = "arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
          access_scope = { type = "cluster" }
        }
      }
    }
  }
}

# IAM role the EBS CSI driver assumes through EKS Pod Identity (no static keys).
module "ebs_csi_pod_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "~> 2.12"

  name                      = "${var.cluster_name}-ebs-csi"
  attach_aws_ebs_csi_policy = true
}

# ---------------------------------------------------------------- registry

resource "aws_ecr_repository" "payment_service" {
  name                 = "payment-service"
  image_tag_mutability = "IMMUTABLE" # a tag always points at the same image
  force_delete         = true        # allow terraform destroy while images exist

  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "payment_service" {
  repository = aws_ecr_repository.payment_service.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "Keep the last 10 images"
      selection = {
        tagStatus   = "any"
        countType   = "imageCountMoreThan"
        countNumber = 10
      }
      action = { type = "expire" }
    }]
  })
}
