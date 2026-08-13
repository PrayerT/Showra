variable "region" {
  description = "Alibaba Cloud region for the Showra Pilot data plane."
  type        = string
  default     = "cn-beijing"

  validation {
    condition     = var.region == "cn-beijing"
    error_message = "The approved Showra Pilot region is cn-beijing."
  }
}

variable "alicloud_profile" {
  description = "Alibaba Cloud CLI profile used by OpenTofu."
  type        = string
  default     = "default"
}
