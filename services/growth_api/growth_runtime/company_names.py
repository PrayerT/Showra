"""Stable identifiers shared by one company's OFFLINE_REPLAY Worker.

The Slice 2 task-queue value is retained because active RuntimeBindings and
Temporal histories already persist it.  From Slice 3 onward one company Worker
poller owns both portfolio and Journey Workflow types on this queue.
"""

COMPANY_OFFLINE_REPLAY_TASK_QUEUE_V1 = "showra-growth-portfolio-offline-replay-v1"
COMPANY_OFFLINE_REPLAY_DEPLOYMENT_NAME_V1 = "showra-growth-portfolio-offline-replay"
COMPANY_OFFLINE_REPLAY_BUILD_ID_FALLBACK_V1 = "slice3-company-offline-replay-v1"
