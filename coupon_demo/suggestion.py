"""Anonymous course-change suggestion rights for actually redeemed guests.

This module adds a second, deliberately separate service next to the coupon
provenance/redemption demo:

* the rights desk (发权处) registers eligibility from a *real redemption* and
  hands the guest one anonymous bearer voucher; it never touches suggestion
  content;
* the suggestion box (建议盒) only receives the bearer voucher, one of two
  preset course-change options and the guest's actively ticked public consent.
  It stores no ticket number, secret, claim time or person-linking id;
* the chair desk (主持台) may form exactly one aggregate agenda material per
  event and only that aggregate is exposed for scheduling.  Raw suggestions
  are never handed to the duty group.

The museum has selected the **combined-group service** (合组受理): people from
several groups are pooled for the museum-wide count.  Consequently group labels
are never persisted, and neither the agenda material nor the holder query can
be split back into groups.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
from typing import Any

from .service import (
    ConflictError,
    CouponService,
    EligibilityError,
    NotFoundError,
    ValidationError,
    new_id,
    now_iso,
)

# Preset synthetic course-change choices.  No free text ever enters the box.
COURSE_CHANGE_OPTIONS: dict[str, str] = {
    "MERGE": "合并两节连上",
    "SPLIT": "拆分为两次",
}

MUSEUM_SERVICE = "combined"

# Role-separated keys.  The rights desk hashes the bearer token with RIGHTS_KEY;
# the suggestion box stores a different BOX_KEY reference to the same token, so
# the box table never even contains the code the rights desk recorded.
RIGHTS_KEY = b"local-suggestion-rights-desk-key-v1"
BOX_KEY = b"local-anonymous-suggestion-box-key-v1"
PERSON_KEY = b"local-suggestion-person-identity-key-v1"


def _mac(key: bytes, value: str) -> str:
    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()


def rights_hash(token: str) -> str:
    return _mac(RIGHTS_KEY, token)


def box_ref(token: str) -> str:
    return _mac(BOX_KEY, token)


def person_key_hash(person_ref: str) -> str:
    return _mac(PERSON_KEY, person_ref.strip().casefold())


SUGGESTION_SCHEMA = """
CREATE TABLE IF NOT EXISTS suggestion_events (
  event_id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  service_mode TEXT NOT NULL DEFAULT 'combined',
  topic_notice TEXT NOT NULL DEFAULT '',
  notice_version INTEGER NOT NULL DEFAULT 1,
  min_protected INTEGER NOT NULL DEFAULT 3,
  status TEXT NOT NULL DEFAULT 'open',
  deadline TEXT,
  receipt_channel_ok INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS suggestion_rights (
  right_id TEXT PRIMARY KEY,
  event_id TEXT NOT NULL REFERENCES suggestion_events(event_id),
  redemption_id TEXT NOT NULL,
  short_no TEXT NOT NULL,
  person_key_hash TEXT NOT NULL,
  voucher_hash TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL DEFAULT 'issued',
  issued_at TEXT NOT NULL,
  used_at TEXT,
  UNIQUE(event_id, redemption_id),
  UNIQUE(event_id, person_key_hash),
  UNIQUE(event_id, short_no)
);

CREATE TABLE IF NOT EXISTS suggestions (
  suggestion_id TEXT PRIMARY KEY,
  receipt_id TEXT NOT NULL UNIQUE,
  event_id TEXT NOT NULL REFERENCES suggestion_events(event_id),
  box_ref TEXT NOT NULL UNIQUE,
  option_code TEXT NOT NULL,
  consent_public INTEGER NOT NULL,
  notice_version INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'accepted',
  delivery_status TEXT NOT NULL DEFAULT 'delivered',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agenda_materials (
  material_id TEXT PRIMARY KEY,
  event_id TEXT NOT NULL UNIQUE REFERENCES suggestion_events(event_id),
  title TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'ready',
  purpose_revoked INTEGER NOT NULL DEFAULT 0,
  protected_count INTEGER NOT NULL,
  option_summary_json TEXT NOT NULL,
  topic_notice TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agenda_slots (
  slot_id TEXT PRIMARY KEY,
  event_id TEXT NOT NULL,
  material_id TEXT NOT NULL REFERENCES agenda_materials(material_id),
  slot_date TEXT NOT NULL,
  slot_time TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'registered',
  signed_by TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_agenda_slot_date_active
  ON agenda_slots(slot_date) WHERE status = 'registered';

CREATE TABLE IF NOT EXISTS holder_tasks (
  task_id TEXT PRIMARY KEY,
  event_id TEXT NOT NULL,
  box_ref TEXT NOT NULL,
  kind TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',
  message TEXT NOT NULL,
  created_at TEXT NOT NULL,
  resolved_at TEXT
);
"""


class SuggestionService:
    """Anonymous course-change intake, protection and scheduling."""

    def __init__(self, coupons: CouponService) -> None:
        self.coupons = coupons
        self.conn: sqlite3.Connection = coupons.conn
        self.lock = coupons.lock
        self.conn.executescript(SUGGESTION_SCHEMA)
        self.conn.commit()

    # ---------- helpers ----------

    def _audit(self, event_type: str, aggregate_id: str, detail: dict[str, Any]) -> None:
        self.conn.execute(
            """INSERT INTO audit_events
               (event_type, aggregate_type, aggregate_id, detail_json, created_at)
               VALUES (?, 'suggestion', ?, ?, ?)""",
            (event_type, aggregate_id, json.dumps(detail, ensure_ascii=False, sort_keys=True), now_iso()),
        )

    def _event(self, event_id: str) -> sqlite3.Row:
        row = self.conn.execute(
            "SELECT * FROM suggestion_events WHERE event_id=?", (event_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"event not found: {event_id}")
        return row

    def _ensure_task(self, event_id: str, ref: str, kind: str, message: str) -> None:
        existing = self.conn.execute(
            """SELECT 1 FROM holder_tasks
               WHERE event_id=? AND box_ref=? AND kind=? AND status='open'""",
            (event_id, ref, kind),
        ).fetchone()
        if existing:
            return
        self.conn.execute(
            """INSERT INTO holder_tasks
               (task_id, event_id, box_ref, kind, status, message, created_at)
               VALUES (?, ?, ?, ?, 'open', ?, ?)""",
            (new_id("TASK"), event_id, ref, kind, message, now_iso()),
        )

    def _resolve_tasks(self, event_id: str, ref: str, kinds: list[str] | None = None) -> None:
        sql = """UPDATE holder_tasks SET status='resolved', resolved_at=?
                 WHERE event_id=? AND box_ref=? AND status='open'"""
        params: list[Any] = [now_iso(), event_id, ref]
        if kinds:
            sql += " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
            params.extend(kinds)
        self.conn.execute(sql, params)

    def reset_data(self) -> None:
        with self.lock, self.conn:
            for table in (
                "holder_tasks",
                "agenda_slots",
                "agenda_materials",
                "suggestions",
                "suggestion_rights",
                "suggestion_events",
            ):
                self.conn.execute(f"DELETE FROM {table}")

    # ---------- museum service selection / events ----------

    def get_museum_service(self) -> dict[str, Any]:
        return {
            "service_mode": MUSEUM_SERVICE,
            "summary": "合组受理：跨组汇合人数，形成全馆一份不能拆回组别的议事材料。",
            "percent_group_supported": False,
        }

    def create_event(
        self,
        *,
        event_id: str | None = None,
        title: str,
        topic_notice: str = "",
        min_protected: int = 3,
        deadline: str | None = None,
        service_mode: str = MUSEUM_SERVICE,
    ) -> dict[str, Any]:
        if service_mode != MUSEUM_SERVICE:
            raise ValidationError(
                "本馆已选定合组受理；不提供按组收件服务",
                details={"selected_service": MUSEUM_SERVICE},
            )
        if min_protected < 3:
            raise ValidationError("min_protected must be at least 3 to protect散客")
        event_id = event_id or new_id("EVT")
        with self.lock, self.conn:
            if self.conn.execute(
                "SELECT 1 FROM suggestion_events WHERE event_id=?", (event_id,)
            ).fetchone():
                raise ConflictError(f"event already exists: {event_id}")
            self.conn.execute(
                """INSERT INTO suggestion_events
                   (event_id, title, service_mode, topic_notice, notice_version,
                    min_protected, status, deadline, receipt_channel_ok, created_at)
                   VALUES (?, ?, ?, ?, 1, ?, 'open', ?, 1, ?)""",
                (event_id, title, service_mode, topic_notice, min_protected, deadline, now_iso()),
            )
            self._audit("suggestion_event_created", event_id, {"title": title})
        return self.get_event(event_id)

    def get_event(self, event_id: str) -> dict[str, Any]:
        row = self._event(event_id)
        return {
            "event_id": row["event_id"],
            "title": row["title"],
            "service_mode": row["service_mode"],
            "topic_notice": row["topic_notice"],
            "notice_version": row["notice_version"],
            "min_protected": row["min_protected"],
            "status": row["status"],
            "deadline": row["deadline"],
            "created_at": row["created_at"],
        }

    def list_events(self) -> list[dict[str, Any]]:
        return [
            self.get_event(r["event_id"])
            for r in self.conn.execute(
                "SELECT event_id FROM suggestion_events ORDER BY created_at"
            ).fetchall()
        ]

    def update_topic_notice(self, event_id: str, topic_notice: str) -> dict[str, Any]:
        """Advance the current-period notice; older submissions stop counting.

        The chair desk must use the *current* notice, so a notice bump makes
        previously accepted suggestions ineligible for the aggregate material
        until they are resubmitted.
        """
        event = self._event(event_id)
        version = event["notice_version"] + 1
        with self.lock, self.conn:
            self.conn.execute(
                """UPDATE suggestion_events SET topic_notice=?, notice_version=?
                   WHERE event_id=?""",
                (topic_notice, version, event_id),
            )
            self._audit(
                "topic_notice_updated",
                event_id,
                {"notice_version": version, "topic_notice": topic_notice},
            )
        return self.get_event(event_id)

    def set_receipt_channel(self, event_id: str, ok: bool) -> dict[str, Any]:
        """Simulate the private receipt delivery channel for an event."""
        self._event(event_id)
        with self.lock, self.conn:
            self.conn.execute(
                "UPDATE suggestion_events SET receipt_channel_ok=? WHERE event_id=?",
                (1 if ok else 0, event_id),
            )
        return self.get_event(event_id)

    # ---------- rights desk ----------

    def issue_right(
        self,
        event_id: str,
        redemption_id: str,
        *,
        person_ref: str,
        short_no: str | None = None,
    ) -> dict[str, Any]:
        """Register one eligibility from one actual redemption.

        The desk verifies the claim, the successful redemption and a historical
        counter receipt for the same stack.  Issuance is idempotent per
        redemption and per person: a second real slip of the same person (even
        at another counter) never yields another voucher.
        """
        event = self._event(event_id)
        if event["status"] != "open":
            raise EligibilityError("event is not open")
        if not person_ref or not person_ref.strip():
            raise ValidationError("person_ref is required by the rights desk")

        redemption = self.conn.execute(
            """SELECT r.redemption_id, r.ticket_no, r.counter_id, r.created_at AS redeemed_at,
                      c.status, c.stack_id
               FROM redemptions r JOIN coupons c ON c.ticket_no = r.ticket_no
               WHERE r.redemption_id=?""",
            (redemption_id,),
        ).fetchone()
        if redemption is None:
            raise NotFoundError(f"redemption not found: {redemption_id}")
        if redemption["status"] != "redeemed":
            raise EligibilityError("redemption is not actually completed")
        if redemption["redeemed_at"] < event["created_at"]:
            raise EligibilityError(
                "redemption happened before this event opened",
                details={"event_id": event_id},
            )
        if not self.conn.execute(
            "SELECT 1 FROM claims WHERE ticket_no=?", (redemption["ticket_no"],)
        ).fetchone():
            raise EligibilityError("no signed claim record for this redemption")
        if not self.conn.execute(
            """SELECT 1 FROM counter_receipts
               WHERE counter_id=? AND (stack_id=? OR original_stack_id=?)""",
            (redemption["counter_id"], redemption["stack_id"], redemption["stack_id"]),
        ).fetchone():
            raise EligibilityError("no counter receipt (current or historical) for this stack")

        with self.lock, self.conn:
            same_redemption = self.conn.execute(
                """SELECT * FROM suggestion_rights
                   WHERE event_id=? AND redemption_id=?""",
                (event_id, redemption_id),
            ).fetchone()
            if same_redemption is not None:
                return self._issued_result(same_redemption, already=True, reason="same_redemption")

            ph = person_key_hash(person_ref)
            same_person = self.conn.execute(
                """SELECT * FROM suggestion_rights
                   WHERE event_id=? AND person_key_hash=?""",
                (event_id, ph),
            ).fetchone()
            if same_person is not None:
                return self._issued_result(same_person, already=True, reason="same_person")

            short = short_no or redemption["ticket_no"]
            if self.conn.execute(
                """SELECT 1 FROM suggestion_rights
                   WHERE event_id=? AND short_no=?""",
                (event_id, short),
            ).fetchone():
                raise ConflictError("short number already registered for this event")

            token = secrets.token_hex(24)
            right_id = new_id("RIGHT")
            self.conn.execute(
                """INSERT INTO suggestion_rights
                   (right_id, event_id, redemption_id, short_no, person_key_hash,
                    voucher_hash, status, issued_at)
                   VALUES (?, ?, ?, ?, ?, ?, 'issued', ?)""",
                (right_id, event_id, redemption_id, short, ph, rights_hash(token), now_iso()),
            )
            self._audit(
                "suggestion_right_issued",
                right_id,
                {"event_id": event_id, "short_no": short},
            )
            row = self.conn.execute(
                "SELECT * FROM suggestion_rights WHERE right_id=?", (right_id,)
            ).fetchone()
        result = self._issued_result(row, already=False, reason="new")
        result["voucher"] = token
        return result

    def _issued_result(self, row: sqlite3.Row, *, already: bool, reason: str) -> dict[str, Any]:
        # No ticket number, secret, redemption id or person hash is exposed.
        return {
            "right_id": row["right_id"],
            "event_id": row["event_id"],
            "short_no": row["short_no"],
            "status": row["status"],
            "already_issued": already,
            "reason": reason,
            "voucher": None,
        }

    # ---------- suggestion box ----------

    def submit_suggestion(
        self,
        event_id: str,
        *,
        voucher: str,
        option_code: str,
        consent_public: bool,
    ) -> dict[str, Any]:
        """Anonymous intake.  Receives only bearer voucher, option and consent."""
        event = self._event(event_id)
        if event["status"] != "open":
            raise EligibilityError("event is not open")
        if event["deadline"] and now_iso() > event["deadline"]:
            raise EligibilityError("submission deadline has passed", details={"deadline": event["deadline"]})
        if option_code not in COURSE_CHANGE_OPTIONS:
            raise ValidationError(
                "option_code must be one of the preset synthetic options",
                details={"options": list(COURSE_CHANGE_OPTIONS)},
            )
        if consent_public is not True:
            raise ValidationError("公开同意必须由本人主动勾选")

        rh = rights_hash(voucher)
        right = self.conn.execute(
            """SELECT * FROM suggestion_rights
               WHERE event_id=? AND voucher_hash=?""",
            (event_id, rh),
        ).fetchone()
        if right is None:
            raise NotFoundError("voucher is not valid for this event")
        if right["status"] == "void":
            raise EligibilityError("voucher has been voided")

        br = box_ref(voucher)
        with self.lock, self.conn:
            existing = self.conn.execute(
                "SELECT * FROM suggestions WHERE box_ref=?", (br,)
            ).fetchone()
            if existing is not None:
                if existing["event_id"] != event_id:
                    raise ConflictError("voucher belongs to a different event")
                if existing["option_code"] != option_code:
                    raise ConflictError("resubmission changed the preset option")
                if not existing["consent_public"]:
                    raise ValidationError("公开同意必须由本人主动勾选")
                self._refresh_protection(event)
                existing = self._retry_delivery(event, existing)
                return self._receipt(event_id, right, existing, resent=True)

            if right["status"] != "issued":
                raise ConflictError("voucher was already consumed")
            delivery = "delivered" if event["receipt_channel_ok"] else "failed"
            suggestion_id = new_id("SUG")
            receipt_id = new_id("RECEIPT")
            ts = now_iso()
            self.conn.execute(
                "UPDATE suggestion_rights SET status='used', used_at=? WHERE right_id=?",
                (ts, right["right_id"]),
            )
            self.conn.execute(
                """INSERT INTO suggestions
                   (suggestion_id, receipt_id, event_id, box_ref, option_code,
                    consent_public, notice_version, status, delivery_status,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, 1, ?, 'accepted', ?, ?, ?)""",
                (
                    suggestion_id,
                    receipt_id,
                    event_id,
                    br,
                    option_code,
                    event["notice_version"],
                    delivery,
                    ts,
                    ts,
                ),
            )
            if delivery == "failed":
                self._ensure_task(
                    event_id,
                    br,
                    "receipt_delivery_failed",
                    "私人回执送达失败；请凭原凭件在截止前重新递交同一份建议。",
                )
            self._refresh_protection(event)
            self._audit(
                "suggestion_accepted",
                suggestion_id,
                {"event_id": event_id, "option_code": option_code, "delivery": delivery},
            )
            row = self.conn.execute(
                "SELECT * FROM suggestions WHERE suggestion_id=?", (suggestion_id,)
            ).fetchone()
            return self._receipt(event_id, right, row, resent=False)

    def _retry_delivery(self, event: sqlite3.Row, suggestion: sqlite3.Row) -> sqlite3.Row:
        if suggestion["delivery_status"] == "failed" and event["receipt_channel_ok"]:
            self.conn.execute(
                """UPDATE suggestions SET delivery_status='delivered', updated_at=?
                   WHERE suggestion_id=?""",
                (now_iso(), suggestion["suggestion_id"]),
            )
            self._resolve_tasks(
                suggestion["event_id"], suggestion["box_ref"], ["receipt_delivery_failed"]
            )
        return self.conn.execute(
            "SELECT * FROM suggestions WHERE suggestion_id=?",
            (suggestion["suggestion_id"],),
        ).fetchone()

    def _valid_suggestions(self, event_id: str, notice_version: int) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT * FROM suggestions
               WHERE event_id=? AND consent_public=1 AND notice_version=?
               ORDER BY created_at""",
            (event_id, notice_version),
        ).fetchall()

    def _refresh_protection(self, event: sqlite3.Row) -> None:
        """Leave a queryable pending task when protection is not yet available."""
        valid = self._valid_suggestions(event["event_id"], event["notice_version"])
        material = self.conn.execute(
            "SELECT * FROM agenda_materials WHERE event_id=?", (event["event_id"],)
        ).fetchone()
        if material is None and len(valid) < event["min_protected"]:
            for s in valid:
                self._ensure_task(
                    event["event_id"],
                    s["box_ref"],
                    "missing_protection",
                    "该建议尚未达到匿名保护门槛，暂不能形成可公开的议事材料。",
                )
        elif material is None and len(valid) >= event["min_protected"]:
            for s in valid:
                self._resolve_tasks(event["event_id"], s["box_ref"], ["missing_protection"])
                self._ensure_task(
                    event["event_id"],
                    s["box_ref"],
                    "awaiting_host_material",
                    "匿名保护已可成立，等待主持台形成当期议事材料。",
                )

    # ---------- chair desk ----------

    def host_verify_voucher(self, event_id: str, voucher: str) -> dict[str, Any]:
        """Check a previously accepted voucher was actually consumed.

        The result carries no person, ticket, secret, short number or claim
        time, so the chair desk cannot infer who the holder is.
        """
        event = self._event(event_id)
        rh, br = rights_hash(voucher), box_ref(voucher)
        right = self.conn.execute(
            "SELECT * FROM suggestion_rights WHERE event_id=? AND voucher_hash=?",
            (event_id, rh),
        ).fetchone()
        sug = self.conn.execute(
            "SELECT * FROM suggestions WHERE box_ref=? AND event_id=?", (br, event_id)
        ).fetchone()
        return {
            "event_id": event_id,
            "consumed": bool(right is not None and right["status"] == "used" and sug is not None),
            "consent_public": bool(sug and sug["consent_public"]),
            "notice_current": bool(sug and sug["notice_version"] == event["notice_version"]),
            "protected": bool(sug and sug["status"] == "protected"),
        }

    def form_agenda_material(self, event_id: str, *, title: str | None = None) -> dict[str, Any]:
        """Form one museum-level aggregate material from protected suggestions."""
        event = self._event(event_id)
        existing = self.conn.execute(
            "SELECT * FROM agenda_materials WHERE event_id=?", (event_id,)
        ).fetchone()
        if existing is not None:
            return self._public_material(existing)

        valid = list(self._valid_suggestions(event_id, event["notice_version"]))
        if len(valid) < event["min_protected"]:
            raise EligibilityError(
                "not enough independently protected suggestions to form a material",
                details={
                    "event_id": event_id,
                    "protected_count": len(valid),
                    "min_protected": event["min_protected"],
                    "note": "散客不足保护门槛，不生成可公开材料；持件人保留可查欠办。",
                },
            )

        summary: dict[str, int] = {code: 0 for code in COURSE_CHANGE_OPTIONS}
        for s in valid:
            summary[s["option_code"]] += 1

        material_id = new_id("AGENDA")
        material_title = title or f"{event['title']} · 匿名改课议事材料"
        ts = now_iso()
        with self.lock, self.conn:
            self.conn.execute(
                """INSERT INTO agenda_materials
                   (material_id, event_id, title, status, purpose_revoked,
                    protected_count, option_summary_json, topic_notice,
                    created_at, updated_at)
                   VALUES (?, ?, ?, 'ready', 0, ?, ?, ?, ?, ?)""",
                (
                    material_id,
                    event_id,
                    material_title,
                    len(valid),
                    json.dumps(summary, ensure_ascii=False, sort_keys=True),
                    event["topic_notice"],
                    ts,
                    ts,
                ),
            )
            for s in valid:
                self.conn.execute(
                    "UPDATE suggestions SET status='protected', updated_at=? WHERE suggestion_id=?",
                    (ts, s["suggestion_id"]),
                )
                self._resolve_tasks(
                    event_id, s["box_ref"], ["missing_protection", "awaiting_host_material"]
                )
            self._audit(
                "agenda_material_formed",
                material_id,
                {"event_id": event_id, "protected_count": len(valid)},
            )
            row = self.conn.execute(
                "SELECT * FROM agenda_materials WHERE material_id=?", (material_id,)
            ).fetchone()
        return self._public_material(row)

    def sign_agenda_slot(
        self,
        material_id: str,
        *,
        slot_date: str,
        slot_time: str = "16:00",
        signed_by: str = "主持台",
    ) -> dict[str, Any]:
        """Reserve the one bookable slot of the day for this material."""
        material = self.conn.execute(
            "SELECT * FROM agenda_materials WHERE material_id=?", (material_id,)
        ).fetchone()
        if material is None:
            raise NotFoundError(f"material not found: {material_id}")
        if material["purpose_revoked"] or material["status"] == "revoked":
            raise EligibilityError(
                "agenda purpose has been revoked; the slot cannot be signed",
                details={"material_id": material_id, "status": material["status"]},
            )
        existing_slot = self.conn.execute(
            """SELECT * FROM agenda_slots
               WHERE material_id=? AND status='registered'""",
            (material_id,),
        ).fetchone()
        if existing_slot is not None:
            # Idempotent: a resend cannot take an additional slot.
            return self._public_slot(existing_slot)
        conflict = self.conn.execute(
            """SELECT * FROM agenda_slots
               WHERE slot_date=? AND status='registered'""",
            (slot_date,),
        ).fetchone()
        if conflict is not None:
            raise ConflictError(
                "the single bookable slot for that day is already taken",
                details={"slot_date": slot_date},
            )

        slot_id = new_id("SLOT")
        ts = now_iso()
        with self.lock, self.conn:
            self.conn.execute(
                """INSERT INTO agenda_slots
                   (slot_id, event_id, material_id, slot_date, slot_time,
                    status, signed_by, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'registered', ?, ?, ?)""",
                (slot_id, material["event_id"], material_id, slot_date, slot_time, signed_by, ts, ts),
            )
            self.conn.execute(
                "UPDATE agenda_materials SET status='signed', updated_at=? WHERE material_id=?",
                (ts, material_id),
            )
            self._audit(
                "agenda_slot_registered",
                slot_id,
                {"material_id": material_id, "slot_date": slot_date, "slot_time": slot_time},
            )
            row = self.conn.execute(
                "SELECT * FROM agenda_slots WHERE slot_id=?", (slot_id,)
            ).fetchone()
        return self._public_slot(row)

    def revoke_agenda_purpose(
        self, material_id: str, *, reason: str, revoked_by: str = "主持台"
    ) -> dict[str, Any]:
        """Only the chair desk may withdraw the lawful purpose of the topic."""
        material = self.conn.execute(
            "SELECT * FROM agenda_materials WHERE material_id=?", (material_id,)
        ).fetchone()
        if material is None:
            raise NotFoundError(f"material not found: {material_id}")
        ts = now_iso()
        with self.lock, self.conn:
            self.conn.execute(
                """UPDATE agenda_materials SET purpose_revoked=1, status='revoked',
                   updated_at=? WHERE material_id=?""",
                (ts, material_id),
            )
            self.conn.execute(
                """UPDATE agenda_slots SET status='cancelled', updated_at=?
                   WHERE material_id=? AND status='registered'""",
                (ts, material_id),
            )
            valid = self.conn.execute(
                """SELECT * FROM suggestions
                   WHERE event_id=? AND consent_public=1
                     AND status IN ('accepted','protected')""",
                (material["event_id"],),
            ).fetchall()
            for s in valid:
                self._ensure_task(
                    material["event_id"],
                    s["box_ref"],
                    "agenda_purpose_revoked",
                    "当期议题的合法用途已被主持台撤去；时段不能签署，请保留凭件待办。",
                )
            self._audit(
                "agenda_purpose_revoked",
                material_id,
                {"reason": reason, "revoked_by": revoked_by},
            )
        return self._public_material(
            self.conn.execute(
                "SELECT * FROM agenda_materials WHERE material_id=?", (material_id,)
            ).fetchone()
        )

    # ---------- holder / public reads ----------

    def get_holder_receipt(self, voucher: str) -> dict[str, Any]:
        """Bearer lookup for the holder only; never reveals identity."""
        rh, br = rights_hash(voucher), box_ref(voucher)
        right = self.conn.execute(
            "SELECT * FROM suggestion_rights WHERE voucher_hash=?", (rh,)
        ).fetchone()
        if right is None:
            raise NotFoundError("voucher not found")
        sug = self.conn.execute(
            "SELECT * FROM suggestions WHERE box_ref=?", (br,)
        ).fetchone()
        return self._receipt(right["event_id"], right, sug, resent=False)

    def _receipt(
        self, event_id: str, right: sqlite3.Row, sug: sqlite3.Row | None, *, resent: bool
    ) -> dict[str, Any]:
        event = self._event(event_id)
        tasks: list[dict[str, Any]] = []
        material = None
        slot = None
        if sug is not None:
            tasks = [
                {"kind": r["kind"], "status": r["status"], "message": r["message"]}
                for r in self.conn.execute(
                    """SELECT * FROM holder_tasks
                       WHERE event_id=? AND box_ref=? AND status='open'
                       ORDER BY created_at""",
                    (event_id, sug["box_ref"]),
                ).fetchall()
            ]
            material_row = self.conn.execute(
                "SELECT * FROM agenda_materials WHERE event_id=?", (event_id,)
            ).fetchone()
            if material_row is not None:
                material = self._public_material(material_row)
                slot_row = self.conn.execute(
                    """SELECT * FROM agenda_slots
                       WHERE material_id=? AND status='registered'""",
                    (material_row["material_id"],),
                ).fetchone()
                if slot_row is not None:
                    slot = self._public_slot(slot_row)
        holder_status = "issued_unused" if sug is None else sug["status"]
        return {
            "event_id": event_id,
            "receipt_id": sug["receipt_id"] if sug else None,
            "holder_status": holder_status,
            "option_code": sug["option_code"] if sug else None,
            "consent_public": bool(sug["consent_public"]) if sug else False,
            "delivery_status": sug["delivery_status"] if sug else None,
            "protected": bool(sug and sug["status"] == "protected"),
            "notice_current": bool(sug and sug["notice_version"] == event["notice_version"]),
            "resent": resent,
            "pending_tasks": tasks,
            "material": material,
            "slot": slot,
            "holder_query_token": None,  # holder already possesses the token
            "identity_exposed": False,
        }

    def _public_material(self, row: sqlite3.Row) -> dict[str, Any]:
        slot_row = self.conn.execute(
            """SELECT * FROM agenda_slots
               WHERE material_id=? AND status='registered'""",
            (row["material_id"],),
        ).fetchone()
        return {
            "material_id": row["material_id"],
            "event_id": row["event_id"],
            "title": row["title"],
            "status": row["status"],
            "purpose_revoked": bool(row["purpose_revoked"]),
            "protected_count": row["protected_count"],
            "option_summary": json.loads(row["option_summary_json"]),
            "topic_notice": row["topic_notice"],
            "slot": self._public_slot(slot_row) if slot_row else None,
            "note": "全馆合计；不含组别、个人、票号或任何可映回持件人的编号。",
        }

    def _public_slot(self, row: sqlite3.Row) -> dict[str, Any]:
        event = self.conn.execute(
            "SELECT title FROM suggestion_events WHERE event_id=?", (row["event_id"],)
        ).fetchone()
        material = self.conn.execute(
            "SELECT title, protected_count, option_summary_json FROM agenda_materials WHERE material_id=?",
            (row["material_id"],),
        ).fetchone()
        return {
            "slot_id": row["slot_id"],
            "event_id": row["event_id"],
            "event_title": event["title"] if event else "",
            "material_id": row["material_id"],
            "material_title": material["title"] if material else "",
            "protected_count": material["protected_count"] if material else 0,
            "option_summary": json.loads(material["option_summary_json"]) if material else {},
            "slot_date": row["slot_date"],
            "slot_time": row["slot_time"],
            "status": row["status"],
            "signed_by": row["signed_by"],
        }

    def get_calendar(self) -> dict[str, Any]:
        """Public agenda calendar: aggregate, group-free, identity-free."""
        slots = [
            self._public_slot(r)
            for r in self.conn.execute(
                """SELECT * FROM agenda_slots
                   WHERE status='registered'
                   ORDER BY slot_date, slot_time"""
            ).fetchall()
        ]
        return {
            "service_mode": MUSEUM_SERVICE,
            "slots": slots,
            "note": "日历只显示全馆合计量；不能据回执拆回组别或识别个人。",
        }

    def get_state(self) -> dict[str, Any]:
        """Redacted board view; raw suggestions are never listed."""
        materials = [
            self._public_material(r)
            for r in self.conn.execute(
                "SELECT * FROM agenda_materials ORDER BY created_at"
            ).fetchall()
        ]
        return {
            "museum_service": self.get_museum_service(),
            "events": self.list_events(),
            "materials": materials,
            "calendar": self.get_calendar(),
            "rights_issued": self.conn.execute(
                "SELECT COUNT(*) AS n FROM suggestion_rights"
            ).fetchone()["n"],
            "rights_consumed": self.conn.execute(
                "SELECT COUNT(*) AS n FROM suggestion_rights WHERE status='used'"
            ).fetchone()["n"],
            "note": "不展示原始建议、票号、暗码、领奖时刻或人员映射。",
        }
