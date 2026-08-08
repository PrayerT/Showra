# Growth Slice 3/4 deny-egress gates

This image runs the formal Django Company Worker, the real Portfolio and
Journey Temporal Workflows, and either the SINTERA Slice 2→3 or Slice 2→4
application-service path
inside one Linux network namespace created with `--network none`.

It proves all of the following at runtime:

- `lo` is the only network interface and no IPv4/IPv6 default route exists;
- public DNS resolution and a direct public IPv4 connection fail;
- all proxy variables are empty;
- the host repository, `.env`, and Docker socket are not mounted;
- no credential-shaped environment variables reach the Company Worker;
- the sealed simulation-only Provider registry produces 8 Journeys, 7 internal
  delivered attempts/receipts, 2 sales Handoffs, 1 active suppression, zero
  customer-side effects, and replayable Portfolio/Journey histories.
- the Slice 4 gate additionally persists `PROMOTE`, a DRY_RUN RAMPING
  GrowthProgram, its second overall Campaign, `KEEP_RAMPING`, Memory v2, and a
  replayable Program Journey v2 history while customer-side effects remain 0.

Run from the repository root:

```sh
scripts/growth/verify-slice3-deny-egress.sh
scripts/growth/verify-slice4-deny-egress.sh
```

The build uses DaoCloud base-image mirrors and Aliyun PyPI. The wrapper clears
host proxy variables for both build and run.

The file-backed SQLite database is ephemeral and exists only because a
`--network none` container cannot reach the host PostgreSQL service. This gate
is complementary evidence only. It does not replace the normal PostgreSQL
acceptance for RLS, minimum-privilege roles, tenant/mode isolation, locking,
CAS delivery fencing, or concurrent failure recovery.
