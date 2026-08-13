output "foundation_manifest" {
  description = "Exact allowlist of Showra resources managed by this state."
  value = {
    region            = var.region
    resource_group_id = alicloud_resource_manager_resource_group.showra.id
    state_bucket      = alicloud_oss_bucket.tofu_state.bucket
    state_lock = {
      instance = alicloud_ots_instance.tofu_lock.name
      table    = var.enable_state_lock ? alicloud_ots_table.tofu_lock[0].table_name : null
      enabled  = var.enable_state_lock
    }
    vpc_id      = alicloud_vpc.showra.id
    vswitch_ids = { for key, value in alicloud_vswitch.showra : key => value.id }
    security_group_ids = {
      application = alicloud_security_group.application.id
      data        = alicloud_security_group.data.id
    }
  }
}
