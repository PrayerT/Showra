output "data_manifest" {
  description = "Exact allowlist of Showra Pilot database resources managed by this state."
  value = {
    region = var.region
    instances = {
      for key, value in alicloud_db_instance.postgresql : key => {
        id            = value.id
        connection    = value.connection_string
        port          = value.port
        instance_type = value.instance_type
        storage_gib   = value.instance_storage
      }
    }
  }
}
