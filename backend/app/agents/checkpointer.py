"""Persistent SQLite LangGraph checkpointer implementing BaseCheckpointSaver."""

import asyncio
from collections.abc import AsyncIterator, Iterator, Sequence
from pathlib import Path
import random
import sqlite3
import threading
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
    get_checkpoint_metadata,
)

from app.core.config import Settings
from app.core.exceptions import ExecutionAccessDeniedError


def resolve_checkpoint_db_path(settings: Settings) -> str:
    """Derive a dedicated SQLite checkpoint file path alongside DATABASE_URL without polluting Alembic tables."""
    db_url = settings.DATABASE_URL
    if db_url.startswith("sqlite:///"):
        raw_path = db_url.removeprefix("sqlite:///")
        if raw_path == ":memory:" or not raw_path:
            return ":memory:"
        p = Path(raw_path)
        ckpt_path = p.with_name(f"{p.stem}_checkpoints{p.suffix or '.db'}")
        ckpt_path.parent.mkdir(parents=True, exist_ok=True)
        return str(ckpt_path)
    return str(settings.storage_root / "ztest_checkpoints.db")


class SQLiteCheckpointSaver(BaseCheckpointSaver[str]):
    """Thread-safe persistent SQLite checkpointer compatible with LangGraph async graphs."""

    def __init__(self, db_path: str) -> None:
        super().__init__()
        self.db_path = db_path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        if db_path != ":memory:":
            self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._setup_tables()

    def _setup_tables(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS lg_checkpoints (
                    thread_id TEXT NOT NULL,
                    checkpoint_ns TEXT NOT NULL DEFAULT '',
                    checkpoint_id TEXT NOT NULL,
                    parent_checkpoint_id TEXT,
                    owner_id TEXT,
                    ckpt_type TEXT NOT NULL,
                    ckpt_blob BLOB NOT NULL,
                    meta_type TEXT NOT NULL,
                    meta_blob BLOB NOT NULL,
                    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
                );
                CREATE TABLE IF NOT EXISTS lg_checkpoint_blobs (
                    thread_id TEXT NOT NULL,
                    checkpoint_ns TEXT NOT NULL DEFAULT '',
                    channel TEXT NOT NULL,
                    version TEXT NOT NULL,
                    val_type TEXT NOT NULL,
                    val_blob BLOB NOT NULL,
                    PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
                );
                CREATE TABLE IF NOT EXISTS lg_checkpoint_writes (
                    thread_id TEXT NOT NULL,
                    checkpoint_ns TEXT NOT NULL DEFAULT '',
                    checkpoint_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    idx INTEGER NOT NULL,
                    channel TEXT NOT NULL,
                    val_type TEXT NOT NULL,
                    val_blob BLOB NOT NULL,
                    task_path TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
                );
                """
            )
            self._conn.commit()

    def close(self) -> None:
        """Close the SQLite checkpoint connection cleanly."""
        with self._lock:
            self._conn.close()

    def verify_thread_ownership(self, thread_id: str, owner_id: str) -> bool:
        """Verify whether stored checkpoints for thread_id belong to owner_id (or none exist yet)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT owner_id FROM lg_checkpoints WHERE thread_id = ? LIMIT 1",
                (thread_id,),
            ).fetchone()
            if row is None or row[0] is None:
                return True
            if str(row[0]) != owner_id:
                raise ExecutionAccessDeniedError(thread_id)
            return True

    def _load_blobs(
        self, thread_id: str, checkpoint_ns: str, versions: ChannelVersions
    ) -> dict[str, Any]:
        channel_values: dict[str, Any] = {}
        for k, v in versions.items():
            row = self._conn.execute(
                """
                SELECT val_type, val_blob FROM lg_checkpoint_blobs
                WHERE thread_id = ? AND checkpoint_ns = ? AND channel = ? AND version = ?
                """,
                (thread_id, checkpoint_ns, k, str(v)),
            ).fetchone()
            if row is not None and row[0] != "empty":
                channel_values[k] = self.serde.loads_typed((row[0], row[1]))
        return channel_values

    def _load_writes(
        self, thread_id: str, checkpoint_ns: str, checkpoint_id: str
    ) -> list[tuple[str, str, Any]]:
        rows = self._conn.execute(
            """
            SELECT task_id, channel, val_type, val_blob FROM lg_checkpoint_writes
            WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
            ORDER BY task_id, idx
            """,
            (thread_id, checkpoint_ns, checkpoint_id),
        ).fetchall()
        return [(tid, ch, self.serde.loads_typed((vt, vb))) for tid, ch, vt, vb in rows]

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        thread_id = str(config["configurable"]["thread_id"])
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        checkpoint_id = get_checkpoint_id(config)

        with self._lock:
            if checkpoint_id:
                row = self._conn.execute(
                    """
                    SELECT checkpoint_id, parent_checkpoint_id, ckpt_type, ckpt_blob, meta_type, meta_blob
                    FROM lg_checkpoints
                    WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ?
                    """,
                    (thread_id, checkpoint_ns, checkpoint_id),
                ).fetchone()
            else:
                row = self._conn.execute(
                    """
                    SELECT checkpoint_id, parent_checkpoint_id, ckpt_type, ckpt_blob, meta_type, meta_blob
                    FROM lg_checkpoints
                    WHERE thread_id = ? AND checkpoint_ns = ?
                    ORDER BY checkpoint_id DESC LIMIT 1
                    """,
                    (thread_id, checkpoint_ns),
                ).fetchone()

            if row is None:
                return None

            cid, parent_cid, c_type, c_blob, m_type, m_blob = row
            checkpoint_: Checkpoint = self.serde.loads_typed((c_type, c_blob))
            channel_values = self._load_blobs(
                thread_id, checkpoint_ns, checkpoint_["channel_versions"]
            )
            pending_writes = self._load_writes(thread_id, checkpoint_ns, cid)

            return CheckpointTuple(
                config={
                    "configurable": {
                        "thread_id": thread_id,
                        "checkpoint_ns": checkpoint_ns,
                        "checkpoint_id": cid,
                    }
                },
                checkpoint={
                    **checkpoint_,
                    "channel_values": channel_values,
                },
                metadata=self.serde.loads_typed((m_type, m_blob)),
                pending_writes=pending_writes,
                parent_config=(
                    {
                        "configurable": {
                            "thread_id": thread_id,
                            "checkpoint_ns": checkpoint_ns,
                            "checkpoint_id": parent_cid,
                        }
                    }
                    if parent_cid
                    else None
                ),
            )

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        with self._lock:
            clauses: list[str] = []
            params: list[Any] = []
            if config:
                clauses.append("thread_id = ?")
                params.append(str(config["configurable"]["thread_id"]))
                if "checkpoint_ns" in config["configurable"]:
                    clauses.append("checkpoint_ns = ?")
                    params.append(str(config["configurable"]["checkpoint_ns"]))
                if cid := get_checkpoint_id(config):
                    clauses.append("checkpoint_id = ?")
                    params.append(cid)
            if before and (b_cid := get_checkpoint_id(before)):
                clauses.append("checkpoint_id < ?")
                params.append(b_cid)

            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = self._conn.execute(
                f"""
                SELECT thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, ckpt_type, ckpt_blob, meta_type, meta_blob
                FROM lg_checkpoints {where_sql}
                ORDER BY checkpoint_id DESC
                """,
                tuple(params),
            ).fetchall()

            yielded = 0
            for tid, ns, cid, parent_cid, c_type, c_blob, m_type, m_blob in rows:
                metadata = self.serde.loads_typed((m_type, m_blob))
                if filter and not all(metadata.get(k) == v for k, v in filter.items()):
                    continue
                checkpoint_: Checkpoint = self.serde.loads_typed((c_type, c_blob))
                yield CheckpointTuple(
                    config={
                        "configurable": {
                            "thread_id": tid,
                            "checkpoint_ns": ns,
                            "checkpoint_id": cid,
                        }
                    },
                    checkpoint={
                        **checkpoint_,
                        "channel_values": self._load_blobs(
                            tid, ns, checkpoint_["channel_versions"]
                        ),
                    },
                    metadata=metadata,
                    pending_writes=self._load_writes(tid, ns, cid),
                    parent_config=(
                        {
                            "configurable": {
                                "thread_id": tid,
                                "checkpoint_ns": ns,
                                "checkpoint_id": parent_cid,
                            }
                        }
                        if parent_cid
                        else None
                    ),
                )
                yielded += 1
                if limit is not None and yielded >= limit:
                    break

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        c = checkpoint.copy()
        thread_id = str(config["configurable"]["thread_id"])
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        values: dict[str, Any] = c.pop("channel_values")  # type: ignore[misc]
        owner_id = config["configurable"].get("owner_id") or metadata.get("owner_id")

        with self._lock:
            for k, v in new_versions.items():
                if k in values:
                    vt, vb = self.serde.dumps_typed(values[k])
                else:
                    vt, vb = "empty", b""
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO lg_checkpoint_blobs
                    (thread_id, checkpoint_ns, channel, version, val_type, val_blob)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (thread_id, checkpoint_ns, k, str(v), vt, vb),
                )

            c_type, c_blob = self.serde.dumps_typed(c)
            m_type, m_blob = self.serde.dumps_typed(get_checkpoint_metadata(config, metadata))
            self._conn.execute(
                """
                INSERT OR REPLACE INTO lg_checkpoints
                (thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, owner_id, ckpt_type, ckpt_blob, meta_type, meta_blob)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    thread_id,
                    checkpoint_ns,
                    checkpoint["id"],
                    config["configurable"].get("checkpoint_id"),
                    str(owner_id) if owner_id is not None else None,
                    c_type,
                    c_blob,
                    m_type,
                    m_blob,
                ),
            )
            self._conn.commit()

        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint["id"],
            }
        }

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        thread_id = str(config["configurable"]["thread_id"])
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        checkpoint_id = str(config["configurable"]["checkpoint_id"])

        with self._lock:
            for idx, (c, v) in enumerate(writes):
                mapped_idx = WRITES_IDX_MAP.get(c, idx)
                if mapped_idx >= 0:
                    exists = self._conn.execute(
                        """
                        SELECT 1 FROM lg_checkpoint_writes
                        WHERE thread_id = ? AND checkpoint_ns = ? AND checkpoint_id = ? AND task_id = ? AND idx = ?
                        """,
                        (thread_id, checkpoint_ns, checkpoint_id, task_id, mapped_idx),
                    ).fetchone()
                    if exists is not None:
                        continue
                vt, vb = self.serde.dumps_typed(v)
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO lg_checkpoint_writes
                    (thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, val_type, val_blob, task_path)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        thread_id,
                        checkpoint_ns,
                        checkpoint_id,
                        task_id,
                        mapped_idx,
                        c,
                        vt,
                        vb,
                        task_path,
                    ),
                )
            self._conn.commit()

    def delete_thread(self, thread_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM lg_checkpoints WHERE thread_id = ?", (thread_id,))
            self._conn.execute("DELETE FROM lg_checkpoint_blobs WHERE thread_id = ?", (thread_id,))
            self._conn.execute("DELETE FROM lg_checkpoint_writes WHERE thread_id = ?", (thread_id,))
            self._conn.commit()

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await asyncio.to_thread(self.get_tuple, config)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        items = await asyncio.to_thread(
            lambda: list(self.list(config, filter=filter, before=before, limit=limit))
        )
        for item in items:
            yield item

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        return await asyncio.to_thread(self.put, config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        await asyncio.to_thread(self.put_writes, config, writes, task_id, task_path)

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(self.delete_thread, thread_id)

    def get_next_version(self, current: str | None, channel: None) -> str:
        if current is None:
            current_v = 0
        elif isinstance(current, int):
            current_v = current
        else:
            current_v = int(str(current).split(".")[0])
        next_v = current_v + 1
        next_h = random.random()
        return f"{next_v:032}.{next_h:016}"
