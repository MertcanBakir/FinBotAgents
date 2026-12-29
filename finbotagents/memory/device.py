"""Single-device memory client. Credentials never enter graph state or the outbox."""

import contextlib
import hashlib
import json
import os
import secrets
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import requests

from .central import Context, LiveReport, build_report, market_day


@dataclass
class QueueStatus:
    pending: int = 0
    invalid: int = 0
    unrelated: int = 0


class MemoryAPIError(ValueError):
    """Only local messages may reach the terminal. Never include a server body."""

    def __init__(self, status):
        self.stop = status not in (400, 409, 422)
        message = {
            400: "Invalid report.",
            401: "Check the memory API key.",
            403: "Check memory permissions and owner.",
            409: "Report conflicts with an existing analysis.",
            422: "Invalid report.",
            429: "Memory rate limit reached. Retry later.",
        }.get(status, "Memory service unavailable. Retry later.")
        super().__init__(message)


def fingerprint(key):
    return hashlib.sha256(key.encode()).hexdigest()


def generate_key():
    return "fbm_" + secrets.token_urlsafe(32)


def _write(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        try:
            json.dump(data, tmp, allow_nan=False)
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


class DeviceMemory:
    def __init__(self, root=None, *, started=None):
        self.root = root or Path.home() / ".finbotagents" / "memory" / "outbox"
        self.url = os.getenv("FINBOTAGENTS_MEMORY_API_URL", "").rstrip("/")
        self._key = os.getenv("FINBOTAGENTS_MEMORY_API_KEY", "")
        try:
            parts = urlsplit(self.url)
            self.enabled = bool(
                parts.scheme == "https"
                and parts.hostname
                and not parts.username
                and not parts.password
                and not parts.query
                and not parts.fragment
                and self._key.startswith("fbm_")
            )
        except ValueError:
            self.enabled = False
        self.scope = fingerprint(self.url + "\n" + self._key) if self.enabled else "unconfigured"
        self.pin = self.root / (self.scope + ".owner")
        self.started = started or datetime.now(UTC)
        self.note = ""
        self.failures = Counter()

    def initial(self):
        return {"live_started_at": self.started.isoformat(), "live_analysis_id": str(uuid4())}

    def _request(self, method, path, **kwargs):
        with requests.Session() as session:
            session.trust_env = False
            session.headers["Authorization"] = "Bearer " + self._key
            r = session.request(
                method,
                self.url + "/v1/memory/" + path,
                timeout=(2, 4),
                allow_redirects=False,
                **kwargs,
            )
            if r.status_code != 200:
                raise MemoryAPIError(r.status_code)
            return r.json()

    def fetch(self, ticker="SPY", horizon="short_1m", asset="stock", sector=None):
        if not self.enabled:
            raise ValueError("Not configured")
        data = self._request(
            "GET",
            "context",
            params={
                "ticker": ticker,
                "horizon": horizon,
                "asset_type": asset,
                "sector": sector,
                "as_of": self.started.isoformat(),
                "analysis_date": market_day(self.started, asset).isoformat(),
            },
        )
        owner = str(UUID(data["owner_id"]))
        context = Context.model_validate(data["context"])
        if self.pin.exists() and json.loads(self.pin.read_text()) != owner:
            raise ValueError("Owner changed")
        _write(self.pin, owner)
        return owner, context

    def context(self, state):
        if not self.enabled:
            return {"past_context": "", "memory_note": "Central memory is not configured."}
        try:
            owner, context = self.fetch(
                state["company_of_interest"],
                state["analysis_horizon"],
                state.get("asset_type", "stock"),
                (state.get("instrument_identity") or {}).get("sector"),
            )
            return {
                "past_context": context.text,
                "memory_records_used": context.count,
                "live_owner": owner,
                "memory_note": "",
            }
        except MemoryAPIError as exc:
            return {"past_context": "", "memory_note": f"{exc} Continuing without lessons."}
        except Exception:
            return {
                "past_context": "",
                "memory_note": "Central memory unavailable. Continuing without lessons.",
            }

    def pending(self):
        return sorted(self.root.glob("*.json"))

    def _eligible_report(self, path, owner):
        item = json.loads(path.read_text())
        if item["endpoint"] != self.url or (
            item["owner"] != owner if item["owner"] else item["scope"] != self.scope
        ):
            return None
        return LiveReport.model_validate(item["report"])

    def _send(self, path, owner, report=None):
        if report is None:
            report = self._eligible_report(path, owner)
            if report is None:
                return False
        key = str(report.analysis_id)
        ack = self._request(
            "POST",
            "analyses",
            headers={"Idempotency-Key": key, "X-Memory-Owner": owner},
            json=report.model_dump(mode="json"),
        )
        if not isinstance(ack, dict) or ack.get("analysis_id") != key:
            raise ValueError("Unexpected acknowledgement")
        path.unlink(missing_ok=True)
        return True

    def status(self, owner):
        status = QueueStatus()
        for path in self.pending():
            try:
                if self._eligible_report(path, owner) is None:
                    status.unrelated += 1
                else:
                    status.pending += 1
            except (OSError, ValueError, TypeError, KeyError):
                status.invalid += 1
        return status

    def sync(self, owner, limit=None):
        self.failures.clear()
        sent = attempts = 0
        queue = []
        for path in self.pending():
            try:
                queue.append((path.stat().st_mtime_ns, path))
            except OSError:
                continue
        for _, path in sorted(queue):
            if limit is not None and attempts >= limit:
                break
            try:
                report = self._eligible_report(path, owner)
            except (OSError, ValueError, TypeError, KeyError):
                continue
            if report is None:
                continue
            attempts += 1
            try:
                sent += int(self._send(path, owner, report))
            except MemoryAPIError as exc:
                self.failures[str(exc)] += 1
                if exc.stop:
                    break
            except (requests.RequestException, TimeoutError):
                self.failures["Memory connection failed. Retry later."] += 1
                break
            except (OSError, ValueError, TypeError, KeyError):
                self.failures["Could not confirm delivery."] += 1
            else:
                continue
            # One rejected report must not starve later reports on bounded retries.
            with contextlib.suppress(OSError):
                os.utime(path, follow_symlinks=False)
        return sent

    def publish(self, state, config):
        if not self.enabled:
            self.note = "Central memory is not configured. Report not synced."
            return
        try:
            key = UUID(state["live_analysis_id"])
            path = self.root / f"{key}.json"
            owner = state.get("live_owner") or None
            if not owner and self.pin.exists():
                owner = json.loads(self.pin.read_text())
            if not path.exists():
                report = build_report(
                    state, config, key, datetime.fromisoformat(state["live_started_at"])
                )
                _write(
                    path,
                    {
                        "endpoint": self.url,
                        "owner": owner,
                        "scope": self.scope,
                        "report": report.model_dump(mode="json"),
                    },
                )
        except Exception:
            self.note = "Memory report could not be queued."
            return
        self.note = "Memory report queued. Retry with finbotagents memory sync."
        try:
            if state.get("live_owner") and self._send(path, owner):
                self.note = "Memory report synced."
                self.sync(owner, limit=2)
                if self.failures:
                    self.note += " Earlier reports remain queued. Run finbotagents memory sync."
        except MemoryAPIError as exc:
            self.note += f" {exc}"
        except (requests.RequestException, TimeoutError):
            self.note += " Memory connection failed."
        except (OSError, ValueError, TypeError, KeyError):
            self.note += " Could not confirm delivery."
