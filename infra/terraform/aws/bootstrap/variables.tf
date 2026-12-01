variable "region" {
  description = "AWS region for the state bucket and all project resources"
  type        = string
  default     = "ap-south-1" # Mumbai
}

variable "github_repository" {
  description = "owner/repo allowed to assume the GitHub Actions role"
  type        = string
  default     = "pushkarchoudhari/sentinel-sre-platform"
}
