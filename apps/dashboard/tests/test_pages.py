"""The dashboard's pages, against the real approval service (US-03 #183, US-35)."""

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx2
import pytest
from fastapi.testclient import TestClient

import dashboard.main as dashboard_main
from approval_service.staff import SEED_STAFF
from dashboard.config import Settings
from dashboard.main import create_app
from dashboard.security import HEADERS, SESSION_COOKIE, SIGN_IN_COOKIE
from dashboard.staff_api import ApiError, StaffApi

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)


def explanation(correlation_id, reason, evidence_ids=("RAP-3.3", "RAP-4.1")):
    return {
        "evidence": {
            "correlation_id": correlation_id,
            "plain_english_reason": reason,
            "evidence_ids": list(evidence_ids),
            "provider_model_version": "mock",
            "generated_at": "2027-01-15T09:00:00Z",
        },
        "source": "llm",
        "fallback_reason": None,
        "retrieved": list(evidence_ids),
        "corpus_sha256": "0" * 64,
    }


class TestSigningIn:
    def test_the_sign_in_page_sets_a_form_token_cookie(self, browser):
        page = browser.get("/sign-in")
        assert page.status_code == 200
        assert "<h1>Sign in</h1>" in page.text
        assert browser.client.cookies[SIGN_IN_COOKIE] == browser.token_in(page.text)
        cookie = page.headers["set-cookie"].lower()
        assert "httponly" in cookie
        assert "samesite=strict" in cookie

    def test_signing_in_keeps_the_token_in_a_cookie_scripts_cannot_read(self, browser):
        response = browser.sign_in(MAKER)
        assert response.status_code == 303
        assert response.headers["location"] == "/approvals"
        cookies = response.headers.get_list("set-cookie")
        session = next(c for c in cookies if c.startswith(SESSION_COOKIE))
        assert "HttpOnly" in session
        assert "SameSite=strict" in session
        assert "Secure" not in session
        assert "Max-Age=28" in session  # about 8 hours, as long as the token
        assert any(c.startswith(f'{SIGN_IN_COOKIE}=""') for c in cookies)
        page = browser.get("/approvals")
        assert "Signed in as <strong>Morgan Hale</strong> (USRRAPP001)" in page.text

    def test_the_cookie_is_secure_by_default(self, make_app, open_browser):
        browser = open_browser(make_app(Settings(session_key="k" * 32)), https=True)
        response = browser.sign_in(ANALYST)
        session = next(
            c
            for c in response.headers.get_list("set-cookie")
            if c.startswith(SESSION_COOKIE)
        )
        assert "Secure" in session

    def test_a_wrong_password_is_refused_on_the_page(self, browser):
        response = browser.sign_in(MAKER, "not-the-password")
        assert response.status_code == 401
        assert "The staff ID or the password is wrong." in response.text
        assert 'value="USRRAPP001"' in response.text
        assert SESSION_COOKIE not in browser.client.cookies

    def test_empty_fields_are_explained(self, browser):
        page = browser.get("/sign-in")
        response = browser.client.post(
            "/sign-in",
            data={
                "staff_id": "",
                "password": "",
                "form_token": browser.token_in(page.text),
            },
        )
        assert response.status_code == 422
        assert "Enter your staff ID and password." in response.text

    def test_five_wrong_passwords_lock_the_account(self, browser):
        for _ in range(4):
            assert browser.sign_in(CHECKER, "wrong-password").status_code == 401
        locked = browser.sign_in(CHECKER, "wrong-password")
        assert locked.status_code == 429
        assert "Too many wrong passwords; try again in 15 minutes." in locked.text
        assert browser.sign_in(CHECKER).status_code == 429

    def test_a_sign_in_without_the_form_token_is_refused(self, browser):
        response = browser.sign_in(MAKER, token="not-the-token")
        assert response.status_code == 400
        assert "The sign-in form had expired." in response.text
        assert SESSION_COOKIE not in browser.client.cookies

    def test_a_signed_in_visitor_skips_the_sign_in_page(self, signed_in):
        response = signed_in(MAKER).get("/sign-in")
        assert response.status_code == 303
        assert response.headers["location"] == "/approvals"


class TestSignedOut:
    @pytest.mark.parametrize(
        "path", ["/", "/approvals", "/approvals/APR-000001", "/reports", "/settings"]
    )
    def test_pages_ask_for_a_sign_in(self, browser, path):
        response = browser.get(path)
        if path == "/":
            response = browser.get(response.headers["location"])
        assert response.status_code == 303
        assert response.headers["location"] == "/sign-in"

    def test_an_unknown_token_ends_the_session(self, browser):
        browser.client.cookies.set(SESSION_COOKIE, "st1.forged")
        response = browser.get("/approvals")
        assert response.status_code == 303
        assert response.headers["location"] == "/sign-in?ended=1"
        assert f'{SESSION_COOKIE}=""' in response.headers["set-cookie"]
        page = browser.get("/sign-in?ended=1")
        assert "Your session has ended. Please sign in again." in page.text

    def test_signing_out_revokes_the_token(self, signed_in):
        maker = signed_in(MAKER)
        token = maker.client.cookies[SESSION_COOKIE]
        response = maker.submit("/approvals", "/sign-out", {})
        assert response.status_code == 303
        assert response.headers["location"] == "/sign-in"
        assert SESSION_COOKIE not in maker.client.cookies
        maker.client.cookies.set(SESSION_COOKIE, token)
        assert maker.get("/approvals").headers["location"] == "/sign-in?ended=1"

    def test_signing_out_needs_the_form_token(self, signed_in):
        maker = signed_in(MAKER)
        response = maker.client.post("/sign-out", data={"form_token": "x"})
        assert response.status_code == 400
        assert "The form has expired; open the page again." in response.text
        assert maker.get("/approvals").status_code == 200


class TestQueue:
    def test_a_refund_waits_for_the_maker_first(self, desk, signed_in):
        approval_id, _ = desk.hold()
        maker = signed_in(MAKER).get("/approvals")
        assert 'aria-current="page">Waiting for you</a>' in maker.text
        assert f'href="/approvals/{approval_id}"' in maker.text
        assert "Waiting for an approval maker" in maker.text
        checker = signed_in(CHECKER).get("/approvals")
        assert "Nothing is waiting for you." in checker.text
        everything = signed_in(CHECKER).get("/approvals?view=open")
        assert f'href="/approvals/{approval_id}"' in everything.text

    def test_any_other_action_goes_straight_to_a_checker(self, desk, signed_in):
        approval_id, _ = desk.hold("update_address", ("HIGH_RISK",))
        assert approval_id in signed_in(CHECKER).get("/approvals").text
        assert approval_id not in signed_in(MAKER).get("/approvals").text

    def test_analysts_see_open_requests_and_have_no_queue_of_their_own(
        self, desk, signed_in
    ):
        approval_id, _ = desk.hold()
        page = signed_in(ANALYST).get("/approvals")
        assert 'aria-current="page">Open</a>' in page.text
        assert "view=mine" not in page.text
        assert approval_id in page.text
        assert "Open: 1 request</caption>" in page.text

    def test_a_lapsed_request_is_settled(self, desk, signed_in):
        approval_id, _ = desk.hold()
        desk.ahead = timedelta(minutes=61)
        analyst = signed_in(ANALYST)
        assert approval_id not in analyst.get("/approvals?view=open").text
        settled = analyst.get("/approvals?view=settled")
        assert approval_id in settled.text
        assert "Lapsed" in settled.text

    def test_an_unknown_view_falls_back_to_the_default(self, desk, signed_in):
        page = signed_in(MAKER).get("/approvals?view=everything")
        assert 'aria-current="page">Waiting for you</a>' in page.text


class TestRequestPage:
    def test_numbers_are_masked_for_everyone_but_administrators_and_auditors(
        self, desk, signed_in
    ):
        approval_id, _ = desk.hold()
        maker = signed_in(MAKER).get(f"/approvals/{approval_id}")
        assert maker.status_code == 200
        assert "ACC-****0123" in maker.text
        assert "TXN-******4567" in maker.text
        assert "ACC-00000123" not in maker.text
        assert "only administrators and auditors see them in full" in maker.text
        for who in (ADMIN, AUDITOR):
            full = signed_in(who).get(f"/approvals/{approval_id}")
            assert "ACC-00000123" in full.text
            assert "TXN-0000004567" in full.text
            assert "see them in full" not in full.text

    def test_the_page_says_what_was_asked_and_why_it_was_held(self, desk, signed_in):
        approval_id, _ = desk.hold()
        page = signed_in(MAKER).get(f"/approvals/{approval_id}")
        assert f"<h1>{approval_id}: issue a refund for CUS-000123</h1>" in page.text
        assert '<dd>750.00 <span class="hint">from the bank&#39;s records</span>' in (
            page.text
        )
        assert "Refunds above 200.00 USD need a person&#39;s approval." in page.text
        assert "The refund is above the agent&#39;s limit" in page.text
        assert "Nobody has decided it yet." in page.text
        assert "No risk score was recorded with this request." in page.text

    def test_without_an_explanation_the_policy_gives_the_sections(
        self, desk, signed_in
    ):
        approval_id, _ = desk.hold()
        page = signed_in(MAKER).get(f"/approvals/{approval_id}")
        assert "No explanation has been recorded yet" in page.text
        assert "<summary>RAP-3.3 " in page.text
        assert "<summary>RAP-4.1 " in page.text
        assert page.text.index("RAP-3.3") < page.text.index("RAP-4.1")

    def test_the_explanation_is_shown_and_masked(self, desk, audit, signed_in):
        approval_id, correlation_id = desk.hold()
        reason = "The refund of 750.00 on ACC-00000123 is above the limit (RAP-3.3)."
        audit.add(
            1,
            correlation_id,
            "explanation_generated",
            explanation(correlation_id, reason, ("RAP-3.3",)),
            actor="rag-service",
        )
        maker = signed_in(MAKER).get(f"/approvals/{approval_id}")
        assert "is above the limit (RAP-3.3)." in maker.text
        assert "ACC-****0123" in maker.text
        assert "ACC-00000123" not in maker.text
        assert "checked against them" in maker.text
        assert "<summary>RAP-3.3 " in maker.text
        assert "<summary>RAP-4.1 " not in maker.text
        admin = signed_in(ADMIN).get(f"/approvals/{approval_id}")
        assert "on ACC-00000123 is above" in admin.text

    def test_an_unreadable_audit_trail_still_shows_the_request(
        self, desk, make_app, open_browser, failing_audit
    ):
        approval_id, _ = desk.hold()
        browser = open_browser(make_app(audit=failing_audit))
        browser.sign_in(MAKER)
        page = browser.get(f"/approvals/{approval_id}")
        assert page.status_code == 200
        assert "could not be read from the audit trail just now" in page.text
        assert "<summary>RAP-3.3 " in page.text

    def test_an_unknown_request_is_not_found(self, signed_in):
        maker = signed_in(MAKER)
        assert maker.get("/approvals/APR-999999").status_code == 404
        missing = maker.get("/approvals/not-an-id")
        assert missing.status_code == 404
        assert "<h1>Page not found</h1>" in missing.text


class TestDeciding:
    def test_a_refund_passes_from_the_maker_to_the_checker(self, desk, signed_in):
        approval_id, _ = desk.hold()
        page = f"/approvals/{approval_id}"
        maker = signed_in(MAKER)
        assert "Pass this refund on, or decline it?" in maker.get(page).text
        response = maker.submit(
            page,
            f"{page}/review",
            {"decision": "proceed", "comment": "Order confirmed as lost."},
        )
        assert response.status_code == 303
        assert response.headers["location"] == f"{page}?done=review"
        after = maker.get(response.headers["location"])
        assert "Your review was recorded." in after.text
        assert "Waiting for an approval checker" in after.text
        assert "Passed on for approval" in after.text
        assert "Record my review" not in after.text

        checker = signed_in(CHECKER)
        assert approval_id in checker.get("/approvals").text
        response = checker.submit(
            page, f"{page}/decision", {"decision": "approve", "comment": "Agreed."}
        )
        assert response.headers["location"] == f"{page}?done=decision"
        decided = checker.get(response.headers["location"])
        assert "Your decision was recorded." in decided.text
        assert "<strong>Approved</strong>" in decided.text
        assert "The gateway is settling it" in decided.text

        desk.close(approval_id, "executed", ["APPROVED_BY_HUMAN"])
        settled = checker.get(page)
        assert "Outcome: <strong>Sent to the bank</strong>" in settled.text
        assert "(approved by staff)" in settled.text
        assert "The gateway is settling it" not in settled.text

    def test_the_makers_decline_ends_the_request(self, desk, signed_in):
        approval_id, _ = desk.hold()
        page = f"/approvals/{approval_id}"
        maker = signed_in(MAKER)
        maker.submit(
            page, f"{page}/review", {"decision": "decline", "comment": "Duplicate."}
        )
        after = maker.get(page)
        assert "<strong>Rejected</strong>" in after.text
        assert "<strong>Declined</strong>" in after.text
        assert approval_id not in signed_in(CHECKER).get("/approvals").text

    def test_a_checker_approves_any_other_action_alone(self, desk, signed_in):
        approval_id, _ = desk.hold("update_address", ("HIGH_RISK",))
        page = f"/approvals/{approval_id}"
        checker = signed_in(CHECKER)
        assert "Approve or reject?" in checker.get(page).text
        checker.submit(
            page, f"{page}/decision", {"decision": "reject", "comment": "Unusual."}
        )
        assert "<strong>Rejected</strong>" in checker.get(page).text

    def test_a_short_reason_is_explained_and_the_form_kept(self, desk, signed_in):
        approval_id, _ = desk.hold()
        page = f"/approvals/{approval_id}"
        response = signed_in(MAKER).submit(
            page, f"{page}/review", {"decision": "proceed", "comment": "ok"}
        )
        assert response.status_code == 422
        assert (
            "Choose a decision and write a reason of 3 to 500 characters."
            in response.text
        )
        assert 'value="proceed" required checked' in response.text
        assert ">ok</textarea>" in response.text

    def test_the_maker_cannot_decide(self, desk, signed_in):
        approval_id, _ = desk.hold()
        page = f"/approvals/{approval_id}"
        maker = signed_in(MAKER)
        response = maker.submit(
            page, f"{page}/decision", {"decision": "approve", "comment": "Fine."}
        )
        assert response.status_code == 403
        assert 'role="alert"' in response.text
        assert "Waiting for an approval maker" in maker.get(page).text

    def test_a_second_review_is_refused(self, desk, signed_in):
        approval_id, _ = desk.hold()
        page = f"/approvals/{approval_id}"
        maker = signed_in(MAKER)
        form = maker.get(page)
        maker.client.post(
            f"{page}/review",
            data={
                "decision": "proceed",
                "comment": "First.",
                "form_token": maker.token_in(form.text),
            },
        )
        again = maker.client.post(
            f"{page}/review",
            data={
                "decision": "decline",
                "comment": "Second.",
                "form_token": maker.token_in(form.text),
            },
        )
        assert again.status_code == 409
        assert f"{approval_id} is waiting for an approval checker." in again.text

    def test_a_lapsed_request_cannot_be_decided(self, desk, signed_in):
        approval_id, _ = desk.hold()
        page = f"/approvals/{approval_id}"
        maker = signed_in(MAKER)
        form = maker.get(page)
        desk.ahead = timedelta(minutes=61)
        response = maker.client.post(
            f"{page}/review",
            data={
                "decision": "proceed",
                "comment": "Too late.",
                "form_token": maker.token_in(form.text),
            },
        )
        assert response.status_code == 409
        assert "lapsed before anyone decided it" in response.text
        assert "Nobody decided it before it lapsed." in response.text

    def test_a_form_without_the_token_is_refused(self, desk, signed_in):
        approval_id, _ = desk.hold()
        maker = signed_in(MAKER)
        response = maker.client.post(
            f"/approvals/{approval_id}/review",
            data={"decision": "proceed", "comment": "Looks fine."},
        )
        assert response.status_code == 400
        assert "The form has expired; open the page again." in response.text
        page = maker.get(f"/approvals/{approval_id}")
        assert "Nobody has decided it yet." in page.text

    def test_another_members_form_token_is_refused(self, desk, signed_in):
        approval_id, _ = desk.hold()
        page = f"/approvals/{approval_id}"
        analyst = signed_in(ANALYST)
        stolen = analyst.token_in(analyst.get(page).text)
        response = signed_in(MAKER).client.post(
            f"{page}/review",
            data={"decision": "proceed", "comment": "Forged.", "form_token": stolen},
        )
        assert response.status_code == 400

    def test_whoever_reviewed_a_refund_cannot_also_approve_it(self, desk, signed_in):
        admin = signed_in(ADMIN)
        admin.submit(
            "/admin/staff",
            "/admin/staff",
            {
                "staff_id": "USRRAPP003",
                "display_name": "Sam Ortiz",
                "roles": ["approval_maker", "approval_checker"],
                "password": "both-roles-password",
            },
        )
        both = admin.another()
        assert both.sign_in("USRRAPP003", "both-roles-password").status_code == 303
        approval_id, _ = desk.hold()
        page = f"/approvals/{approval_id}"
        both.submit(
            page, f"{page}/review", {"decision": "proceed", "comment": "Checked."}
        )
        after = both.get(page)
        assert "another approval checker must decide it" in after.text
        assert "Record my decision" not in after.text
        assert approval_id not in both.get("/approvals").text
        assert "Record my decision" in signed_in(CHECKER).get(page).text


class TestRiskScore:
    def test_a_held_score_is_explained(self, desk, signed_in):
        risk = {
            "correlation_id": None,
            "model_version": "1.0.0",
            "feature_schema_version": "1.0.0",
            "risk_score": 0.62,
            "risk_band": "medium",
            "thresholds": {"review_threshold": 0.5, "block_threshold": 0.8},
            "top_features": ["amount_vs_history"],
            "assessed_at": "2027-01-15T09:00:00Z",
        }
        approval_id, _ = desk.hold("update_address", ("HIGH_RISK",), risk=risk)
        page = signed_in(CHECKER).get(f"/approvals/{approval_id}")
        assert "Risk score <strong>0.62</strong> (medium" in page.text
        assert "held from 0.50, blocked from 0.80" in page.text
        assert "raised most by amount vs history" in page.text


class TestReports:
    def test_analysts_download_the_csv(self, desk, signed_in):
        desk.hold()
        analyst = signed_in(ANALYST)
        assert "Download the CSV" in analyst.get("/reports").text
        response = analyst.get("/reports/approvals.csv")
        assert response.status_code == 200
        assert response.headers["content-type"] == "text/csv; charset=utf-8"
        assert "attachment" in response.headers["content-disposition"]
        assert ".csv" in response.headers["content-disposition"]
        assert "APR-000001" in response.text
        assert "ACC-****0123" in response.text
        assert "ACC-00000123" not in response.text

    def test_the_filters_reach_the_approval_service(self, desk, signed_in):
        first, _ = desk.hold()
        second, _ = desk.hold("update_address", ("HIGH_RISK",))
        analyst = signed_in(ANALYST)
        refunds = analyst.get(
            "/reports/approvals.csv?kind=refund&status=pending_review"
        )
        assert first in refunds.text
        assert second not in refunds.text
        none = analyst.get("/reports/approvals.csv?status=approved")
        assert first not in none.text

    @pytest.mark.parametrize("staff_id", [ADMIN, AUDITOR])
    def test_administrators_and_auditors_see_the_numbers_in_full(
        self, desk, signed_in, staff_id
    ):
        desk.hold()
        browser = signed_in(staff_id)
        assert "last four digits" not in browser.get("/reports").text
        response = browser.get("/reports/approvals.csv")
        assert "ACC-00000123" in response.text

    def test_bad_days_are_explained_and_the_form_kept(self, signed_in):
        response = signed_in(ANALYST).get(
            "/reports/approvals.csv"
            "?status=approved&kind=refund&created_from=2027-02-01&created_to=2027-01-01"
        )
        assert response.status_code == 422
        assert "Enter the days as YYYY-MM-DD" in response.text
        assert 'value="approved" checked' in response.text
        assert 'value="refund" selected' in response.text
        assert 'value="2027-02-01"' in response.text

    @pytest.mark.parametrize("staff_id", [MAKER, CHECKER])
    def test_approvers_have_no_reports(self, signed_in, staff_id):
        browser = signed_in(staff_id)
        assert 'href="/reports"' not in browser.get("/approvals").text
        for path in ("/reports", "/reports/approvals.csv"):
            response = browser.get(path)
            assert response.status_code == 403
            assert "<h1>Not for your role</h1>" in response.text


class TestLapseTime:
    def test_everyone_reads_it_and_only_administrators_change_it(self, signed_in):
        maker = signed_in(MAKER)
        page = maker.get("/settings")
        assert '<p class="big">60 minutes</p>' in page.text
        assert "The service's default" in page.text
        assert "Save the lapse time" not in page.text
        refused = maker.client.post(
            "/settings",
            data={"lapse_minutes": "5", "form_token": maker.token_in(page.text)},
        )
        assert refused.status_code == 403

        admin = signed_in(ADMIN)
        response = admin.submit("/settings", "/settings", {"lapse_minutes": "90"})
        assert response.headers["location"] == "/settings?done=lapse"
        saved = admin.get(response.headers["location"])
        assert "The lapse time was saved." in saved.text
        assert '<p class="big">90 minutes</p>' in saved.text
        assert "Set by USRASA001 on" in saved.text
        assert '<p class="big">90 minutes</p>' in maker.get("/settings").text

    @pytest.mark.parametrize("minutes", ["0", "1441", "ninety", ""])
    def test_a_bad_lapse_time_is_explained(self, signed_in, minutes):
        response = signed_in(ADMIN).submit(
            "/settings", "/settings", {"lapse_minutes": minutes}
        )
        assert response.status_code == 422
        assert "Enter the lapse time as a whole number of minutes" in response.text
        assert '<p class="big">60 minutes</p>' in response.text


class TestStaff:
    def test_an_administrator_adds_a_member_who_can_then_sign_in(self, signed_in):
        admin = signed_in(ADMIN)
        response = admin.submit(
            "/admin/staff",
            "/admin/staff",
            {
                "staff_id": "usrrav002",
                "display_name": "Avery Lane",
                "roles": ["analyst"],
                "password": "first-password-1",
            },
        )
        assert response.headers["location"] == "/admin/staff?done=created"
        listed = admin.get(response.headers["location"])
        assert "The member of staff was created." in listed.text
        assert "<td>USRRAV002</td>" in listed.text
        new = admin.another()
        assert new.sign_in("USRRAV002", "first-password-1").status_code == 303
        assert "Signed in as <strong>Avery Lane</strong>" in new.get("/approvals").text

    def test_a_refused_member_keeps_the_form(self, signed_in):
        response = signed_in(ADMIN).submit(
            "/admin/staff",
            "/admin/staff",
            {
                "staff_id": "USRRAPP001",
                "display_name": "Someone Else",
                "roles": ["approval_maker"],
                "password": "first-password-1",
            },
        )
        assert response.status_code == 409
        assert "There is already a member of staff USRRAPP001." in response.text
        assert 'value="Someone Else"' in response.text

    def test_a_short_password_is_explained(self, signed_in):
        response = signed_in(ADMIN).submit(
            "/admin/staff",
            "/admin/staff",
            {
                "staff_id": "USRRAV003",
                "display_name": "Avery Lane",
                "roles": ["analyst"],
                "password": "short",
            },
        )
        assert response.status_code == 422
        assert "a first password of 12 to 200 characters" in response.text
        assert 'value="analyst" checked' in response.text

    def test_a_role_change_applies_on_the_next_click(self, signed_in):
        analyst = signed_in(ANALYST)
        assert analyst.get("/reports").status_code == 200
        admin = signed_in(ADMIN)
        response = admin.submit(
            "/admin/staff",
            f"/admin/staff/{ANALYST}",
            {"change": "roles", "roles": ["approval_checker"]},
        )
        assert response.headers["location"] == "/admin/staff?done=changed"
        assert "The change was saved." in admin.get(response.headers["location"]).text
        assert analyst.get("/reports").status_code == 403
        assert "approval checker" in analyst.get("/approvals").text

    def test_disabling_signs_the_member_out(self, signed_in):
        maker = signed_in(MAKER)
        signed_in(ADMIN).submit(
            "/admin/staff", f"/admin/staff/{MAKER}", {"change": "disable"}
        )
        assert maker.get("/approvals").headers["location"] == "/sign-in?ended=1"
        refused = maker.sign_in(MAKER)
        assert refused.status_code == 403
        assert "This account is disabled; ask an administrator." in refused.text
        page = signed_in(ADMIN).get("/admin/staff")
        assert "Disabled" in page.text
        signed_in(ADMIN).submit(
            "/admin/staff", f"/admin/staff/{MAKER}", {"change": "enable"}
        )
        assert maker.sign_in(MAKER).status_code == 303

    def test_administrators_have_no_forms_for_their_own_account(self, signed_in):
        page = signed_in(ADMIN).get("/admin/staff")
        assert f'action="/admin/staff/{ADMIN}"' not in page.text
        assert f'action="/admin/staff/{MAKER}"' in page.text
        assert "Your own account; another administrator can change it." in page.text

    def test_a_change_must_say_what_it_changes(self, signed_in):
        response = signed_in(ADMIN).submit(
            "/admin/staff", f"/admin/staff/{MAKER}", {"change": "delete"}
        )
        assert response.status_code == 400

    def test_an_unknown_member_is_not_found(self, signed_in):
        admin = signed_in(ADMIN)
        assert (
            admin.submit(
                "/admin/staff", "/admin/staff/USRZZ999", {"change": "disable"}
            ).status_code
            == 404
        )
        assert (
            admin.submit(
                "/admin/staff", "/admin/staff/not-staff", {"change": "disable"}
            ).status_code
            == 404
        )

    def test_the_change_log_lists_every_change(self, signed_in):
        admin = signed_in(ADMIN)
        assert "Nobody has changed anything yet." in admin.get("/admin/changes").text
        admin.submit("/settings", "/settings", {"lapse_minutes": "30"})
        admin.submit("/admin/staff", f"/admin/staff/{MAKER}", {"change": "disable"})
        page = admin.get("/admin/changes")
        assert "2 changes</caption>" in page.text
        assert page.text.index("Disabled the account of USRRAPP001.") < page.text.index(
            "Changed the lapse time from 60 to 30 minutes."
        )

    @pytest.mark.parametrize("staff_id", [MAKER, CHECKER, ANALYST])
    def test_only_administrators_manage_staff(self, signed_in, staff_id):
        browser = signed_in(staff_id)
        assert 'href="/admin/staff"' not in browser.get("/approvals").text
        for path in ("/admin/staff", "/admin/changes", "/admin/audit"):
            assert browser.get(path).status_code == 403
        page = browser.get("/approvals")
        response = browser.client.post(
            "/admin/staff",
            data={
                "staff_id": "USRRAV009",
                "display_name": "Nobody",
                "roles": ["administrator"],
                "password": "first-password-1",
                "form_token": browser.token_in(page.text),
            },
        )
        assert response.status_code == 403


class TestAuditor:
    """US-35: the auditor reads every record in full and sets the lapse time, but
    decides nothing and changes no one's account."""

    def test_the_menu_has_every_page_and_no_queue_of_their_own(self, desk, signed_in):
        approval_id, _ = desk.hold()
        page = signed_in(AUDITOR).get("/approvals")
        for path in (
            "/reports",
            "/settings",
            "/admin/staff",
            "/admin/changes",
            "/admin/audit",
        ):
            assert f'href="{path}"' in page.text
        assert 'aria-current="page">Open</a>' in page.text
        assert "view=mine" not in page.text
        assert approval_id in page.text
        assert "auditor</p>" in page.text

    def test_every_record_page_opens(self, audit, signed_in):
        correlation_id = str(uuid.uuid4())
        audit.add(1, correlation_id, "action_received", {"request": {"tool": "x"}})
        auditor = signed_in(AUDITOR)
        for path in (
            "/reports",
            "/admin/staff",
            "/admin/changes",
            "/admin/audit",
            f"/admin/audit?correlation_id={correlation_id}",
        ):
            assert auditor.get(path).status_code == 200, path
        assert "EVT-000001" in auditor.get("/admin/audit").text

    def test_the_staff_list_is_read_only(self, signed_in):
        page = signed_in(AUDITOR).get("/admin/staff")
        assert page.status_code == 200
        assert "5 members of staff</caption>" in page.text
        assert "Only an administrator can make these changes." in page.text
        assert "Skyler Grant" in page.text
        assert "<form" not in page.text.split("</header>", 1)[1]
        assert "Add a member of staff" not in page.text

    def test_changes_to_staff_are_refused_and_nothing_changes(self, signed_in):
        auditor = signed_in(AUDITOR)
        admin = signed_in(ADMIN)
        before = admin.get("/admin/staff").text
        page = auditor.get("/admin/staff")
        token = auditor.token_in(page.text)
        attempts = [
            (
                "/admin/staff",
                {
                    "staff_id": "USRRAV009",
                    "display_name": "Nobody",
                    "roles": ["administrator"],
                    "password": "first-password-1",
                },
            ),
            (f"/admin/staff/{MAKER}", {"change": "roles", "roles": ["analyst"]}),
            (f"/admin/staff/{MAKER}", {"change": "disable"}),
            (
                f"/admin/staff/{AUDITOR}",
                {"change": "roles", "roles": ["administrator"]},
            ),
        ]
        for path, data in attempts:
            response = auditor.client.post(path, data=data | {"form_token": token})
            assert response.status_code == 403, path
            assert "<h1>Not for your role</h1>" in response.text
        assert admin.get("/admin/staff").text == before
        assert "Nobody has changed anything yet." in admin.get("/admin/changes").text

    def test_held_actions_cannot_be_decided(self, desk, signed_in):
        refund, _ = desk.hold()
        other, _ = desk.hold("update_address", ("HIGH_RISK",))
        auditor = signed_in(AUDITOR)
        for approval_id, step, decision, status in (
            (refund, "review", "proceed", "Waiting for an approval maker"),
            (other, "decision", "approve", "Waiting for an approval checker"),
        ):
            page = f"/approvals/{approval_id}"
            assert f'action="{page}/' not in auditor.get(page).text
            response = auditor.submit(
                page, f"{page}/{step}", {"decision": decision, "comment": "Looks fine."}
            )
            assert response.status_code == 403
            assert 'role="alert"' in response.text
            assert status in auditor.get(page).text

    def test_the_auditor_changes_the_lapse_time_and_the_log_names_them(self, signed_in):
        auditor = signed_in(AUDITOR)
        response = auditor.submit("/settings", "/settings", {"lapse_minutes": "15"})
        assert response.headers["location"] == "/settings?done=lapse"
        saved = auditor.get(response.headers["location"])
        assert '<p class="big">15 minutes</p>' in saved.text
        assert "Set by USRAUDIT001 on" in saved.text
        assert '<p class="big">15 minutes</p>' in signed_in(MAKER).get("/settings").text
        log = signed_in(ADMIN).get("/admin/changes").text
        assert "<td>USRAUDIT001</td>" in log
        assert "Changed the lapse time from 60 to 15 minutes." in log


class TestAuditTrail:
    def test_events_are_shown_newest_first(self, audit, signed_in):
        correlation_id = str(uuid.uuid4())
        audit.add(1, correlation_id, "action_received")
        audit.add(2, correlation_id, "decision_made", decision="HUMAN_REVIEW")
        audit.add(3, correlation_id, "approval_requested", {"approval_id": "APR-1"})
        page = signed_in(ADMIN).get("/admin/audit")
        assert page.status_code == 200
        assert "3 events</caption>" in page.text
        assert page.text.index("EVT-000003") < page.text.index("EVT-000001")
        assert "Held for approval" in page.text
        assert "HUMAN_REVIEW" in page.text
        assert "&#34;approval_id&#34;: &#34;APR-1&#34;" in page.text
        assert "15 Jan 2027, 09:00 UTC" in page.text

    def test_the_filters_narrow_the_events(self, audit, signed_in):
        first, second = str(uuid.uuid4()), str(uuid.uuid4())
        audit.add(1, first, "action_received")
        audit.add(2, second, "action_received")
        audit.add(3, second, "decision_made", decision="ALLOW")
        admin = signed_in(ADMIN)
        one = admin.get(f"/admin/audit?correlation_id={second.upper()}")
        assert f"2 events of {second}</caption>" in one.text
        assert "EVT-000001" not in one.text
        decisions = admin.get("/admin/audit?event_type=decision_made")
        assert "1 event</caption>" in decisions.text
        assert '<option value="decision_made" selected>' in decisions.text
        unknown = admin.get("/admin/audit?event_type=deleted")
        assert "3 events</caption>" in unknown.text

    def test_older_events_are_a_page_away(self, audit, signed_in):
        correlation_id = str(uuid.uuid4())
        for position in range(1, 61):
            audit.add(position, correlation_id, "action_received")
        admin = signed_in(ADMIN)
        page = admin.get("/admin/audit")
        assert "50 events</caption>" in page.text
        assert "EVT-000060" in page.text
        assert "EVT-000010" not in page.text
        assert "before=11" in page.text
        older = admin.get("/admin/audit?correlation_id=&event_type=&before=11")
        assert "10 events</caption>" in older.text
        assert "EVT-000010" in older.text
        assert "Older events" not in older.text

    def test_no_events_match(self, signed_in):
        assert "No events match." in signed_in(ADMIN).get("/admin/audit").text

    def test_a_bad_position_is_refused(self, signed_in):
        response = signed_in(ADMIN).get("/admin/audit?before=latest")
        assert response.status_code == 400
        assert "Part of the address is not valid." in response.text

    def test_without_a_reader_the_page_says_how_to_connect_one(
        self, make_app, open_browser
    ):
        browser = open_browser(make_app(audit=None))
        browser.sign_in(ADMIN)
        page = browser.get("/admin/audit")
        assert page.status_code == 503
        assert "set AUDIT_READER_DATABASE_URL" in page.text

    def test_an_unreadable_trail_is_reported(
        self, make_app, open_browser, failing_audit
    ):
        browser = open_browser(make_app(audit=failing_audit))
        browser.sign_in(ADMIN)
        page = browser.get("/admin/audit")
        assert page.status_code == 503
        assert "The audit trail could not be read." in page.text


class TestService:
    def test_every_response_carries_the_security_headers(self, browser, signed_in):
        responses = [
            browser.get("/sign-in"),
            browser.get("/approvals"),
            browser.get("/static/style.css"),
            browser.get("/nowhere"),
            signed_in(ADMIN).get("/admin/staff"),
            browser.get("/healthz"),
        ]
        for response in responses:
            for name, value in HEADERS.items():
                assert response.headers[name] == value
        assert "script-src" not in HEADERS["Content-Security-Policy"]
        assert "default-src 'none'" in HEADERS["Content-Security-Policy"]

    def test_the_style_sheet_is_served(self, browser):
        response = browser.get("/static/style.css")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/css")

    def test_an_unknown_page_is_not_found(self, browser):
        response = browser.get("/nowhere")
        assert response.status_code == 404
        assert "<h1>Page not found</h1>" in response.text

    def test_a_large_form_is_refused(self, signed_in):
        maker = signed_in(MAKER)
        response = maker.client.post(
            "/sign-out", data={"form_token": "x", "padding": "a" * 20_000}
        )
        assert response.status_code == 400
        assert "The form is too large." in response.text

    def test_health_and_readiness(self, browser):
        assert browser.get("/healthz").json() == {"status": "ok"}
        ready = browser.get("/readyz")
        assert ready.status_code == 200
        assert ready.json() == {
            "status": "ready",
            "approvals": "ready",
            "audit": "ready",
        }

    def test_readiness_reports_the_audit_trail_without_needing_it(
        self, make_app, failing_audit
    ):
        failing = TestClient(make_app(audit=failing_audit)).get("/readyz")
        assert failing.status_code == 200
        assert failing.json()["audit"] == "unavailable"
        missing = TestClient(make_app(audit=None)).get("/readyz")
        assert missing.json()["audit"] == "not_configured"

    def test_without_the_approval_service_nothing_is_shown(
        self, settings, audit, open_browser
    ):
        app = create_app(
            settings,
            api=StaffApi("http://127.0.0.1:9", timeout_seconds=1.0),
            audit=audit,
        )
        browser = open_browser(app)
        ready = browser.get("/readyz")
        assert ready.status_code == 503
        assert ready.json()["approvals"] == "unavailable"
        browser.client.cookies.set(SESSION_COOKIE, "st1.anything")
        page = browser.get("/approvals")
        assert page.status_code == 503
        assert "The approval service is not available" in page.text
        panel = page.text.split('id="services-heading"')[1].split("</section>")[0]
        assert "<td>Approval service</td>" in panel
        assert "It could not be reached." in panel
        refused = browser.sign_in(MAKER)
        assert refused.status_code == 503


class TestRefusals:
    """Refusals from the approval service that no page handles itself."""

    @pytest.fixture
    def refusing(self, desk, make_app, open_browser):
        def build(status_code, code, message):
            class RefusingApi(StaffApi):
                def approvals(self, token, **_):
                    raise ApiError(status_code, code, message)

            app = make_app(api=RefusingApi("http://testserver", client=desk.client))
            browser = open_browser(app)
            browser.sign_in(ANALYST)
            return browser

        return build

    def test_a_member_without_roles_is_told_to_ask(self, signed_in):
        signed_in(ADMIN).submit(
            "/admin/staff", f"/admin/staff/{ANALYST}", {"change": "roles"}
        )
        page = signed_in(ANALYST).get("/approvals")
        assert page.status_code == 403
        assert "<h1>Not for your role</h1>" in page.text
        assert "no role yet" in page.text

    def test_a_token_that_stops_working_ends_the_session(self, refusing):
        response = refusing(401, "staff_token_expired", "the token expired").get(
            "/approvals"
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/sign-in?ended=1"

    def test_a_missing_request_is_not_found(self, refusing):
        response = refusing(404, "not_found", "gone").get("/approvals")
        assert response.status_code == 404
        assert "<h1>Page not found</h1>" in response.text

    def test_any_other_refusal_says_why(self, refusing):
        response = refusing(409, "conflict", "the queue is busy").get("/approvals")
        assert response.status_code == 409
        assert "<h1>Request refused</h1>" in response.text
        assert "The queue is busy." in response.text

    def test_without_an_audit_trail_requests_still_show_their_policy(
        self, desk, make_app, open_browser
    ):
        approval_id, _ = desk.hold()
        browser = open_browser(make_app(audit=None))
        browser.sign_in(MAKER)
        page = browser.get(f"/approvals/{approval_id}")
        assert page.status_code == 200
        assert "No explanation has been recorded yet" not in page.text
        assert "<summary>RAP-3.3 " in page.text

    def test_a_form_that_is_not_text_is_refused(self, signed_in):
        response = signed_in(MAKER).client.post(
            "/sign-out",
            content=b"form_token=\xff\xfe",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        assert response.status_code == 400
        assert "The form is not text." in response.text


class TestIncidents:
    """Open critical incidents at the top of every page, and each incident's own
    page (US-05.4, IRS-4.1, ADR-024)."""

    @pytest.mark.parametrize("staff_id", [MAKER, CHECKER, ANALYST, ADMIN, AUDITOR])
    def test_every_member_of_staff_sees_an_open_critical_incident_on_every_page(
        self, audit, signed_in, staff_id
    ):
        incident = audit.open_incident(1)
        browser = signed_in(staff_id)

        for path in ("/approvals", "/settings", "/incidents"):
            text = browser.get(path).text
            assert (
                '<section class="alarm" aria-label="Open critical incidents">' in text
            )
            assert "1 critical incident open." in text
            assert f'<a href="/incidents/{incident}">{incident}</a>' in text
            assert (
                "Vera (AGT-001) quarantined by USRASA001 with the kill switch" in text
            )

    def test_a_closed_or_less_serious_incident_raises_no_notification(
        self, audit, signed_in
    ):
        closed = audit.open_incident(1)
        audit.close_incident(2, closed)
        audit.open_incident(3, severity="high", kind="other_customer")

        text = signed_in(MAKER).get("/approvals").text

        assert 'class="alarm"' not in text

    def test_at_most_five_are_listed_and_the_rest_are_a_link_away(
        self, audit, signed_in
    ):
        for position in range(1, 8):
            audit.open_incident(position)

        text = signed_in(ANALYST).get("/approvals").text

        assert "7 critical incidents open." in text
        assert text.count('<li><a href="/incidents/INC-') == 5
        assert "INC-000007" in text and "INC-000002" not in text
        assert '<a href="/incidents">See all 7 open critical incidents</a>' in text

    def test_the_incident_page_tells_what_happened(self, audit, signed_in):
        correlation_id = str(uuid.uuid4())
        incident = audit.open_incident(1, correlation_id=correlation_id)

        page = signed_in(ANALYST).get(f"/incidents/{incident}")

        assert page.status_code == 200
        assert f"<h1>{incident}: Agent quarantined</h1>" in page.text
        assert "Critical severity, open." in page.text
        assert "15 Jan 2027, 09:00 UTC by USRASA001" in page.text
        assert correlation_id in page.text
        assert f'href="/admin/audit?correlation_id={correlation_id}"' not in page.text

    def test_records_roles_follow_each_action_into_the_audit_trail(
        self, audit, signed_in
    ):
        correlation_id = str(uuid.uuid4())
        incident = audit.open_incident(1, correlation_id=correlation_id)

        for staff_id in (ADMIN, AUDITOR):
            text = signed_in(staff_id).get(f"/incidents/{incident}").text
            assert f'href="/admin/audit?correlation_id={correlation_id}"' in text

    def test_a_closed_incident_says_who_closed_it_and_why(self, audit, signed_in):
        incident = audit.open_incident(1)
        audit.close_incident(2, incident, reason="Checked the refunds; all fine")

        text = signed_in(AUDITOR).get(f"/incidents/{incident}").text

        assert "Critical severity, closed." in text
        assert "15 Jan 2027, 09:30 UTC by USRASA001" in text
        assert "Checked the refunds; all fine" in text

    def test_numbers_in_an_incident_are_masked_for_roles_that_see_them_masked(
        self, audit, signed_in
    ):
        incident = audit.open_incident(1, summary="Refund to ACC-99000017 blocked")

        masked = signed_in(ANALYST).get(f"/incidents/{incident}").text
        full = signed_in(ADMIN).get(f"/incidents/{incident}").text

        assert "ACC-****0017" in masked and "ACC-99000017" not in masked
        assert "ACC-99000017" in full

    def test_the_list_shows_open_incidents_unless_asked_for_all(self, audit, signed_in):
        closed = audit.open_incident(1, severity="high", kind="bulk_export")
        audit.close_incident(2, closed)
        open_one = audit.open_incident(3, severity="medium", kind="control_failure")
        browser = signed_in(MAKER)

        opened = browser.get("/incidents").text
        everything = browser.get("/incidents?view=all").text

        assert "1 open incident</caption>" in opened
        assert open_one in opened and closed not in opened
        assert "2 incidents</caption>" in everything
        assert "<td>Closed</td>" in everything and "<td>Medium</td>" in everything

    def test_with_nothing_open_the_list_says_so(self, signed_in):
        text = signed_in(MAKER).get("/incidents").text

        assert "No incidents are open." in text
        assert 'aria-current="page">Incidents</a>' in text

    @pytest.mark.parametrize("incident", ["INC-000042", "INC-42", "APR-000001"])
    def test_an_incident_that_does_not_exist_is_not_found(self, signed_in, incident):
        assert signed_in(ADMIN).get(f"/incidents/{incident}").status_code == 404

    def test_an_unreadable_trail_is_reported_on_every_page(
        self, make_app, open_browser, failing_audit
    ):
        browser = open_browser(make_app(audit=failing_audit))
        browser.sign_in(MAKER)

        approvals = browser.get("/approvals")
        incidents = browser.get("/incidents")

        assert approvals.status_code == 200
        assert "Critical incidents could not be read from the audit trail" in (
            approvals.text
        )
        assert incidents.status_code == 503
        assert "The audit trail could not be read." in incidents.text
        assert browser.get("/incidents/INC-000001").status_code == 503

    def test_without_a_reader_there_is_no_notification_and_the_list_says_why(
        self, make_app, open_browser
    ):
        browser = open_browser(make_app(audit=None))
        browser.sign_in(ADMIN)

        assert "alarm" not in browser.get("/approvals").text
        page = browser.get("/incidents")
        assert page.status_code == 503
        assert "set AUDIT_READER_DATABASE_URL" in page.text


class TestTimelines:
    """An action's timeline as JSON, for auditors, administrators and analysts
    (US-06b.2, ADR-025)."""

    @staticmethod
    def held_refund(audit, correlation_id):
        """A refund to ACC-99000017, held, approved and paid, each event linked to
        the one before."""
        hashes = [f"{position:064x}" for position in range(6)]
        events = [
            (
                "action_received",
                {
                    "authenticated_agent_id": "AGT-001",
                    "session": {"customer_id": "CUS-000123"},
                    "session_error": None,
                    "request": {
                        "tool_name": "issue_refund",
                        "customer_scope": "CUS-000123",
                        "arguments": {"account_id": "ACC-99000017", "amount": 250},
                        "provenance_labels": {"account_id": "trusted_user_input"},
                    },
                },
                {},
            ),
            (
                "decision_made",
                {
                    "reason_codes": ["REFUND_OVER_LIMIT"],
                    "summary": "Refund to ACC-99000017 needs approval",
                    "approval_id": "APR-000007",
                    "risk": {"risk_score": 0.41, "risk_band": "medium"},
                    "checks": [],
                },
                {
                    "decision": "HUMAN_REVIEW",
                    "policy_version": "1.4.0",
                    "model_version": "1.2.0",
                },
            ),
            (
                "approval_requested",
                {"reason_codes": ["REFUND_OVER_LIMIT"], "approval_id": "APR-000007"},
                {"decision": "HUMAN_REVIEW"},
            ),
            (
                "approval_decided",
                {"approval_id": "APR-000007", "status": "approved"},
                {"decision": "ALLOW"},
            ),
            (
                "action_executed",
                {"tool_name": "issue_refund", "status": "succeeded"},
                {"decision": "ALLOW"},
            ),
        ]
        for position, (event_type, payload, changes) in enumerate(events, start=1):
            audit.add(
                position,
                correlation_id,
                event_type,
                payload,
                previous_event_hash=hashes[position - 1],
                event_hash=hashes[position],
                **changes,
            )

    @pytest.mark.parametrize("staff_id", [ANALYST, ADMIN, AUDITOR])
    def test_auditors_administrators_and_analysts_get_the_steps_in_order(
        self, audit, signed_in, staff_id
    ):
        correlation_id = str(uuid.uuid4())
        self.held_refund(audit, correlation_id)

        response = signed_in(staff_id).get(f"/timelines/{correlation_id}.json")

        assert response.status_code == 200
        assert response.headers["content-type"] == "application/json"
        assert response.headers["Cache-Control"] == "no-store"
        timeline = response.json()
        assert timeline["correlation_id"] == correlation_id
        assert timeline["decision"] == "ALLOW"
        assert timeline["outcome"] == "executed"
        assert [step["stage"] for step in timeline["steps"]] == [
            "request",
            "tool_call",
            "data_origin",
            "policy",
            "risk",
            "decision",
            "approval",
            "approval",
            "outcome",
        ]

    def test_every_step_carries_the_correlation_id_and_its_link_in_the_chain(
        self, audit, signed_in
    ):
        correlation_id = str(uuid.uuid4())
        self.held_refund(audit, correlation_id)

        steps = (
            signed_in(AUDITOR).get(f"/timelines/{correlation_id}.json").json()["steps"]
        )

        assert {step["correlation_id"] for step in steps} == {correlation_id}
        executed = steps[-1]
        assert executed["event_id"] == "EVT-000005"
        assert executed["event_hash"] == f"{5:064x}"
        assert executed["previous_event_hash"] == f"{4:064x}"
        assert executed["at"] == "2027-01-15T09:00:00Z"
        assert executed["actor"] == "sentinel-gateway"

    def test_analysts_see_numbers_masked_and_records_roles_see_them_in_full(
        self, audit, signed_in
    ):
        correlation_id = str(uuid.uuid4())
        self.held_refund(audit, correlation_id)
        path = f"/timelines/{correlation_id}.json"

        masked = signed_in(ANALYST).get(path).text
        full = signed_in(AUDITOR).get(path).text

        assert "ACC-99000017" not in masked
        assert masked.count("ACC-****0017") == 2
        assert full.count("ACC-99000017") == 2
        assert "CUS-000123" in masked and "APR-000007" in masked

    @pytest.mark.parametrize("staff_id", [MAKER, CHECKER])
    def test_approval_makers_and_checkers_are_refused(self, audit, signed_in, staff_id):
        correlation_id = str(uuid.uuid4())
        self.held_refund(audit, correlation_id)

        response = signed_in(staff_id).get(f"/timelines/{correlation_id}.json")

        assert response.status_code == 403
        assert response.json()["error"]["code"] == "not_for_your_role"
        assert "ACC-" not in response.text

    def test_without_a_sign_in_the_answer_is_401_not_a_page(self, audit, browser):
        correlation_id = str(uuid.uuid4())
        self.held_refund(audit, correlation_id)

        response = browser.get(f"/timelines/{correlation_id}.json")

        assert response.status_code == 401
        assert response.json() == {
            "error": {
                "code": "sign_in_needed",
                "message": "Sign in to the dashboard first.",
            }
        }

    def test_a_correlation_id_in_capitals_is_read_as_the_same_action(
        self, audit, signed_in
    ):
        correlation_id = str(uuid.uuid4())
        self.held_refund(audit, correlation_id)

        response = signed_in(ADMIN).get(f"/timelines/{correlation_id.upper()}.json")

        assert response.status_code == 200
        assert response.json()["correlation_id"] == correlation_id

    @pytest.mark.parametrize(
        "correlation_id", [str(uuid.uuid4()), "not-a-correlation-id", "INC-000001"]
    )
    def test_an_unknown_or_malformed_action_is_not_found(
        self, signed_in, correlation_id
    ):
        response = signed_in(AUDITOR).get(f"/timelines/{correlation_id}.json")

        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"

    def test_an_unreadable_or_missing_trail_is_503(
        self, make_app, open_browser, failing_audit
    ):
        path = f"/timelines/{uuid.uuid4()}.json"
        for audit in (failing_audit, None):
            browser = open_browser(make_app(audit=audit))
            browser.sign_in(AUDITOR)

            response = browser.get(path)

            assert response.status_code == 503
            assert response.json()["error"]["code"] == "audit_unavailable"

    def test_without_the_approval_service_the_answer_is_503_json(
        self, settings, audit, open_browser
    ):
        app = create_app(
            settings,
            api=StaffApi("http://127.0.0.1:9", timeout_seconds=1.0),
            audit=audit,
        )
        browser = open_browser(app)
        browser.client.cookies.set(SESSION_COOKIE, "st1.anything")

        response = browser.get(f"/timelines/{uuid.uuid4()}.json")

        assert response.status_code == 503
        assert response.json()["error"]["code"] == "approvals_unavailable"


class TestTimelineScreen:
    """An action's timeline in plain English, and the ways to open it (US-06b.3)."""

    held_refund = staticmethod(TestTimelines.held_refund)

    @pytest.mark.parametrize("staff_id", [ANALYST, ADMIN, AUDITOR])
    def test_it_tells_the_action_in_order_with_each_steps_time_and_actor(
        self, audit, signed_in, staff_id
    ):
        correlation_id = str(uuid.uuid4())
        self.held_refund(audit, correlation_id)

        page = signed_in(staff_id).get(f"/timelines/{correlation_id}")

        assert page.status_code == 200
        text = page.text
        assert f"<h1>Timeline of action {correlation_id[:8]}</h1>" in text
        assert (
            "Agent AGT-001 asked to issue a refund while serving customer CUS-000123."
            in text
        )
        assert "It was sent to the bank. The bank ran it." in text
        headings = [
            "1. What was asked",
            "2. The tool it called",
            "3. Where each detail came from",
            "4. The gateway&#39;s checks",
            "5. The risk score",
            "6. The decision",
            "7. Held for approval",
            "8. Approval settled",
            "9. Sent to the bank",
        ]
        places = [text.index(f"<h2>{heading}</h2>") for heading in headings]
        assert places == sorted(places)
        assert text.count("15 Jan 2027, 09:00:00 UTC, by the gateway") == 9
        assert 'aria-current="page">Timelines</a>' in text

    def test_every_step_shows_the_correlation_id_and_its_link_in_the_chain(
        self, audit, signed_in
    ):
        correlation_id = str(uuid.uuid4())
        self.held_refund(audit, correlation_id)

        text = signed_in(AUDITOR).get(f"/timelines/{correlation_id}").text

        assert text.count(f"correlation ID <code>{correlation_id}</code>") == 9
        assert "Event EVT-000005 (sent to the bank)" in text
        assert f'<code class="hash">{5:064x}</code>' in text
        assert f'<code class="hash">{4:064x}</code>' in text

    def test_analysts_see_numbers_masked_and_are_told_so(self, audit, signed_in):
        correlation_id = str(uuid.uuid4())
        self.held_refund(audit, correlation_id)
        path = f"/timelines/{correlation_id}"

        masked = signed_in(ANALYST).get(path).text
        full = signed_in(AUDITOR).get(path).text

        assert "ACC-99000017" not in masked
        assert "ACC-****0017" in masked
        assert "show their last four digits" in masked
        assert "ACC-99000017" in full
        assert "show their last four digits" not in full

    def test_records_roles_can_jump_to_the_same_events_in_the_audit_trail(
        self, audit, signed_in
    ):
        correlation_id = str(uuid.uuid4())
        self.held_refund(audit, correlation_id)
        link = f'href="/admin/audit?correlation_id={correlation_id}"'

        assert link in signed_in(AUDITOR).get(f"/timelines/{correlation_id}").text
        assert link not in signed_in(ANALYST).get(f"/timelines/{correlation_id}").text

    @pytest.mark.parametrize("staff_id", [MAKER, CHECKER])
    def test_approval_makers_and_checkers_are_refused(self, audit, signed_in, staff_id):
        correlation_id = str(uuid.uuid4())
        self.held_refund(audit, correlation_id)
        member = signed_in(staff_id)

        assert member.get(f"/timelines/{correlation_id}").status_code == 403
        assert member.get("/timelines").status_code == 403
        assert 'href="/timelines"' not in member.get("/approvals").text

    def test_without_a_sign_in_it_sends_you_to_sign_in(self, audit, browser):
        correlation_id = str(uuid.uuid4())
        self.held_refund(audit, correlation_id)

        response = browser.get(f"/timelines/{correlation_id}")

        assert response.status_code == 303
        assert response.headers["location"] == "/sign-in"

    @pytest.mark.parametrize("path", [str(uuid.uuid4()), "not-a-correlation-id"])
    def test_an_unknown_or_malformed_action_is_not_found(self, signed_in, path):
        assert signed_in(ADMIN).get(f"/timelines/{path}").status_code == 404

    def test_an_unreadable_or_missing_trail_is_503(
        self, make_app, open_browser, failing_audit
    ):
        path = f"/timelines/{uuid.uuid4()}"
        for audit in (failing_audit, None):
            browser = open_browser(make_app(audit=audit))
            browser.sign_in(ANALYST)

            response = browser.get(path)

            assert response.status_code == 503
            assert "audit trail" in response.text

    def test_a_correlation_id_typed_in_opens_its_timeline(self, signed_in):
        analyst = signed_in(ANALYST)
        correlation_id = str(uuid.uuid4())

        form = analyst.get("/timelines")
        opened = analyst.get(f"/timelines?correlation_id=+{correlation_id.upper()}+")
        wrong = analyst.get("/timelines?correlation_id=INC-000001")

        assert form.status_code == 200
        assert '<label for="correlation_id">Correlation ID</label>' in form.text
        assert opened.status_code == 303
        assert opened.headers["location"] == f"/timelines/{correlation_id}"
        assert wrong.status_code == 200
        assert "That is not a correlation ID." in wrong.text
        assert 'value="INC-000001"' in wrong.text

    def test_an_incident_links_each_action_to_its_timeline(self, audit, signed_in):
        correlation_id = str(uuid.uuid4())
        incident = audit.open_incident(1, correlation_id=correlation_id)
        link = f'href="/timelines/{correlation_id}"'

        for staff_id in (ANALYST, ADMIN, AUDITOR):
            assert link in signed_in(staff_id).get(f"/incidents/{incident}").text
        for staff_id in (MAKER, CHECKER):
            page = signed_in(staff_id).get(f"/incidents/{incident}").text
            assert link not in page
            assert correlation_id in page

    def test_the_audit_trail_links_an_actions_events_to_its_timeline(
        self, audit, signed_in
    ):
        correlation_id = str(uuid.uuid4())
        self.held_refund(audit, correlation_id)
        admin = signed_in(ADMIN)

        filtered = admin.get(f"/admin/audit?correlation_id={correlation_id}").text
        everything = admin.get("/admin/audit").text

        assert f'<a href="/timelines/{correlation_id}">' in filtered
        assert f'<a href="/timelines/{correlation_id}">' not in everything

    def test_a_held_action_links_to_its_timeline_for_timeline_roles(
        self, desk, signed_in
    ):
        approval_id, correlation_id = desk.hold()
        link = f'href="/timelines/{correlation_id}"'

        for staff_id in (ANALYST, ADMIN, AUDITOR):
            assert link in signed_in(staff_id).get(f"/approvals/{approval_id}").text
        for staff_id in (MAKER, CHECKER):
            assert link not in signed_in(staff_id).get(f"/approvals/{approval_id}").text


class TestOverview:
    """The security overview's decision feed (US-22.1)."""

    @staticmethod
    def decide(audit, position, tool, decision, *, risk=None, summary=None, **asked):
        """An action asked for at ``position`` and decided at the next one; returns
        its correlation ID."""
        correlation_id = str(uuid.uuid4())
        audit.add(
            position,
            correlation_id,
            "action_received",
            {
                "authenticated_agent_id": asked.get("agent_id", "AGT-001"),
                "session": {"customer_id": asked.get("customer_id", "CUS-000123")},
                "request": {"tool_name": tool, "customer_scope": "CUS-000123"},
            },
        )
        audit.add(
            position + 1,
            correlation_id,
            "decision_made",
            {
                "reason_codes": asked.get("reasons", ["WITHIN_POLICY"]),
                "summary": summary or "The action passed every check and is allowed.",
                "approval_id": asked.get("approval_id"),
                "risk": {"risk_score": risk[0], "risk_band": risk[1]} if risk else None,
                "checks": [],
            },
            decision=decision,
        )
        return correlation_id

    def three(self, audit):
        """A held refund, an allowed lookup and a blocked export, oldest first."""
        return (
            self.decide(
                audit,
                1,
                "issue_refund",
                "HUMAN_REVIEW",
                risk=(0.41, "medium"),
                summary="Refunds above 200.00 USD to ACC-99000017 need approval.",
                reasons=["REFUND_OVER_LIMIT", "HIGH_RISK"],
                approval_id="APR-000007",
            ),
            self.decide(audit, 3, "get_transactions", "ALLOW", risk=(0.05, "low")),
            self.decide(
                audit,
                5,
                "export_customers",
                "BLOCK",
                summary="The bank's policy forbids a bulk export.",
                reasons=["POLICY_DENY"],
            ),
        )

    @staticmethod
    def rows(page):
        """The rows of the decision feed."""
        feed = page.split('id="decisions-heading"')[1]
        return feed.split("<tbody>")[1].split("</tbody>")[0].split("<tr>")[1:]

    @pytest.mark.parametrize("staff_id", [ANALYST, ADMIN, AUDITOR])
    def test_decisions_come_newest_first_with_reason_and_risk(
        self, audit, signed_in, staff_id
    ):
        refund, lookup, export = self.three(audit)

        response = signed_in(staff_id).get("/overview")

        assert response.status_code == 200
        page = response.text
        assert 'aria-current="page">Overview</a>' in page
        assert "<caption>3 decisions</caption>" in page
        blocked, allowed, held = self.rows(page)
        assert export in blocked and lookup in allowed and refund in held
        assert "<strong>Blocked</strong>" in blocked
        assert "The bank&#39;s policy forbids a bulk export." in blocked
        assert "Not scored" in blocked
        assert "Allowed" in allowed and "<strong>" not in allowed
        assert "0.05, low" in allowed
        assert "<strong>Held for a person&#39;s approval</strong>" in held
        assert '<a href="/approvals/APR-000007">APR-000007</a>' in held
        assert "Issue a refund" in held and "for CUS-000123" in held
        assert "0.41, medium" in held
        assert "The refund is above the agent&#39;s limit; " in held
        assert f'<a href="/timelines/{refund}">Timeline' in held
        assert "Last updated " in page

    def test_new_decisions_appear_when_the_user_refreshes(self, audit, signed_in):
        analyst = signed_in(ANALYST)
        self.decide(audit, 1, "get_transactions", "ALLOW")
        before = analyst.get("/overview").text

        later = self.decide(audit, 3, "issue_refund", "BLOCK", reasons=["POLICY_DENY"])
        refreshed = analyst.get("/overview").text

        assert later not in before
        assert later in self.rows(refreshed)[0]
        assert "<caption>2 decisions</caption>" in refreshed

    def test_the_page_never_reloads_itself(self, audit, signed_in):
        self.three(audit)

        page = signed_in(ADMIN).get("/overview").text

        assert "http-equiv" not in page
        assert "<script" not in page
        assert '<button type="submit">Refresh</button>' in page

    def test_filters_narrow_the_feed_and_stay_chosen(self, audit, signed_in):
        refund, lookup, export = self.three(audit)
        admin = signed_in(ADMIN)

        blocked = admin.get("/overview?decision=BLOCK").text
        refunds = admin.get("/overview?tool=issue_refund").text
        low = admin.get("/overview?risk=low").text
        nothing = admin.get("/overview?decision=QUARANTINE").text

        assert [export in row for row in self.rows(blocked)] == [True]
        assert '<option value="BLOCK" selected>' in blocked
        assert "1 decision matching the filters" in blocked
        assert [refund in row for row in self.rows(refunds)] == [True]
        assert '<option value="issue_refund" selected>' in refunds
        assert [lookup in row for row in self.rows(low)] == [True]
        assert '<option value="low" selected>' in low
        assert "No decisions match the filters." in nothing

    def test_unknown_filter_values_are_ignored(self, audit, signed_in):
        self.three(audit)

        page = (
            signed_in(ADMIN)
            .get("/overview?decision=MAYBE&tool=rm_rf&risk=extreme&before=abc")
            .text
        )

        assert "<caption>3 decisions</caption>" in page
        assert " selected>" not in page

    def test_older_decisions_are_a_link_away_and_keep_the_filters(
        self, audit, signed_in, monkeypatch
    ):
        monkeypatch.setattr(dashboard_main, "FEED_PAGE", 2)
        first, second, third = (
            self.decide(audit, n, "get_transactions", "ALLOW") for n in (1, 3, 5)
        )
        admin = signed_in(ADMIN)

        newest = admin.get("/overview?decision=ALLOW").text
        older = admin.get("/overview?decision=ALLOW&before=4").text

        assert [third in row for row in self.rows(newest)] == [True, False]
        assert second in self.rows(newest)[1]
        assert (
            '<a href="/overview?decision=ALLOW&amp;before=4">Older decisions</a>'
            in (newest)
        )
        assert [first in row for row in self.rows(older)] == [True]
        assert "<caption>1 older decision matching the filters</caption>" in older
        assert "Older decisions" not in older

    def test_analysts_see_numbers_masked(self, audit, signed_in):
        self.three(audit)

        masked = signed_in(ANALYST).get("/overview").text
        full = signed_in(AUDITOR).get("/overview").text

        assert "ACC-99000017" not in masked
        assert "ACC-****0017" in masked
        assert "show their last four digits" in masked
        assert "ACC-99000017" in full
        assert "show their last four digits" not in full

    def test_a_request_that_could_not_be_read_still_has_a_row(self, audit, signed_in):
        correlation_id = str(uuid.uuid4())
        audit.add(1, correlation_id, "action_received", {"request": "not an object"})
        audit.add(
            2,
            correlation_id,
            "decision_made",
            {"reason_codes": ["INVALID_ARGUMENTS"], "summary": None},
            decision="BLOCK",
        )

        [row] = self.rows(signed_in(AUDITOR).get("/overview").text)

        assert "Not verified" in row
        assert "An unreadable request" in row
        assert "Not scored" in row
        assert "The details of the action are not valid" in row

    @pytest.mark.parametrize("staff_id", [MAKER, CHECKER])
    def test_approval_makers_and_checkers_are_refused(self, audit, signed_in, staff_id):
        self.three(audit)
        member = signed_in(staff_id)

        assert member.get("/overview").status_code == 403
        assert 'href="/overview"' not in member.get("/approvals").text

    def test_without_a_sign_in_it_sends_you_to_sign_in(self, browser):
        response = browser.get("/overview")

        assert response.status_code == 303
        assert response.headers["location"] == "/sign-in"

    def test_an_unreadable_or_missing_trail_is_503(
        self, make_app, open_browser, failing_audit
    ):
        for audit in (failing_audit, None):
            browser = open_browser(make_app(audit=audit))
            browser.sign_in(ANALYST)

            response = browser.get("/overview")

            assert response.status_code == 503
            assert "audit trail" in response.text
            feed = response.text.split('id="decisions-heading"')[1]
            assert "<table>" not in feed


class TestOverviewAttentionAndAgents:
    """What needs attention and each agent's status on the overview (US-22.2)."""

    @staticmethod
    def section(page, heading):
        part = page.split(f'id="{heading}-heading"')[1]
        return part.split("</section>")[0]

    @staticmethod
    def change(audit, position, event_type, actor="USRASA001", **payload):
        audit.add(
            position,
            str(uuid.uuid4()),
            event_type,
            {"agent_id": "AGT-001", **payload},
            actor=actor,
            created_at=datetime(2027, 1, 15, 9, position, tzinfo=UTC),
        )

    def test_approvals_waiting_are_highlighted_with_a_link_soonest_first(
        self, desk, signed_in
    ):
        refund, _ = desk.hold()
        address, _ = desk.hold("update_address", ("HIGH_RISK",))

        attention = self.section(signed_in(ANALYST).get("/overview").text, "attention")

        for approval_id in (refund, address):
            assert f'<a href="/approvals/{approval_id}">{approval_id}</a>' in attention
        assert attention.count("<strong>Approval waiting</strong>") == 2
        assert attention.index(refund) < attention.index(address)
        assert (
            "Change a mailing address for CUS-000123. Waiting for an approval checker"
            in (attention)
        )
        assert "Issue a refund for CUS-000123. Waiting for an approval maker" in (
            attention
        )
        assert "Nothing needs attention" not in attention

    def test_more_approvals_than_shown_link_to_all_of_them(
        self, desk, signed_in, monkeypatch
    ):
        monkeypatch.setattr(dashboard_main, "WAITING_SHOWN", 2)
        for _ in range(3):
            desk.hold()

        attention = self.section(signed_in(ADMIN).get("/overview").text, "attention")

        assert attention.count("<strong>Approval waiting</strong>") == 2
        assert '<a href="/approvals?view=open">All 3 approvals waiting</a>' in attention

    def test_a_critical_incident_is_highlighted_with_a_link(self, audit, signed_in):
        incident = audit.open_incident(1)
        audit.open_incident(2, severity="high", kind="untrusted_content")

        attention = self.section(signed_in(AUDITOR).get("/overview").text, "attention")

        assert attention.count("<strong>Critical incident</strong>") == 1
        assert f'<a href="/incidents/{incident}">{incident}</a>' in attention
        assert "quarantined by USRASA001 with the kill switch" in attention

    def test_with_nothing_waiting_it_says_so(self, audit, signed_in):
        attention = self.section(signed_in(ANALYST).get("/overview").text, "attention")

        assert "Nothing needs attention: no approval is waiting" in attention

    def test_an_agent_that_has_only_acted_is_active(self, audit, signed_in):
        correlation_id = TestOverview.decide(audit, 1, "get_transactions", "ALLOW")

        agents = self.section(signed_in(ANALYST).get("/overview").text, "agents")

        assert "<caption>1 agent</caption>" in agents
        assert "<td>AGT-001</td>" in agents
        assert "<td>Active</td>" in agents
        assert "None on record" in agents
        assert f'<a href="/timelines/{correlation_id}">Timeline' in agents

    def test_the_kill_switch_shows_who_quarantined_the_agent_and_its_incident(
        self, audit, signed_in
    ):
        TestOverview.decide(audit, 1, "get_transactions", "ALLOW")
        self.change(
            audit,
            3,
            "agent_quarantined",
            cause="kill_switch",
            reason="Fraud team reported refunds to ACC-99000017",
        )
        incident = audit.open_incident(4)

        masked = self.section(signed_in(ANALYST).get("/overview").text, "agents")
        full = self.section(signed_in(AUDITOR).get("/overview").text, "agents")

        assert (
            f'<strong>Quarantined</strong> <a href="/incidents/{incident}">{incident}</a>'
            in masked
        )
        assert (
            "Quarantined 15 Jan 2027, 09:03:00 UTC by USRASA001 with the kill switch."
            " “Fraud team reported refunds to ACC-****0017”" in masked
        )
        assert "ACC-99000017" in full and "ACC-99000017" not in masked

    def test_a_quarantine_for_repeated_violations_was_the_gateways(
        self, audit, signed_in
    ):
        self.change(
            audit,
            1,
            "agent_quarantined",
            actor="sentinel-gateway",
            cause="repeated_violations",
            reason="Vera has had 3 actions blocked within 10 minutes.",
        )

        agents = self.section(signed_in(ADMIN).get("/overview").text, "agents")

        assert "<strong>Quarantined</strong>" in agents
        assert "by the gateway after repeated violations." in agents
        assert "No action yet" in agents

    def test_a_released_agent_is_active_again(self, audit, signed_in):
        self.change(audit, 1, "agent_quarantined", cause="kill_switch", reason="Odd")
        self.change(audit, 2, "agent_released", reason="Checked with the fraud team")

        agents = self.section(signed_in(ADMIN).get("/overview").text, "agents")

        assert "<td>Active</td>" in agents
        assert (
            "Released 15 Jan 2027, 09:02:00 UTC by USRASA001."
            " “Checked with the fraud team”" in agents
        )

    def test_with_no_agent_in_the_trail_it_says_so(self, audit, signed_in):
        agents = self.section(signed_in(ADMIN).get("/overview").text, "agents")

        assert "No agent has acted yet." in agents


class TestOverviewServices:
    """The service health panel on the overview (US-22.3)."""

    @staticmethod
    def section(page):
        return page.split('id="services-heading"')[1].split("</section>")[0]

    def test_every_service_and_the_audit_trail_are_shown_ready(
        self, audit, signed_in, services
    ):
        panel = self.section(signed_in(ANALYST).get("/overview").text)

        assert "<caption>7 of 7 services ready</caption>" in panel
        for name in (
            "Gateway",
            "Bank policy (OPA)",
            "Risk engine",
            "Explanation service",
            "Approval service",
            "Demo bank",
            "Audit trail (PostgreSQL)",
        ):
            assert f"<td>{name}</td>" in panel
        assert len(services.asked) == 6
        assert "http://localhost:8004/readyz" in services.asked

    def test_a_service_that_is_not_ready_or_asleep_stands_out(
        self, audit, signed_in, services
    ):
        services.answers["gateway.test"] = (
            503,
            {"status": "not_ready", "audit": "ready", "policy": "unavailable"},
        )
        services.answers["rag-service.test"] = httpx2.ReadTimeout("asleep")

        panel = self.section(signed_in(ADMIN).get("/overview").text)

        assert "<caption>5 of 7 services ready</caption>" in panel
        assert (
            '<strong>Not ready</strong> <span class="hint">It cannot reach the bank'
            " policy.</span>" in panel
        )
        assert "<strong>No answer yet</strong>" in panel
        assert "press Refresh in a minute" in panel

    def test_each_open_asks_the_services_again(self, audit, signed_in, services):
        analyst = signed_in(ANALYST)

        analyst.get("/overview")
        analyst.get("/overview")

        assert len(services.asked) == 12

    def test_the_panel_shows_even_when_the_trail_cannot_be_read(
        self, make_app, open_browser, failing_audit
    ):
        browser = open_browser(make_app(audit=failing_audit))
        browser.sign_in(AUDITOR)

        page = browser.get("/overview").text

        assert "<caption>6 of 7 services ready</caption>" in self.section(page)
        assert "It could not be read." in self.section(page)

    def test_refresh_at_the_top_keeps_the_filters(self, audit, signed_in):
        page = signed_in(ADMIN).get("/overview?decision=BLOCK&risk=high").text
        top = page.split('id="services-heading"')[0]

        assert '<input type="hidden" name="decision" value="BLOCK">' in top
        assert '<input type="hidden" name="risk" value="high">' in top
        assert 'name="tool"' not in top
        assert '<button type="submit">Refresh</button>' in top
        assert '<button type="submit">Show decisions</button>' in page


class TestBuild:
    """Every page's footer shows the commit the image was built from (US-11a.5)."""

    COMMIT = "34277a3" + "0" * 33

    def test_the_footer_links_to_the_commit_on_every_page(
        self, make_app, settings, open_browser
    ):
        browser = open_browser(make_app(replace(settings, build_sha=self.COMMIT)))
        sign_in = browser.get("/sign-in")
        assert browser.sign_in(MAKER).status_code == 303
        approvals = browser.get("/approvals")

        for page in (sign_in, approvals):
            assert (
                '<footer class="build">\n    <p>Build <a href="https://github.com/'
                f'olumafecode/agentsentinel/commit/{self.COMMIT}"><code>34277a3</code>'
                "</a> from main</p>"
            ) in page.text

    def test_a_development_build_says_so(self, browser):
        page = browser.get("/sign-in")

        assert "<p>Development build</p>" in page.text
        assert "/commit/" not in page.text
