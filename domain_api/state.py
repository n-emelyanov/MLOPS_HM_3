"""Persistent domain state on top of the fixture JSON."""
from __future__ import annotations

import json
import threading
from copy import deepcopy
from pathlib import Path


class StateStore:
    def __init__(self, source: Path, work_dir: Path) -> None:
        self.source = source
        self.path = work_dir / "service_state.json"
        self.lock = threading.Lock()
        work_dir.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
        self._idem: dict[str, dict] = {}
        idem_path = work_dir / "idempotency.json"
        if idem_path.exists():
            self._idem = json.loads(idem_path.read_text(encoding="utf-8"))
        self.idem_path = idem_path
        self._faults: dict[str, int] = {}

    def _load(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _save(self, data: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)
        self.idem_path.write_text(json.dumps(self._idem, ensure_ascii=False, indent=2), encoding="utf-8")

    def reset_from_source(self) -> None:
        with self.lock:
            self.path.write_text(self.source.read_text(encoding="utf-8"), encoding="utf-8")
            self._idem = {}
            self._faults = {}
            if self.idem_path.exists():
                self.idem_path.unlink()

    def snapshot(self) -> dict:
        with self.lock:
            return deepcopy(self._load())

    def get_account(self, tenant_id: str) -> dict | None:
        data = self.snapshot()
        for acc in data["accounts"]:
            if acc["tenant_id"] == tenant_id:
                return acc
        return None

    def get_service_status(self, service_id: str, region: str) -> dict | None:
        data = self.snapshot()
        for row in data["service_statuses"]:
            if row["service_id"] == service_id and row["region"] == region:
                return row
        return None

    def get_ticket(self, ticket_id: str) -> dict | None:
        data = self.snapshot()
        for row in data["tickets"]:
            if row["ticket_id"] == ticket_id:
                return row
        return None

    def set_fault(self, name: str, times: int = 1) -> None:
        with self.lock:
            self._faults[name] = times

    def create_ticket(
        self,
        *,
        user_id: str,
        tenant_id: str,
        service_id: str,
        subject: str,
        description: str,
        priority: str,
        idempotency_key: str,
    ) -> tuple[dict, bool]:
        """Return (ticket, is_replay). May raise ConnectionAbortedError once for fault."""
        with self.lock:
            scope = f"{tenant_id}:{user_id}:{idempotency_key}"
            if scope in self._idem:
                prev = self._idem[scope]
                body = {
                    "user_id": user_id,
                    "tenant_id": tenant_id,
                    "service_id": service_id,
                    "subject": subject,
                    "description": description,
                    "priority": priority,
                }
                if prev["request"] != body:
                    raise ValueError("idempotency_key reuse with different body")
                return prev["ticket"], True

            data = self._load()
            next_num = 1000 + len(data["tickets"])
            ticket = {
                "ticket_id": f"T{next_num}",
                "user_id": user_id,
                "tenant_id": tenant_id,
                "service_id": service_id,
                "subject": subject,
                "description": description,
                "priority": priority,
                "status": "open",
            }
            data["tickets"].append(ticket)
            self._idem[scope] = {"request": {
                "user_id": user_id,
                "tenant_id": tenant_id,
                "service_id": service_id,
                "subject": subject,
                "description": description,
                "priority": priority,
            }, "ticket": ticket}
            self._save(data)

            if self._faults.get("lost_write_response_once", 0) > 0:
                self._faults["lost_write_response_once"] -= 1
                raise ConnectionAbortedError("simulated lost write response")

            return ticket, False
