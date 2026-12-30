variable "subscription_id" {
  type        = string
  description = "The Azure subscription to plan against."
}

variable "location" {
  type    = string
  default = "westus2"
}

variable "name" {
  type        = string
  default     = "ai-inbox"
  description = "Prefix of every resource name."
}

variable "postgres_server_name" {
  type        = string
  description = "Unique across Azure: lowercase letters, digits and hyphens."
}

variable "image" {
  type        = string
  description = "The API image built from api/Dockerfile, in a registry that Azure can pull without a password."
}

# Apart from `image`, so that a new image can migrate before the API takes it (../README.md).
variable "migration_image" {
  type        = string
  description = "The image the migration job runs. The same value as `image`, except during an upgrade."
}

variable "supabase_url" {
  type        = string
  description = "The Supabase project whose sign-ins the API accepts (https://<ref>.supabase.co)."
}

# The two passwords have no default: they are never written in a file of this repository.
variable "admin_password" {
  type        = string
  sensitive   = true
  description = "PostgreSQL administrator. Only the migration job uses it."
}

variable "app_password" {
  type        = string
  sensitive   = true
  description = "The inbox_app role, which the API logs in as."
}
