data "terraform_remote_state" "foundation" {
  backend = "oss"

  config = {
    bucket  = "showra-tofu-state-cn-beijing-example"
    prefix  = "showra/pilot/foundation"
    key     = "terraform.tfstate"
    region  = "cn-beijing"
    profile = var.alicloud_profile
    encrypt = true
    acl     = "private"
  }
}

locals {
  foundation = data.terraform_remote_state.foundation.outputs.foundation_manifest
  common_tags = {
    Project     = "Showra"
    Environment = "pilot"
    ManagedBy   = "OpenTofu"
    Repository  = "Showra"
  }
  buckets = {
    release = {
      name    = "showra-pilot-release-cn-beijing-example"
      purpose = "release-artifacts"
    }
    catalog_media = {
      name    = "showra-pilot-catalog-media-cn-beijing-example"
      purpose = "catalog-private-media"
    }
  }
}

resource "alicloud_oss_bucket" "runtime" {
  for_each = local.buckets

  bucket            = each.value.name
  storage_class     = "Standard"
  redundancy_type   = "LRS"
  resource_group_id = local.foundation.resource_group_id
  tags              = merge(local.common_tags, { Purpose = each.value.purpose })

  lifecycle {
    prevent_destroy = true
    ignore_changes = [
      acl,
      server_side_encryption_rule,
      versioning,
    ]
  }
}

resource "alicloud_oss_bucket_acl" "runtime" {
  for_each = local.buckets

  bucket = alicloud_oss_bucket.runtime[each.key].bucket
  acl    = "private"
}

resource "alicloud_oss_bucket_versioning" "runtime" {
  for_each = local.buckets

  bucket = alicloud_oss_bucket.runtime[each.key].bucket
  status = "Enabled"
}

resource "alicloud_oss_bucket_server_side_encryption" "runtime" {
  for_each = local.buckets

  bucket        = alicloud_oss_bucket.runtime[each.key].bucket
  sse_algorithm = "AES256"
}

resource "alicloud_oss_bucket_public_access_block" "runtime" {
  for_each = local.buckets

  bucket              = alicloud_oss_bucket.runtime[each.key].bucket
  block_public_access = true
}

resource "alicloud_security_group_rule" "http" {
  type              = "ingress"
  ip_protocol       = "tcp"
  port_range        = "80/80"
  security_group_id = local.foundation.security_group_ids.application
  cidr_ip           = "0.0.0.0/0"
  policy            = "accept"
  priority          = 10
  description       = "Public HTTP for Caddy redirect and ACME"
}

resource "alicloud_security_group_rule" "https" {
  type              = "ingress"
  ip_protocol       = "tcp"
  port_range        = "443/443"
  security_group_id = local.foundation.security_group_ids.application
  cidr_ip           = "0.0.0.0/0"
  policy            = "accept"
  priority          = 10
  description       = "Public HTTPS for Showra Pilot"
}

resource "alicloud_instance" "runtime" {
  availability_zone             = "cn-beijing-f"
  instance_name                 = "showra-pilot-runtime"
  host_name                     = "showra-pilot-runtime"
  description                   = "Showra Pilot ARM container runtime; no SSH ingress"
  image_id                      = "aliyun_3_arm64_20G_container_optimized_alibase_20260720.vhd"
  instance_type                 = "ecs.c8y.2xlarge"
  instance_charge_type          = "PostPaid"
  vswitch_id                    = local.foundation.vswitch_ids.app_a
  security_groups               = [local.foundation.security_group_ids.application, local.foundation.security_group_ids.data]
  system_disk_category          = "cloud_essd"
  system_disk_performance_level = "PL0"
  system_disk_size              = 80
  resource_group_id             = local.foundation.resource_group_id
  deletion_protection           = true
  internet_charge_type          = "PayByTraffic"
  tags                          = merge(local.common_tags, { Service = "runtime" })
  user_data                     = <<-CLOUD_INIT
    #!/usr/bin/env bash
    set -Eeuo pipefail
    mkdir -p /opt/showra/releases /opt/showra/runtime /var/lib/showra/catalog-media
    if ! command -v podman >/dev/null 2>&1; then
      dnf install -y podman
    fi
    if ! command -v podman-compose >/dev/null 2>&1; then
      dnf install -y podman-compose
    fi
    systemctl enable podman-restart.service
    podman version
  CLOUD_INIT

  lifecycle {
    prevent_destroy = true
    # User data is bootstrap-only. Runtime changes are applied explicitly
    # through Cloud Assistant so a script edit can never replace the Pilot ECS.
    ignore_changes = [user_data]
  }
}

resource "alicloud_eip_address" "runtime" {
  address_name         = "showra-pilot-runtime"
  description          = "Showra Pilot HTTPS entry; attached only to Showra runtime"
  bandwidth            = "20"
  payment_type         = "PayAsYouGo"
  internet_charge_type = "PayByTraffic"
  resource_group_id    = local.foundation.resource_group_id
  deletion_protection  = true
  tags                 = merge(local.common_tags, { Purpose = "pilot-entry" })

  lifecycle {
    prevent_destroy = true
  }
}

resource "alicloud_eip_association" "runtime" {
  allocation_id = alicloud_eip_address.runtime.id
  instance_id   = alicloud_instance.runtime.id
  instance_type = "EcsInstance"
  force         = false
}
