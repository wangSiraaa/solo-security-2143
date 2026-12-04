"""Acceptance scenarios for the anonymous course-change suggestion service.

Every scenario starts from empty coupon + suggestion tables so each can be
read as an independent walk-through.
"""
from __future__ import annotations

from typing import Any

from .service import CouponService
from .suggestion import COURSE_CHANGE_OPTIONS, SuggestionService


def _redeem(
    coupons: CouponService,
    *,
    stack_id: str,
    ticket_no: str,
    secret: str,
    counter_id: str,
    holder: str,
) -> dict[str, Any]:
    coupons.claim_coupon(ticket_no, holder_name=holder, counter_id=counter_id)
    return coupons.redeem_coupon(
        ticket_no, secret, counter_id=counter_id, benefit=f"{holder}的演练福利"
    )


def _secret(manifest: list[dict[str, str]], ticket_no: str) -> str:
    return next(x["secret"] for x in manifest if x["ticket_no"] == ticket_no)


def _prepare_stack(
    coupons: CouponService,
    *,
    lot_id: str,
    source_id: str,
    stack_id: str,
    ticket_nos: list[str],
    seal_id: str,
    counter_id: str,
    seed: str,
) -> dict[str, Any]:
    coupons.register_material(lot_id=lot_id, quantity=20, note="匿名建议演练用券")
    source = coupons.install_independent_source(
        "printer-s", source_id=source_id, seed=seed, freeze_old_state=False
    )
    printed = coupons.print_packet(
        stack_id=stack_id,
        source_id=source["source_id"],
        material_lot_id=lot_id,
        count=len(ticket_nos),
        ticket_nos=ticket_nos,
        title="匿名建议演练叠",
        purpose="anonymous_suggestion_demo",
        seal_id=seal_id,
    )
    receipt = coupons.deliver_to_counter(
        stack_id, counter_id=counter_id, signed_by="柜台签收员", receipt_id=f"RCPT-{stack_id}"
    )
    return {
        "source": source,
        "printed": printed,
        "manifest": printed["print_manifest_once"],
        "receipt": receipt,
    }


def scenario_same_group_three(
    coupons: CouponService,
    suggestions: SuggestionService,
    *,
    tag: str = "",
    sign_slot: bool = True,
) -> dict[str, Any]:
    """Fresh event: three distinct real redeemers who each ticked consent.

    All three would belong to one group in the real world; the service
    deliberately never records the group label.  ``tag`` isolates a second run
    so a test can build two protected materials in one database.
    """
    suffix = f"-{tag}" if tag else ""
    event = suggestions.create_event(
        event_id="EVT-SAME-GROUP" + suffix,
        title="同组新来客改课" + suffix,
        topic_notice="本期议题：仅为本周课程时段安排提出改课；公开只显示全馆合计。",
        min_protected=3,
    )
    slot_date = "2026-12-05" if not suffix else "2026-12-07"
    prep = _prepare_stack(
        coupons,
        lot_id="LOT-SG" + suffix,
        source_id="SRC-SG" + suffix,
        stack_id="STACK-SG" + suffix,
        ticket_nos=["G-001" + suffix, "G-002" + suffix, "G-003" + suffix, "G-004" + suffix],
        seal_id="SEAL-SG" + suffix,
        counter_id="COUNTER-SG" + suffix,
        seed="same-group-demo-seed" + suffix,
    )
    guests = [
        ("guest-a" + suffix, "G-001" + suffix, "甲组来客一" + suffix),
        ("guest-b" + suffix, "G-002" + suffix, "甲组来客二" + suffix),
        ("guest-c" + suffix, "G-003" + suffix, "甲组来客三" + suffix),
    ]
    redemptions = []
    rights = []
    for person_ref, ticket, holder in guests:
        red = _redeem(
            coupons,
            stack_id="STACK-SG" + suffix,
            ticket_no=ticket,
            secret=_secret(prep["manifest"], ticket),
            counter_id="COUNTER-SG" + suffix,
            holder=holder,
        )
        redemptions.append({**red, "person_ref": person_ref})
        rights.append(
            suggestions.issue_right(
                event["event_id"], red["redemption_id"], person_ref=person_ref
            )
        )

    vouchers = [r["voucher"] for r in rights]
    submits = [
        suggestions.submit_suggestion(
            event["event_id"],
            voucher=vouchers[0],
            option_code="MERGE",
            consent_public=True,
        ),
        suggestions.submit_suggestion(
            event["event_id"],
            voucher=vouchers[1],
            option_code="SPLIT",
            consent_public=True,
        ),
        suggestions.submit_suggestion(
            event["event_id"],
            voucher=vouchers[2],
            option_code="MERGE",
            consent_public=True,
        ),
    ]
    material = suggestions.form_agenda_material(event["event_id"])
    slot = (
        suggestions.sign_agenda_slot(
            material["material_id"], slot_date=slot_date, slot_time="16:00"
        )
        if sign_slot
        else None
    )
    holder = suggestions.get_holder_receipt(vouchers[0])

    # Structural privacy checks: no group, identity, ticket or short number
    # may leak through the material, calendar or holder receipt.
    leaked = _leak_check(
        [material, slot, holder, suggestions.get_calendar(), suggestions.get_state()],
        banned=["guest-a", "G-001", "COUNTER-SG", "person_ref", "short_no", "甲组", "乙组"],
    )
    return {
        "event": event,
        "vouchers": vouchers,
        "rights": rights,
        "redemptions": redemptions,
        "submissions": submits,
        "material": material,
        "slot": slot,
        "holder_receipt": holder,
        "identity_leaks": leaked,
        "service_mode": suggestions.get_museum_service()["service_mode"],
    }


def scenario_duplicate_person(
    coupons: CouponService, suggestions: SuggestionService
) -> dict[str, Any]:
    """Third redemption replaced by the first person's second slip elsewhere."""
    event = suggestions.create_event(
        event_id="EVT-DUP",
        title="同一人第二笔实兑",
        topic_notice="本期议题：仅按真正已兑奖本人登记一次资格。",
        min_protected=3,
    )
    main = _prepare_stack(
        coupons,
        lot_id="LOT-DUP",
        source_id="SRC-DUP",
        stack_id="STACK-DUP",
        ticket_nos=["D-001", "D-002", "D-003"],
        seal_id="SEAL-DUP",
        counter_id="COUNTER-DUP-1",
        seed="duplicate-person-main-seed",
    )
    alt = _prepare_stack(
        coupons,
        lot_id="LOT-DUP-ALT",
        source_id="SRC-DUP-ALT",
        stack_id="STACK-DUP-ALT",
        ticket_nos=["X-001", "X-002"],
        seal_id="SEAL-DUP-ALT",
        counter_id="COUNTER-DUP-2",
        seed="duplicate-person-alt-seed",
    )

    first = _redeem(
        coupons,
        stack_id="STACK-DUP",
        ticket_no="D-001",
        secret=_secret(main["manifest"], "D-001"),
        counter_id="COUNTER-DUP-1",
        holder="同一人·第一笔",
    )
    second_person = _redeem(
        coupons,
        stack_id="STACK-DUP",
        ticket_no="D-002",
        secret=_secret(main["manifest"], "D-002"),
        counter_id="COUNTER-DUP-1",
        holder="另一人",
    )
    # Same person's second *real* redemption at another counter.
    second_slip = _redeem(
        coupons,
        stack_id="STACK-DUP-ALT",
        ticket_no="X-001",
        secret=_secret(alt["manifest"], "X-001"),
        counter_id="COUNTER-DUP-2",
        holder="同一人·第二笔",
    )

    r1 = suggestions.issue_right(
        event["event_id"], first["redemption_id"], person_ref="same-person"
    )
    r2 = suggestions.issue_right(
        event["event_id"], second_person["redemption_id"], person_ref="other-person"
    )
    # Second slip of the same person must not mint another qualification.
    r3 = suggestions.issue_right(
        event["event_id"], second_slip["redemption_id"], person_ref="same-person"
    )
    # Same redemption resubmitted to the rights desk is also idempotent.
    r1_again = suggestions.issue_right(
        event["event_id"], first["redemption_id"], person_ref="same-person"
    )

    issued = [r1, r2, r3, r1_again]
    real_vouchers = [r["voucher"] for r in issued if r["voucher"]]
    rights_count = suggestions.conn.execute(
        "SELECT COUNT(*) AS n FROM suggestion_rights WHERE event_id=?",
        (event["event_id"],),
    ).fetchone()["n"]
    return {
        "event": event,
        "redemptions": {
            "first": first,
            "other_person": second_person,
            "same_person_second_slip": second_slip,
        },
        "rights": issued,
        "vouchers_minted": len(real_vouchers),
        "rights_rows_after_three_redemptions": rights_count,
        "duplicate_reason": r3["reason"],
        "same_redemption_reason": r1_again["reason"],
    }


def scenario_delivery_failure_resend(
    coupons: CouponService, suggestions: SuggestionService
) -> dict[str, Any]:
    """Three real redeemers; the third private receipt fails, then is resent."""
    event = suggestions.create_event(
        event_id="EVT-RESEND",
        title="回执失败与重送",
        topic_notice="本期议题：回执失败可凭原凭件重送同一建议。",
        min_protected=3,
    )
    prep = _prepare_stack(
        coupons,
        lot_id="LOT-RS",
        source_id="SRC-RS",
        stack_id="STACK-RS",
        ticket_nos=["R-001", "R-002", "R-003", "R-004"],
        seal_id="SEAL-RS",
        counter_id="COUNTER-RS",
        seed="delivery-resend-seed",
    )
    suggestions.set_receipt_channel(event["event_id"], ok=False)
    guests = [
        ("rs-a", "R-001", "来客一"),
        ("rs-b", "R-002", "来客二"),
        ("rs-c", "R-003", "来客三"),
    ]
    vouchers = []
    for person_ref, ticket, holder in guests:
        red = _redeem(
            coupons,
            stack_id="STACK-RS",
            ticket_no=ticket,
            secret=_secret(prep["manifest"], ticket),
            counter_id="COUNTER-RS",
            holder=holder,
        )
        vouchers.append(
            suggestions.issue_right(
                event["event_id"], red["redemption_id"], person_ref=person_ref
            )["voucher"]
        )

    s1 = suggestions.submit_suggestion(
        event["event_id"], voucher=vouchers[0], option_code="MERGE", consent_public=True
    )
    s2 = suggestions.submit_suggestion(
        event["event_id"], voucher=vouchers[1], option_code="SPLIT", consent_public=True
    )
    s3_failed = suggestions.submit_suggestion(
        event["event_id"], voucher=vouchers[2], option_code="MERGE", consent_public=True
    )
    third_holder_before = suggestions.get_holder_receipt(vouchers[2])

    suggestions.set_receipt_channel(event["event_id"], ok=True)
    s3_resent = suggestions.submit_suggestion(
        event["event_id"], voucher=vouchers[2], option_code="MERGE", consent_public=True
    )
    # Resending again must not create a second suggestion or consume anything.
    s3_resent_again = suggestions.submit_suggestion(
        event["event_id"], voucher=vouchers[2], option_code="MERGE", consent_public=True
    )
    third_holder_after = suggestions.get_holder_receipt(vouchers[2])

    suggestion_rows = suggestions.conn.execute(
        "SELECT COUNT(*) AS n FROM suggestions WHERE event_id=?",
        (event["event_id"],),
    ).fetchone()["n"]

    material = suggestions.form_agenda_material(event["event_id"])
    slot = suggestions.sign_agenda_slot(
        material["material_id"], slot_date="2026-12-05", slot_time="16:00"
    )
    # The same material cannot take a second slot on resend.
    slot_again = suggestions.sign_agenda_slot(
        material["material_id"], slot_date="2026-12-05", slot_time="16:00"
    )
    registered = suggestions.conn.execute(
        "SELECT COUNT(*) AS n FROM agenda_slots WHERE status='registered'"
    ).fetchone()["n"]
    holder_final = suggestions.get_holder_receipt(vouchers[2])

    return {
        "event": event,
        "vouchers": vouchers,
        "submissions": {
            "first": s1,
            "second": s2,
            "third_failed": s3_failed,
            "third_resent": s3_resent,
            "third_resent_again": s3_resent_again,
        },
        "holder_before_resend": third_holder_before,
        "holder_after_resend": third_holder_after,
        "suggestion_rows": suggestion_rows,
        "material": material,
        "slot": slot,
        "slot_again": slot_again,
        "registered_slot_count": registered,
        "holder_final": holder_final,
    }


def scenario_revoked_purpose(
    coupons: CouponService, suggestions: SuggestionService
) -> dict[str, Any]:
    """Three distinct people; then the chair desk withdraws the topic's purpose."""
    event = suggestions.create_event(
        event_id="EVT-REVOKE",
        title="撤去合法用途",
        topic_notice="本期议题：即便来件资格有效，撤去用途后不得签下时段。",
        min_protected=3,
    )
    prep = _prepare_stack(
        coupons,
        lot_id="LOT-RV",
        source_id="SRC-RV",
        stack_id="STACK-RV",
        ticket_nos=["V-001", "V-002", "V-003", "V-004"],
        seal_id="SEAL-RV",
        counter_id="COUNTER-RV",
        seed="revoke-purpose-seed",
    )
    vouchers = []
    for person_ref, ticket, holder in [
        ("rv-a", "V-001", "来客一"),
        ("rv-b", "V-002", "来客二"),
        ("rv-c", "V-003", "来客三"),
    ]:
        red = _redeem(
            coupons,
            stack_id="STACK-RV",
            ticket_no=ticket,
            secret=_secret(prep["manifest"], ticket),
            counter_id="COUNTER-RV",
            holder=holder,
        )
        vouchers.append(
            suggestions.issue_right(
                event["event_id"], red["redemption_id"], person_ref=person_ref
            )["voucher"]
        )
    for i, voucher in enumerate(vouchers):
        suggestions.submit_suggestion(
            event["event_id"],
            voucher=voucher,
            option_code="MERGE" if i != 1 else "SPLIT",
            consent_public=True,
        )
    material = suggestions.form_agenda_material(event["event_id"])
    # The rights desk already consumed the vouchers; they remain valid evidence.
    verify_before = suggestions.host_verify_voucher(event["event_id"], vouchers[0])

    revoked = suggestions.revoke_agenda_purpose(
        material["material_id"], reason="主持台决定：本期议题合法用途撤去"
    )
    try:
        suggestions.sign_agenda_slot(
            material["material_id"], slot_date="2026-12-05", slot_time="16:00"
        )
        sign_error = None
    except Exception as exc:  # noqa: BLE001 - scenario surfaces the block
        sign_error = getattr(exc, "code", type(exc).__name__)

    holder = suggestions.get_holder_receipt(vouchers[0])
    slot_rows = suggestions.conn.execute(
        "SELECT COUNT(*) AS n FROM agenda_slots WHERE status='registered'"
    ).fetchone()["n"]
    return {
        "event": event,
        "vouchers": vouchers,
        "verify_before_revoke": verify_before,
        "material_before_slot": material,
        "revoked": revoked,
        "sign_error": sign_error,
        "registered_slot_count": slot_rows,
        "holder_receipt": holder,
        "calendar": suggestions.get_calendar(),
    }


def run_all_scenarios(coupons: CouponService, suggestions: SuggestionService) -> dict[str, Any]:
    """Run every acceptance scenario on isolated data."""
    suggestion_module = suggestions

    def fresh() -> None:
        suggestion_module.reset_data()
        coupons.reset_data()

    fresh()
    same_group = scenario_same_group_three(coupons, suggestions)
    fresh()
    duplicate = scenario_duplicate_person(coupons, suggestions)
    fresh()
    resend = scenario_delivery_failure_resend(coupons, suggestions)
    fresh()
    revoked = scenario_revoked_purpose(coupons, suggestions)
    # Leave the same-group walk-through persisted so the web/CLI caller can
    # immediately inspect its calendar and holder receipts by voucher.
    fresh()
    live = scenario_same_group_three(coupons, suggestions, tag="live")
    return {
        "service_mode": suggestions.get_museum_service()["service_mode"],
        "same_group_three": same_group,
        "duplicate_person": duplicate,
        "delivery_failure_resend": resend,
        "revoked_purpose": revoked,
        "live_same_group_three": live,
    }


def _leak_check(values: list[Any], *, banned: list[str]) -> list[str]:
    import json

    blob = json.dumps(values, ensure_ascii=False, sort_keys=True)
    return [term for term in banned if term in blob]
