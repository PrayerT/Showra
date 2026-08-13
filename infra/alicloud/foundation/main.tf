locals {
  common_tags = {
    Project     = "Showra"
    Environment = "pilot"
    ManagedBy   = "OpenTofu"
    Repository  = "Showra"
  }

  vswitches = {
    app_a = {
      cidr = "10.60.0.0/20"
      zone = var.availability_zones[0]
    }
    app_b = {
      cidr = "10.60.16.0/20"
      zone = var.availability_zones[1]
    }
    data_a = {
      cidr = "10.60.32.0/24"
      zone = var.availability_zones[0]
    }
    data_b = {
      cidr = "10.60.33.0/24"
      zone = var.availability_zones[1]
    }
  }
}

resource "alicloud_resource_manager_resource_group" "showra" {
  resource_group_name = "showra-pilot"
  display_name        = "Showra Pilot"
  tags                = local.common_tags

  lifecycle {
    prevent_destroy = true
  }
}

resource "alicloud_vpc" "showra" {
  vpc_name          = "showra-pilot-vpc"
  cidr_block        = "10.60.0.0/16"
  description       = "Dedicated Showra Pilot VPC; pre-existing account resources are out of scope"
  resource_group_id = alicloud_resource_manager_resource_group.showra.id
  enable_ipv6       = false
  tags              = local.common_tags

  lifecycle {
    prevent_destroy = true
  }
}

resource "alicloud_vswitch" "showra" {
  for_each = local.vswitches

  vpc_id       = alicloud_vpc.showra.id
  zone_id      = each.value.zone
  cidr_block   = each.value.cidr
  vswitch_name = "showra-pilot-${replace(each.key, "_", "-")}"
  description  = "Dedicated Showra Pilot ${replace(each.key, "_", " ")} subnet"
  tags         = merge(local.common_tags, { Tier = startswith(each.key, "app") ? "application" : "data" })

  lifecycle {
    prevent_destroy = true
  }
}

resource "alicloud_security_group" "application" {
  security_group_name = "showra-pilot-application"
  description         = "Showra Pilot application isolation; ingress rules are added with workloads"
  vpc_id              = alicloud_vpc.showra.id
  resource_group_id   = alicloud_resource_manager_resource_group.showra.id
  inner_access_policy = "Drop"
  security_group_type = "normal"
  tags                = merge(local.common_tags, { Tier = "application" })

  lifecycle {
    prevent_destroy = true
  }
}

resource "alicloud_security_group" "data" {
  security_group_name = "showra-pilot-data"
  description         = "Showra Pilot data isolation; no public ingress is permitted"
  vpc_id              = alicloud_vpc.showra.id
  resource_group_id   = alicloud_resource_manager_resource_group.showra.id
  inner_access_policy = "Drop"
  security_group_type = "normal"
  tags                = merge(local.common_tags, { Tier = "data" })

  lifecycle {
    prevent_destroy = true
  }
}

resource "alicloud_oss_bucket" "tofu_state" {
  bucket            = "showra-tofu-state-cn-beijing-example"
  storage_class     = "Standard"
  redundancy_type   = "ZRS"
  resource_group_id = alicloud_resource_manager_resource_group.showra.id
  tags              = merge(local.common_tags, { Purpose = "iac-state" })

  lifecycle {
    prevent_destroy = true
    ignore_changes = [
      acl,
      server_side_encryption_rule,
      versioning,
    ]
  }
}

resource "alicloud_oss_bucket_acl" "tofu_state" {
  bucket = alicloud_oss_bucket.tofu_state.bucket
  acl    = "private"
}

resource "alicloud_oss_bucket_versioning" "tofu_state" {
  bucket = alicloud_oss_bucket.tofu_state.bucket
  status = "Enabled"
}

resource "alicloud_oss_bucket_server_side_encryption" "tofu_state" {
  bucket        = alicloud_oss_bucket.tofu_state.bucket
  sse_algorithm = "AES256"
}

resource "alicloud_oss_bucket_public_access_block" "tofu_state" {
  bucket              = alicloud_oss_bucket.tofu_state.bucket
  block_public_access = true
}

resource "alicloud_ots_instance" "tofu_lock" {
  name               = "showra-lock-example"
  description        = "Dedicated OpenTofu state lock for Showra"
  instance_type      = "Capacity"
  network_type_acl   = ["VPC", "INTERNET"]
  network_source_acl = ["TRUST_PROXY"]
  resource_group_id  = alicloud_resource_manager_resource_group.showra.id
  tags               = merge(local.common_tags, { Purpose = "iac-state-lock" })

  lifecycle {
    prevent_destroy = true
  }
}

resource "alicloud_ots_table" "tofu_lock" {
  count = var.enable_state_lock ? 1 : 0

  instance_name = alicloud_ots_instance.tofu_lock.name
  table_name    = "showra_tofu_state_lock"
  time_to_live  = -1
  max_version   = 1
  enable_sse    = true
  sse_key_type  = "SSE_KMS_SERVICE"

  primary_key {
    name = "LockID"
    type = "String"
  }

  lifecycle {
    prevent_destroy = true
  }
}
