# Showra Pilot production runtime

This directory is the reproducible deployment manifest for the isolated
Alibaba Cloud Pilot runtime. It intentionally contains no credentials.

The public edge exposes only ports 80 and 443. PostgreSQL remains on three
private RDS instances and all Redis/Temporal ports stay inside the application
network. The Growth runtime has SMTP, LIVE send, LIVE page production and
automatic runtime dispatch disabled until the corresponding product gates and
customer authorization exist.

Runtime secrets currently live in `/opt/showra/runtime/.env` on the ECS host
with mode `0600`. This is an explicit Pilot fallback because the current
account has no usable KMS secret instance and the operator lacks permission to
manage an ECS RAM role. Replace this with KMS + instance-role delivery before
general availability.

Catalog model tasks use the Beijing DashScope provider. The runtime environment
must provide `DASHSCOPE_API_KEY`; `DASHSCOPE_WORKSPACE_ID` is optional and
`DASHSCOPE_REGION` defaults to `cn-beijing`. Never place these values in this
manifest, an image, or Cloud Assistant command output.

Deploy from `/opt/showra/runtime` with:

```bash
docker compose config
docker compose up -d
```

Automated (safe) deploy — builds ARM64 images from `infra/images/*.Dockerfile`,
uploads a `docker save` tarball to the private Release OSS bucket, and drives the ECS
through Cloud Assistant WITHOUT inlining any runtime secret into command output:

```bash
./deploy.sh --check-only   # build + compose validation only, zero cloud side effects
./deploy.sh --deploy       # build + upload + Cloud Assistant deploy (requires
                           # SHOWRA_PILOT_ECS_INSTANCE_ID + configured aliyun CLI)
```

`--deploy` is a production change and must only run against committed, gate-green code
with the operator's explicit go-ahead; see `docs/infra/SHOWRA_ALIBABA_CLOUD_DEPLOYMENT.md`
for the credential-rotation and no-secret-expansion requirements.

All services use `restart: always`; `docker-restart.service` must be enabled so
the complete stack returns after an ECS reboot. Validate the six public
surfaces and all container health states after every host or compose change.
