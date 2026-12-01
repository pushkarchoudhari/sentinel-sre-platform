variable "region" {
  type    = string
  default = "ap-south-1"
}

variable "cluster_name" {
  type    = string
  default = "sentinel"
}

variable "kubernetes_version" {
  description = "EKS Kubernetes version; check it is in standard support: aws eks describe-cluster-versions"
  type        = string
  default     = "1.35"
}

variable "vpc_cidr" {
  type    = string
  default = "10.42.0.0/16"
}

variable "node_instance_types" {
  description = "Several types make spot capacity easier to get"
  type        = list(string)
  default     = ["t3.medium", "t3a.medium"]
}

variable "api_allowed_cidrs" {
  description = "CIDRs allowed to reach the Kubernetes API. GitHub-hosted runners have changing IPs, so this is open by default; authentication is still required."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "extra_admin_principal_arns" {
  description = "Extra IAM user/role ARNs given cluster-admin (e.g. your own user, for kubectl from a codespace)"
  type        = list(string)
  default     = []
}
