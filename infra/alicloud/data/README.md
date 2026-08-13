# Showra Alibaba Cloud data plane

This stack creates three physically separate PostgreSQL 16 RDS instances for
the limited Pilot: Catalog, Growth, and InvenTree. It reads only the exact
Showra foundation IDs from the remote foundation state and does not reference
any pre-existing account resources.

The Pilot uses single-node Basic instances to bound initial cost. SSL,
deletion protection, retained final backups, daily backups, private-network
access, and Showra security-group association are enabled. Before commercial
production, each database must be upgraded or migrated to a multi-zone High
Availability instance, disk encryption must be enabled with a dedicated KMS
key, restore must be exercised, and the measured RPO/RTO must be recorded.

This stack intentionally does not create database accounts or passwords.
Runtime credentials must be generated and stored through the dedicated KMS
workflow instead of being committed or retained in OpenTofu state.

The account currently rejects creation of the TableStore state lock table, so
only one operator may run OpenTofu at a time.

```bash
tofu -chdir=infra/alicloud/data init
tofu -chdir=infra/alicloud/data plan -out=data.tfplan
tofu -chdir=infra/alicloud/data apply data.tfplan
tofu -chdir=infra/alicloud/data output data_manifest
```
