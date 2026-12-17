"""The overview's service health panel with the real services (US-22.3).

Opening the overview asks each service whether it is ready, and the panel shows the
answer the service itself gives on /readyz. In this stack the gateway, the approval
service and the demo bank answer; OPA, the risk engine and the explanation service
have no address here, so the panel says they are not set up rather than hiding them.
"""

from approval_service.staff import SEED_STAFF

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)


def row(page, name):
    panel = page.split('id="services-heading"')[1].split("</section>")[0]
    return panel.split(f"<td>{name}</td>")[1].split("</tr>")[0]


def test_the_panel_shows_what_each_service_says_about_itself(stack):
    page = stack.screens(ANALYST).open("/overview")

    for name in (
        "Gateway",
        "Approval service",
        "Demo bank",
        "Audit trail (PostgreSQL)",
    ):
        assert "<td>Ready" in row(page, name), name
    for name, setting in (
        ("Bank policy (OPA)", "OPA_URL"),
        ("Risk engine", "RISK_ENGINE_URL"),
        ("Explanation service", "RAG_SERVICE_URL"),
    ):
        assert "<strong>Not set up</strong>" in row(page, name)
        assert f"Set {setting} for the dashboard to check it." in row(page, name)
