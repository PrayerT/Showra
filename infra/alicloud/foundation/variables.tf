variable "region" {
  description = "Alibaba Cloud region used by the domestic Showra deployment."
  type        = string
  default     = "cn-beijing"

  validation {
    condition     = var.region == "cn-beijing"
    error_message = "The domestic Showra architecture is pinned to cn-beijing."
  }
}

variable "alicloud_profile" {
  description = "Alibaba Cloud CLI profile. Credentials remain outside the repository."
  type        = string
  default     = "default"
}

variable "availability_zones" {
  description = "Two Beijing availability zones selected after a live capacity check."
  type        = list(string)
  default     = ["cn-beijing-f", "cn-beijing-h"]

  validation {
    condition = (
      length(var.availability_zones) == 2 &&
      length(distinct(var.availability_zones)) == 2 &&
      alltrue([for zone in var.availability_zones : startswith(zone, "cn-beijing-")])
    )
    error_message = "Exactly two distinct cn-beijing availability zones are required."
  }
}

variable "enable_state_lock" {
  description = "Create the TableStore lock table after the account service is explicitly enabled."
  type        = bool
  default     = false
}
