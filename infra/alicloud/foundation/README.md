# Showra Alibaba Cloud foundation

This stack bootstraps the first isolated Showra resources inside the current
Alibaba Cloud account. It manages only resources created by this state:

- resource group `showra-pilot`;
- VPC `showra-pilot-vpc` (`10.60.0.0/16`) in `cn-beijing`;
- application and data vSwitches across `cn-beijing-f` and `cn-beijing-h`;
- application and data security groups with internal isolation enabled.
- private, versioned, ZRS and AES256-encrypted OSS state bucket.
- reserved TableStore instance for an encrypted OpenTofu state lock table.

All Alibaba Cloud resources that predate this stack are protected and out of
scope. Do not import them into this state, reference their IDs, or use broad
name/tag-based mutation commands.

Credentials are read from the Alibaba Cloud CLI profile and must never be
written into this directory. The initial local state is used only to create
the protected state bucket. The committed backend configuration then stores
the foundation state at `showra/pilot/foundation/terraform.tfstate` with a
private ACL and server-side encryption. The account currently rejects lock
table creation with `OTSAuthFailed`, so `enable_state_lock` remains `false`.
Until the account owner explicitly enables TableStore and the lock table is
created, only one operator may run OpenTofu at a time.

```bash
tofu -chdir=infra/alicloud/foundation init
tofu -chdir=infra/alicloud/foundation plan -out=foundation.tfplan
tofu -chdir=infra/alicloud/foundation apply foundation.tfplan
tofu -chdir=infra/alicloud/foundation output foundation_manifest
```
