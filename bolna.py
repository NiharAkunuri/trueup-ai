"""
bolna.py - start a Bolna voice call and fetch the result.

Two API calls are all you need (both documented in Bolna's API reference):
  POST https://api.bolna.ai/call              -> returns {"execution_id": "...", "status": "queued"}
  GET  https://api.bolna.ai/executions/{id}   -> returns status, transcript, extracted_data, cost ...

Auth is a header:  Authorization: Bearer <your API key>

`user_data` fills the {{variables}} you typed in the agent's prompt in the Bolna dashboard.
Example: prompt contains "{{customer_name}}" and user_data = {"customer_name": "Asha"}.
"""
from __future__ import annotations

import re
import time

import requests

BASE = "https://api.bolna.ai"
# Bolna's docs say to wait for "completed" (not "call-disconnected", which can be half-filled).
FINAL_STATUSES = {"completed", "no-answer", "busy", "failed", "canceled", "stopped", "error", "balance-low"}
E164 = re.compile(r"^\+[1-9]\d{7,14}$")


class BolnaError(Exception):
    pass


class BolnaClient:
    def __init__(self, api_key: str, agent_id: str, allowed_numbers: list[str] | None = None):
        self.api_key = api_key
        self.agent_id = agent_id
        # SAFETY: only these numbers can ever be dialled. Put your testers' numbers here.
        self.allowed_numbers = set(allowed_numbers or [])

    @property
    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    def build_payload(self, phone: str, user_data: dict | None = None, **extra) -> dict:
        if not E164.match(phone):
            raise BolnaError(f"Phone must be E.164 like +919876543210, got {phone!r}")
        if not self.allowed_numbers:
            raise BolnaError("No allowed numbers configured. Set ALLOWED_NUMBERS in .env (your testers only).")
        if phone not in self.allowed_numbers:
            raise BolnaError(f"{phone} is not in ALLOWED_NUMBERS - refusing to dial.")
        payload = {"agent_id": self.agent_id, "recipient_phone_number": phone}
        if user_data:
            payload["user_data"] = user_data
        payload.update(extra)  # e.g. scheduled_at, retry_config, agent_data
        return payload

    def start_call(self, phone: str, user_data: dict | None = None, dry_run: bool = True, **extra) -> dict:
        """dry_run=True (default) only shows what WOULD be sent. Calls cost wallet credits."""
        payload = self.build_payload(phone, user_data, **extra)
        if dry_run:
            return {"sent": False, "payload": payload}
        r = requests.post(f"{BASE}/call", json=payload, headers=self._headers, timeout=30)
        if r.status_code != 200:
            raise BolnaError(f"Bolna /call failed {r.status_code}: {r.text}")
        return {"sent": True, **r.json()}  # contains execution_id

    def get_execution(self, execution_id: str) -> dict:
        r = requests.get(f"{BASE}/executions/{execution_id}", headers=self._headers, timeout=30)
        if r.status_code != 200:
            raise BolnaError(f"Bolna get_execution failed {r.status_code}: {r.text}")
        return r.json()

    def wait_for_result(self, execution_id: str, timeout_s: int = 600, poll_s: int = 5) -> dict:
        """Poll until the call is finished. A short call is usually done in 1-3 minutes."""
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            ex = self.get_execution(execution_id)
            if ex.get("status") in FINAL_STATUSES:
                return ex
            time.sleep(poll_s)
        raise BolnaError(f"Timed out after {timeout_s}s waiting for execution {execution_id}")
