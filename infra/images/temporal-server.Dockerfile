FROM temporalio/server:1.31.2 AS server

FROM temporalio/admin-tools:1.31.2 AS admin-tools

FROM temporalio/auto-setup:1.29.1

# The 1.31 auto-setup image is not published for this registry path. Keep the
# battle-tested auto-setup entrypoint, but replace both the server binary and
# database schemas with the matching 1.31.2 release artifacts.
COPY --from=server /usr/local/bin/temporal-server /usr/local/bin/temporal-server
COPY --from=admin-tools /usr/local/bin/temporal-sql-tool /usr/local/bin/temporal-sql-tool
COPY --from=admin-tools /etc/temporal/schema /etc/temporal/schema
