# Showra Alibaba Cloud Pilot runtime

This stack creates the dedicated ARM Pilot runtime, public HTTPS entry, private
release/media buckets and exact 80/443 ingress rules. It
reads only the Showra foundation state and never references pre-existing
account resources.

The ECS has no password, key pair, or SSH ingress. Operations use Alibaba Cloud
Cloud Assistant. The current RAM user cannot complete a workload role, so
release artifacts use a short-lived signed OSS download URL; no long-lived
AccessKey is placed on the ECS. The EIP is a bounded Pilot exception to the target ALB
topology: only Caddy receives ports 80/443, while databases, Redis, Temporal,
and application containers remain private. Replace the EIP with ALB before
multi-node production.

The account currently has no TableStore backend lock. Only one OpenTofu
operator may run at a time.
