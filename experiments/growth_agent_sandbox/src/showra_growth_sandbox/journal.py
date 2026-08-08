"""SQLite-backed simulation journal and idempotent Temporal activities."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
from pathlib import Path

from temporalio import activity

from .activity_names import (
    LIST_CONTACTED_ACCOUNTS_ACTIVITY,
    PERSIST_AGENT_ARTIFACT_ACTIVITY,
    RECORD_TEAM_EVENT_ACTIVITY,
    SIMULATE_DELIVERY_ACTIVITY,
)
from .contracts import (
    AgentArtifact,
    ContactedAccountsQuery,
    ContactedAccountsSnapshot,
    DeliveryCommand,
    DeliveryReceipt,
    ExecutionMode,
    TeamEvent,
)


class SimulatedPostCommitFailure(RuntimeError):
    """Raised once to exercise the commit-before-activity-response failure window."""


class SandboxExecutionModeError(ValueError):
    """A non-retryable attempt to use a live mode in the simulation worker."""


class SandboxJournal:
    """Durable local journal; it never initializes or calls a live provider."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = str(database_path)
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS agent_artifacts (
                    organization_id TEXT NOT NULL,
                    artifact_id TEXT NOT NULL,
                    scenario_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (organization_id, artifact_id)
                );

                CREATE TABLE IF NOT EXISTS team_events (
                    organization_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    scenario_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (organization_id, event_id)
                );

                CREATE TABLE IF NOT EXISTS simulation_deliveries (
                    organization_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    scenario_id TEXT NOT NULL,
                    delivery_id TEXT NOT NULL,
                    delivery_kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (organization_id, idempotency_key),
                    UNIQUE (delivery_id)
                );

                CREATE TABLE IF NOT EXISTS delivery_attempts (
                    organization_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    attempt_count INTEGER NOT NULL,
                    PRIMARY KEY (organization_id, idempotency_key)
                );

                CREATE TABLE IF NOT EXISTS failure_markers (
                    organization_id TEXT NOT NULL,
                    marker_key TEXT NOT NULL,
                    PRIMARY KEY (organization_id, marker_key)
                );
                """
            )

    @activity.defn(name=PERSIST_AGENT_ARTIFACT_ACTIVITY)
    async def persist_agent_artifact(self, artifact: AgentArtifact) -> bool:
        return await asyncio.to_thread(self._persist_agent_artifact, artifact)

    def _persist_agent_artifact(self, artifact: AgentArtifact) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO agent_artifacts (
                    organization_id, artifact_id, scenario_id, role, payload_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    artifact.organization_id,
                    artifact.artifact_id,
                    artifact.scenario_id,
                    artifact.role.value,
                    artifact.model_dump_json(),
                ),
            )
            return cursor.rowcount == 1

    @activity.defn(name=RECORD_TEAM_EVENT_ACTIVITY)
    async def record_team_event(self, event: TeamEvent) -> bool:
        return await asyncio.to_thread(self._record_team_event, event)

    def _record_team_event(self, event: TeamEvent) -> bool:
        with self._connect() as connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO team_events (
                    organization_id, event_id, scenario_id, event_type, payload_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    event.organization_id,
                    event.event_id,
                    event.scenario_id,
                    event.event_type.value,
                    event.model_dump_json(),
                ),
            )
            return cursor.rowcount == 1

    @activity.defn(name=LIST_CONTACTED_ACCOUNTS_ACTIVITY)
    async def list_contacted_accounts(
        self,
        query: ContactedAccountsQuery,
    ) -> ContactedAccountsSnapshot:
        return await asyncio.to_thread(self._list_contacted_accounts, query)

    def _list_contacted_accounts(
        self,
        query: ContactedAccountsQuery,
    ) -> ContactedAccountsSnapshot:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT DISTINCT json_extract(payload_json, '$.account_id') AS account_id
                FROM simulation_deliveries
                WHERE organization_id = ?
                ORDER BY account_id
                """,
                (query.organization_id,),
            ).fetchall()
        return ContactedAccountsSnapshot(
            organization_id=query.organization_id,
            account_ids=[str(row["account_id"]) for row in rows],
        )

    @activity.defn(name=SIMULATE_DELIVERY_ACTIVITY)
    async def simulate_delivery(self, command: DeliveryCommand) -> DeliveryReceipt:
        return await asyncio.to_thread(self._simulate_delivery, command)

    def _simulate_delivery(self, command: DeliveryCommand) -> DeliveryReceipt:
        if command.execution_mode != ExecutionMode.DRY_RUN:
            raise SandboxExecutionModeError("sandbox worker accepts DRY_RUN deliveries only")

        digest = hashlib.sha256(
            f"{command.organization_id}:{command.idempotency_key}".encode()
        ).hexdigest()[:20]
        delivery_id = f"sim-delivery-{digest}"
        failure_marker = f"post-commit:{command.idempotency_key}"

        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """
                INSERT INTO delivery_attempts (
                    organization_id, idempotency_key, attempt_count
                ) VALUES (?, ?, 1)
                ON CONFLICT (organization_id, idempotency_key)
                DO UPDATE SET attempt_count = attempt_count + 1
                """,
                (command.organization_id, command.idempotency_key),
            )
            existing = connection.execute(
                """
                SELECT payload_json
                FROM simulation_deliveries
                WHERE organization_id = ? AND idempotency_key = ?
                """,
                (command.organization_id, command.idempotency_key),
            ).fetchone()

            if existing is not None:
                receipt = DeliveryReceipt.model_validate_json(existing["payload_json"])
                connection.commit()
                return receipt.model_copy(update={"deduplicated": True})

            receipt = DeliveryReceipt(
                delivery_id=delivery_id,
                organization_id=command.organization_id,
                scenario_id=command.scenario_id,
                idempotency_key=command.idempotency_key,
                account_id=command.account_id,
                delivery_kind=command.delivery_kind,
                provider="simulation-channel-v1",
                status="SIMULATED_DELIVERED",
                simulation=True,
                deduplicated=False,
                external_side_effect_count=0,
            )
            connection.execute(
                """
                INSERT INTO simulation_deliveries (
                    organization_id, idempotency_key, scenario_id,
                    delivery_id, delivery_kind, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    command.organization_id,
                    command.idempotency_key,
                    command.scenario_id,
                    receipt.delivery_id,
                    receipt.delivery_kind.value,
                    receipt.model_dump_json(),
                ),
            )

            should_fail = False
            if command.fail_after_commit_once:
                marker = connection.execute(
                    """
                    SELECT 1 FROM failure_markers
                    WHERE organization_id = ? AND marker_key = ?
                    """,
                    (command.organization_id, failure_marker),
                ).fetchone()
                if marker is None:
                    connection.execute(
                        """
                        INSERT INTO failure_markers (organization_id, marker_key)
                        VALUES (?, ?)
                        """,
                        (command.organization_id, failure_marker),
                    )
                    should_fail = True
            connection.commit()

        if should_fail:
            raise SimulatedPostCommitFailure(
                "simulated worker failure after durable delivery commit"
            )
        return receipt

    def count_artifacts(self, organization_id: str) -> int:
        return self._count("agent_artifacts", organization_id)

    def count_events(self, organization_id: str) -> int:
        return self._count("team_events", organization_id)

    def count_deliveries(self, organization_id: str) -> int:
        return self._count("simulation_deliveries", organization_id)

    def _count(self, table: str, organization_id: str) -> int:
        allowed_tables = {"agent_artifacts", "team_events", "simulation_deliveries"}
        if table not in allowed_tables:
            raise ValueError("unsupported journal table")
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT COUNT(*) AS count FROM {table} WHERE organization_id = ?",  # noqa: S608
                (organization_id,),
            ).fetchone()
        return int(row["count"])

    def delivery_attempts(self, organization_id: str, idempotency_key: str) -> int:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT attempt_count FROM delivery_attempts
                WHERE organization_id = ? AND idempotency_key = ?
                """,
                (organization_id, idempotency_key),
            ).fetchone()
        return 0 if row is None else int(row["attempt_count"])

    def export_summary(self) -> dict[str, list[dict[str, object]]]:
        with self._connect() as connection:
            artifacts = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT organization_id, artifact_id, scenario_id, role
                    FROM agent_artifacts ORDER BY organization_id, artifact_id
                    """
                )
            ]
            events = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT organization_id, event_id, scenario_id, event_type
                    FROM team_events ORDER BY organization_id, event_id
                    """
                )
            ]
            deliveries = [
                json.loads(row["payload_json"])
                for row in connection.execute(
                    """
                    SELECT payload_json FROM simulation_deliveries
                    ORDER BY organization_id, idempotency_key
                    """
                )
            ]
        return {"artifacts": artifacts, "events": events, "deliveries": deliveries}
