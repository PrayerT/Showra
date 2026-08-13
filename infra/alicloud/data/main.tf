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
  databases = {
    catalog = {
      instance_name    = "showra-pilot-catalog"
      instance_type    = "pg.n2.1c.1m"
      instance_storage = 20
    }
    growth = {
      instance_name    = "showra-pilot-growth"
      instance_type    = "pg.n2e.2c.1m"
      instance_storage = 30
    }
    inventree = {
      instance_name    = "showra-pilot-inventree"
      instance_type    = "pg.n2.1c.1m"
      instance_storage = 20
    }
  }
}

resource "alicloud_db_instance" "postgresql" {
  for_each = local.databases

  engine                   = "PostgreSQL"
  engine_version           = "16.0"
  category                 = "Basic"
  instance_type            = each.value.instance_type
  instance_storage         = each.value.instance_storage
  db_instance_storage_type = "cloud_essd"
  instance_charge_type     = "Postpaid"
  instance_name            = each.value.instance_name
  zone_id                  = "cn-beijing-f"
  vswitch_id               = local.foundation.vswitch_ids.data_a
  resource_group_id        = local.foundation.resource_group_id
  security_group_ids       = [local.foundation.security_group_ids.data]
  security_ips             = ["10.60.0.0/16"]
  ssl_action               = "Open"
  deletion_protection      = true
  released_keep_policy     = "Lastest"
  monitoring_period        = 60
  tags                     = merge(local.common_tags, { Service = each.key })

  lifecycle {
    prevent_destroy = true
  }
}

resource "alicloud_db_backup_policy" "postgresql" {
  for_each = local.databases

  instance_id             = alicloud_db_instance.postgresql[each.key].id
  preferred_backup_period = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
  preferred_backup_time   = "18:00Z-19:00Z"
  backup_retention_period = 7
  enable_backup_log       = false
  released_keep_policy    = "Lastest"
}
