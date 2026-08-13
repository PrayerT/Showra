terraform {
  required_version = ">= 1.10.0"

  backend "oss" {
    bucket  = "showra-tofu-state-cn-beijing-example"
    prefix  = "showra/pilot/foundation"
    key     = "terraform.tfstate"
    region  = "cn-beijing"
    profile = "default"
    encrypt = true
    acl     = "private"
  }

  required_providers {
    alicloud = {
      source  = "aliyun/alicloud"
      version = "~> 1.288.0"
    }
  }
}

provider "alicloud" {
  region  = var.region
  profile = var.alicloud_profile
}
