# The 1.31 auto-setup image is not published for this registry path, and the
# previous hybrid (1.29.1 auto-setup entrypoint + 1.31.2 server binary) left the
# history/matching service unable to register its membership ("Not enough hosts
# to serve the request"), so the LIVE worker never polled.  Use the consistent
# stock auto-setup for the last published version instead.  Worker versioning is
# disabled in the LIVE research worker anyway (use_worker_versioning=False), so
# the 1.29.1 server feature set is sufficient.
FROM temporalio/auto-setup:1.29.1
