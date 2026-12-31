variable "region" {
  type    = string
  default = "us-west-2"
}

variable "name" {
  type        = string
  default     = "ai-inbox"
  description = "Prefix of every resource name."

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{1,19}[a-z0-9]$", var.name))
    error_message = "Use 3 to 21 lowercase letters, digits and hyphens: load balancer names are short."
  }
}

variable "image" {
  type        = string
  description = "The API image built from api/Dockerfile for linux/amd64, in ECR or a public registry."
}

# Apart from `image`, so that a new image can migrate before the API takes it (../README.md).
variable "migration_image" {
  type        = string
  description = "The image the migration task runs. The same value as `image`, except during an upgrade."
}

variable "ecr_repository_arn" {
  type        = string
  default     = null
  description = "The private ECR repository that holds both images. Leave unset for a public registry."
}

variable "certificate_arn" {
  type        = string
  description = "An issued ACM certificate, in the same region, for the name that will point at the load balancer."
}

variable "supabase_url" {
  type        = string
  description = "The Supabase project whose sign-ins the API accepts (https://<ref>.supabase.co)."
}

# The two passwords have no default: they are never written in a file of this repository.
variable "admin_password" {
  type        = string
  sensitive   = true
  description = "RDS master user. Only the migration task uses it."

  validation {
    condition     = can(regex("^[!#-.0-?A-~]{16,128}$", var.admin_password))
    error_message = "Use 16 to 128 printable ASCII characters without a space, \", / or @ (RDS refuses them)."
  }
}

variable "app_password" {
  type        = string
  sensitive   = true
  description = "The inbox_app role, which the API logs in as."

  validation {
    condition     = length(var.app_password) >= 16
    error_message = "Use at least 16 characters."
  }
}
