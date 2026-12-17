"""The overview's attention list and agent panel with the real gateway (US-22.2,
criterion 2).

A held refund and a quarantine are highlighted on the overview with a link to their
detail, and the agent panel shows Vera's status as the gateway itself reads it: from
her latest quarantine or release in the audit trail (ADR-024).
"""

from approval_service.staff import SEED_STAFF

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)


def section(page, heading):
    return page.split(f'id="{heading}-heading"')[1].split("</section>")[0]


def test_a_held_refund_is_highlighted_with_a_link_to_it(stack):
    held = stack.refund("750.00")["decision"]

    attention = section(stack.screens(ANALYST).open("/overview"), "attention")

    assert "<strong>Approval waiting</strong>" in attention
    assert f'<a href="/approvals/{held["approval_id"]}">' in attention
    assert "Waiting for an approval maker (USRRAPP001)" in attention


def test_the_kill_switch_shows_on_the_agent_panel_until_release(stack):
    stack.refund("50.00")
    quarantine = stack.change("AGT-001", "quarantine", reason="Fraud team alert")
    assert quarantine.status_code == 200
    admin = stack.screens(ADMIN)

    page = admin.open("/overview")
    agents, attention = section(page, "agents"), section(page, "attention")

    assert "<strong>Quarantined</strong>" in agents
    assert "by USRASA001 with the kill switch. “Fraud team alert”" in agents
    assert "<strong>Critical incident</strong>" in attention
    [incident] = {
        part.split('"')[0] for part in attention.split('href="/incidents/')[1:]
    }
    assert f'<a href="/incidents/{incident}">{incident}</a>' in agents

    assert stack.change("AGT-001", "release", reason="All clear").status_code == 200
    page = admin.open("/overview")

    assert "<td>Active</td>" in section(page, "agents")
    assert "by USRASA001. “All clear”" in section(page, "agents")
    assert "Critical incident" not in section(page, "attention")
