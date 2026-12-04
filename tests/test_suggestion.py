from __future__ import annotations

import json
import unittest

from coupon_demo.service import CouponError, CouponService
from coupon_demo.suggestion import SuggestionService
from coupon_demo.suggestion_scenario import (
    run_all_scenarios,
    scenario_delivery_failure_resend,
    scenario_duplicate_person,
    scenario_revoked_purpose,
    scenario_same_group_three,
)


class SuggestionServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.coupons = CouponService(":memory:")
        self.suggestions = SuggestionService(self.coupons)

    def tearDown(self) -> None:
        self.coupons.close()

    def _fresh(self) -> None:
        self.suggestions.reset_data()
        self.coupons.reset_data()

    def test_selected_service_is_combined_and_cannot_be_group_split(self) -> None:
        info = self.suggestions.get_museum_service()
        self.assertEqual(info["service_mode"], "combined")
        with self.assertRaises(CouponError):
            self.suggestions.create_event(title="按组收件", service_mode="per_group")

    def test_three_real_redeemers_form_one_material_and_slot(self) -> None:
        result = scenario_same_group_three(self.coupons, self.suggestions)
        self.assertEqual(result["identity_leaks"], [])
        self.assertEqual(result["material"]["protected_count"], 3)
        self.assertEqual(result["slot"]["status"], "registered")
        self.assertEqual(result["holder_receipt"]["protected"], True)
        # Aggregate only; no group or single-ticket split is exposed.
        self.assertEqual(
            set(result["material"]["option_summary"].keys()), {"MERGE", "SPLIT"}
        )
        state = self.suggestions.get_state()
        blob = json.dumps(state, ensure_ascii=False)
        for term in ("guest-a", "G-001", "short_no", "甲组", "乙组"):
            self.assertNotIn(term, blob)
        self.assertEqual(state["rights_consumed"], 3)

    def test_duplicate_person_only_counts_once(self) -> None:
        result = scenario_duplicate_person(self.coupons, self.suggestions)
        self.assertEqual(result["vouchers_minted"], 2)
        self.assertEqual(result["rights_rows_after_three_redemptions"], 2)
        self.assertEqual(result["duplicate_reason"], "same_person")
        self.assertEqual(result["same_redemption_reason"], "same_redemption")
        self.assertIsNone(result["rights"][2]["voucher"])

    def test_rights_desk_refuses_unredeemed_or_unclaimed(self) -> None:
        event = self.suggestions.create_event(
            event_id="EVT-X", title="未兑现不可发权", min_protected=3
        )
        # Print and deliver but do not claim/redeem.
        self.coupons.register_material(lot_id="LOT-X", quantity=5)
        source = self.coupons.install_independent_source(
            "printer-x", source_id="SRC-X", seed="unredeemed-seed", freeze_old_state=False
        )
        printed = self.coupons.print_packet(
            stack_id="STACK-X",
            source_id=source["source_id"],
            material_lot_id="LOT-X",
            count=1,
            ticket_nos=["X-1"],
            seal_id="SEAL-X",
        )
        self.coupons.deliver_to_counter("STACK-X", counter_id="C-X")
        # A fabricated redemption id cannot mint a right.
        with self.assertRaises(CouponError):
            self.suggestions.issue_right(
                event["event_id"], "RED-fabricated", person_ref="someone"
            )
        self.assertIsNotNone(printed)

    def test_resend_after_delivery_failure_does_not_add_a_slot(self) -> None:
        result = scenario_delivery_failure_resend(self.coupons, self.suggestions)
        self.assertEqual(result["suggestion_rows"], 3)
        self.assertEqual(result["registered_slot_count"], 1)
        self.assertEqual(
            result["slot"]["slot_id"], result["slot_again"]["slot_id"]
        )
        self.assertEqual(
            result["submissions"]["third_failed"]["delivery_status"], "failed"
        )
        # The holder can see the failed-receipt pending task, then its resolution.
        kinds_before = {
            t["kind"] for t in result["holder_before_resend"]["pending_tasks"]
        }
        self.assertIn("receipt_delivery_failed", kinds_before)
        kinds_after = {
            t["kind"] for t in result["holder_after_resend"]["pending_tasks"]
        }
        self.assertNotIn("receipt_delivery_failed", kinds_after)
        self.assertEqual(
            result["holder_after_resend"]["delivery_status"], "delivered"
        )
        self.assertEqual(result["holder_final"]["protected"], True)

    def test_revoked_purpose_blocks_slot_even_if_rights_still_valid(self) -> None:
        result = scenario_revoked_purpose(self.coupons, self.suggestions)
        self.assertTrue(result["verify_before_revoke"]["consumed"])
        self.assertEqual(result["sign_error"], "eligibility_blocked")
        self.assertEqual(result["registered_slot_count"], 0)
        self.assertEqual(result["revoked"]["status"], "revoked")
        tasks = {t["kind"] for t in result["holder_receipt"]["pending_tasks"]}
        self.assertIn("agenda_purpose_revoked", tasks)
        self.assertEqual(result["calendar"]["slots"], [])

    def test_single_registered_slot_per_day_is_enforced(self) -> None:
        first = scenario_same_group_three(self.coupons, self.suggestions)
        # A resend of the *same* material on a new day is idempotent (returns
        # the already-registered slot rather than creating another).
        same = self.suggestions.sign_agenda_slot(
            first["material"]["material_id"],
            slot_date="2026-12-06",
            slot_time="17:00",
        )
        self.assertEqual(same["slot_id"], first["slot"]["slot_id"])

        # A second protected material cannot take the day's only slot (the
        # first scenario already registered 2026-12-05).
        second = scenario_same_group_three(
            self.coupons, self.suggestions, tag="two", sign_slot=False
        )
        with self.assertRaises(CouponError):
            self.suggestions.sign_agenda_slot(
                second["material"]["material_id"],
                slot_date="2026-12-05",
                slot_time="17:00",
            )
        slots = [
            s for s in self.suggestions.get_calendar()["slots"]
            if s["slot_date"] == "2026-12-05"
        ]
        self.assertEqual(len(slots), 1)
        self.assertEqual(slots[0]["material_id"], first["material"]["material_id"])

    def test_notice_version_must_be_current(self) -> None:
        result = scenario_same_group_three(self.coupons, self.suggestions)
        event_id = result["event"]["event_id"]
        period1 = self.suggestions.update_topic_notice(
            event_id, "本期议题：改为新建议题"
        )
        holder1 = self.suggestions.get_holder_receipt(result["vouchers"][0])
        self.assertFalse(holder1["notice_current"])
        # Only a fresh suggestion under the new notice counts.  The rights desk
        # cannot re-mint the already-consumed voucher; the chair desk must not
        # reuse the stale aggregate, so a new event is opened for period 2 and
        # the old material's lawful purpose is withdrawn.
        self.suggestions.revoke_agenda_purpose(
            result["material"]["material_id"], reason="改为新议题"
        )
        holder = self.suggestions.get_holder_receipt(result["vouchers"][0])
        kinds = {t["kind"] for t in holder["pending_tasks"]}
        self.assertIn("agenda_purpose_revoked", kinds)
        self.assertNotEqual(period1["notice_version"], result["event"]["notice_version"])

    def test_run_all_scenarios(self) -> None:
        result = run_all_scenarios(self.coupons, self.suggestions)
        self.assertEqual(result["service_mode"], "combined")
        self.assertEqual(result["same_group_three"]["identity_leaks"], [])
        self.assertEqual(result["duplicate_person"]["vouchers_minted"], 2)


if __name__ == "__main__":
    unittest.main()
