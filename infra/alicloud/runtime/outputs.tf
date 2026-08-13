output "runtime_manifest" {
  description = "Exact allowlist of Showra Pilot runtime resources managed by this state."
  value = {
    region               = var.region
    instance_id          = alicloud_instance.runtime.id
    instance_private_ip  = alicloud_instance.runtime.private_ip
    eip                  = alicloud_eip_address.runtime.ip_address
    release_bucket       = alicloud_oss_bucket.runtime["release"].bucket
    catalog_media_bucket = alicloud_oss_bucket.runtime["catalog_media"].bucket
  }
}
