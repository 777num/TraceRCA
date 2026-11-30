"""SQLite unit of work. Each public write is atomic; the service owns policy."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from threading import RLock
from typing import Any

from tracerca.models import Diagnosis, EvaluationRun, RegressionCase, TraceRun


class NotFoundError(LookupError):
    pass


class ConflictError(ValueError):
    pass


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        self._lock = RLock()
        self._db = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA busy_timeout=10000")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, project TEXT NOT NULL, question TEXT NOT NULL,
                source TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT NOT NULL,
                record TEXT NOT NULL, diagnosis TEXT
            );
            CREATE INDEX IF NOT EXISTS runs_started ON runs(started_at DESC);
            CREATE INDEX IF NOT EXISTS runs_project_status ON runs(project,status);
            CREATE TABLE IF NOT EXISTS events (
                run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
                sequence INTEGER NOT NULL, event_id TEXT NOT NULL, record TEXT NOT NULL,
                PRIMARY KEY(run_id,sequence), UNIQUE(run_id,event_id)
            );
            CREATE TABLE IF NOT EXISTS cases (
                id TEXT PRIMARY KEY, approval TEXT NOT NULL, created_at TEXT NOT NULL,
                record TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS evaluations (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL, record TEXT NOT NULL
            );
            PRAGMA user_version=1;
        """)
        self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def save_run(
        self, run: TraceRun, *, replace: bool = False, diagnosis: Diagnosis | None = None
    ) -> TraceRun:
        # The authoritative record and its queryable event index commit together.
        if diagnosis is not None and diagnosis.run_id != run.id:
            raise ValueError("Diagnosis must belong to this run")
        with self._lock, self._db:
            existing = self._db.execute("SELECT 1 FROM runs WHERE id=?", (run.id,)).fetchone()
            if existing and not replace:
                raise ConflictError("Run ID already exists; imports never overwrite evidence")
            for index, event in enumerate(run.events, 1):
                event.sequence = index
            values = (
                run.id,
                run.project,
                run.question,
                run.source,
                run.status,
                run.started_at.isoformat(),
                run.model_dump_json(),
                diagnosis.model_dump_json() if diagnosis else None,
            )
            self._db.execute(
                """
                INSERT INTO runs(id,project,question,source,status,started_at,record,diagnosis)
                VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                project=excluded.project,question=excluded.question,source=excluded.source,
                status=excluded.status,started_at=excluded.started_at,record=excluded.record,
                diagnosis=excluded.diagnosis
            """,
                values,
            )
            self._db.execute("DELETE FROM events WHERE run_id=?", (run.id,))
            self._db.executemany(
                "INSERT INTO events(run_id,sequence,event_id,record) VALUES(?,?,?,?)",
                [
                    (run.id, event.sequence, event.id, event.model_dump_json())
                    for event in run.events
                ],
            )
        return run

    def get_run(self, run_id: str) -> TraceRun:
        with self._lock:
            row = self._db.execute("SELECT record FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise NotFoundError("Run not found")
        return TraceRun.model_validate_json(row["record"])

    def list_runs(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        project: str | None = None,
        status: str | None = None,
        source: str | None = None,
        q: str | None = None,
    ) -> dict[str, Any]:
        where, params = [], []
        for column, value in (("project", project), ("status", status), ("source", source)):
            if value:
                where.append(f"{column}=?")
                params.append(value)
        if q:
            where.append("(question LIKE ? OR id LIKE ?)")
            params.extend([f"%{q}%", f"%{q}%"])
        clause = " WHERE " + " AND ".join(where) if where else ""
        with self._lock:
            total = self._db.execute("SELECT COUNT(*) FROM runs" + clause, params).fetchone()[0]
            rows = self._db.execute(
                "SELECT record,diagnosis FROM runs"
                + clause
                + " ORDER BY started_at DESC,id DESC LIMIT ? OFFSET ?",
                [*params, max(1, min(limit, 200)), max(0, offset)],
            ).fetchall()
        items = []
        for row in rows:
            record = json.loads(row["record"])
            record["event_count"] = len(record.pop("events", []))
            record["message_count"] = len(record.pop("messages", []))
            record["diagnosis"] = json.loads(row["diagnosis"]) if row["diagnosis"] else None
            items.append(record)
        return {"items": items, "total": total}

    def save_diagnosis(self, diagnosis: Diagnosis) -> Diagnosis:
        with self._lock, self._db:
            cursor = self._db.execute(
                "UPDATE runs SET diagnosis=? WHERE id=?",
                (diagnosis.model_dump_json(), diagnosis.run_id),
            )
            if cursor.rowcount != 1:
                raise NotFoundError("Run not found")
        return diagnosis

    def get_diagnosis(self, run_id: str) -> Diagnosis | None:
        with self._lock:
            row = self._db.execute("SELECT diagnosis FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise NotFoundError("Run not found")
        return Diagnosis.model_validate_json(row[0]) if row[0] else None

    def events_since(self, run_id: str, after: int = 0) -> list[dict]:
        self.get_run(run_id)
        with self._lock:
            rows = self._db.execute(
                "SELECT record FROM events WHERE run_id=? AND sequence>? ORDER BY sequence",
                (run_id, after),
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def save_case(
        self, case: RegressionCase, *, expected_revision: int | None = None
    ) -> RegressionCase:
        with self._lock, self._db:
            previous = self._db.execute(
                "SELECT record FROM cases WHERE id=?", (case.id,)
            ).fetchone()
            if expected_revision is not None:
                if previous is None or json.loads(previous[0])["revision"] != expected_revision:
                    raise ConflictError("Case changed; reload it before editing or approving")
            elif previous is not None:
                raise ConflictError("Case ID already exists")
            self._db.execute(
                """
                INSERT INTO cases(id,approval,created_at,record) VALUES(?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET approval=excluded.approval,record=excluded.record
            """,
                (case.id, case.approval, case.created_at.isoformat(), case.model_dump_json()),
            )
        return case

    def get_case(self, case_id: str) -> RegressionCase:
        with self._lock:
            row = self._db.execute("SELECT record FROM cases WHERE id=?", (case_id,)).fetchone()
        if row is None:
            raise NotFoundError("Case not found")
        return RegressionCase.model_validate_json(row[0])

    def install_cases(self, cases: list[RegressionCase]) -> list[RegressionCase]:
        """Import a frozen suite atomically, without replacing reviewed evidence."""
        from tracerca.regression import case_fingerprint

        if len({case.id for case in cases}) != len(cases):
            raise ConflictError("A suite cannot contain duplicate case IDs")
        with self._lock, self._db:
            existing = {}
            for case in cases:
                row = self._db.execute("SELECT record FROM cases WHERE id=?", (case.id,)).fetchone()
                if row is not None:
                    current = RegressionCase.model_validate_json(row[0])
                    if (
                        case_fingerprint(current) != case_fingerprint(case)
                        or current.approval != case.approval
                    ):
                        raise ConflictError(f"Stored case differs from the frozen suite: {case.id}")
                    existing[case.id] = current
            for case in cases:
                if case.id not in existing:
                    self._db.execute(
                        "INSERT INTO cases(id,approval,created_at,record) VALUES(?,?,?,?)",
                        (
                            case.id,
                            case.approval,
                            case.created_at.isoformat(),
                            case.model_dump_json(),
                        ),
                    )
        return [existing.get(case.id, case) for case in cases]

    def list_cases(self) -> dict:
        with self._lock:
            rows = self._db.execute(
                "SELECT record FROM cases ORDER BY created_at DESC,id"
            ).fetchall()
        return {"items": [json.loads(row[0]) for row in rows], "total": len(rows)}

    def save_evaluation(self, evaluation: EvaluationRun) -> EvaluationRun:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO evaluations(id,created_at,record) VALUES(?,?,?)",
                (evaluation.id, evaluation.created_at.isoformat(), evaluation.model_dump_json()),
            )
        return evaluation

    def get_evaluation(self, evaluation_id: str) -> EvaluationRun:
        with self._lock:
            row = self._db.execute(
                "SELECT record FROM evaluations WHERE id=?", (evaluation_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError("Evaluation not found")
        return EvaluationRun.model_validate_json(row[0])

    def list_evaluations(self) -> dict:
        with self._lock:
            rows = self._db.execute(
                "SELECT record FROM evaluations ORDER BY created_at DESC,id"
            ).fetchall()
        return {"items": [json.loads(row[0]) for row in rows], "total": len(rows)}

    def stats(self) -> dict:
        with self._lock:
            rows = self._db.execute("SELECT diagnosis FROM runs").fetchall()
            cases = self._db.execute(
                "SELECT approval,COUNT(*) FROM cases GROUP BY approval"
            ).fetchall()
            evaluations = self._db.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0]
        result = {
            "runs": len(rows),
            "failures": 0,
            "passed": 0,
            "unknown": 0,
            "cases": sum(row[1] for row in cases),
            "approved_cases": sum(row[1] for row in cases if row[0] == "approved"),
            "evaluations": evaluations,
            "layers": {},
        }
        for row in rows:
            diagnosis = json.loads(row[0]) if row[0] else {}
            key = {"failed": "failures", "passed": "passed"}.get(
                diagnosis.get("task_status"), "unknown"
            )
            result[key] += 1
            for layer in {finding["layer"] for finding in diagnosis.get("findings", [])}:
                result["layers"][layer] = result["layers"].get(layer, 0) + 1
        return result
