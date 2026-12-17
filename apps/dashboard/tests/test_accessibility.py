"""Every page follows the structure assistive technology relies on (NFR-12).

These checks read each page's HTML: a language, a title, one main heading and no
skipped heading levels, a label for every field, a caption for every table and a
scope for every header cell, text for every link and button, and unique IDs. Pages
carry no scripts and no inline styles, which the Content-Security-Policy would
refuse anyway.
"""

import uuid
from html.parser import HTMLParser

import pytest

from approval_service.staff import SEED_STAFF

MAKER, CHECKER, ANALYST, ADMIN, AUDITOR = (person.staff_id for person in SEED_STAFF)
FIELDS = {"input", "select", "textarea"}
VOID = {"input", "meta", "link", "br", "img", "hr"}


class Page(HTMLParser):
    """The parts of a page the checks need."""

    def __init__(self, html: str) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, dict[str, str | None]]] = []
        self.lang: str | None = None
        self.title = ""
        self.headings: list[int] = []
        self.ids: list[str] = []
        self.label_for: set[str] = set()
        self.fields: list[tuple[dict[str, str | None], bool]] = []
        self.tables = 0
        self.captions = 0
        self.header_cells: list[dict[str, str | None]] = []
        self.links: list[list[str]] = []
        self.buttons: list[list[str]] = []
        self.scripts = 0
        self.inline_styles = 0
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if attributes.get("id"):
            self.ids.append(attributes["id"])
        if "style" in attributes:
            self.inline_styles += 1
        if tag == "html":
            self.lang = attributes.get("lang")
        elif tag in {"h1", "h2", "h3", "h4"}:
            self.headings.append(int(tag[1]))
        elif tag == "label" and attributes.get("for"):
            self.label_for.add(attributes["for"])
        elif tag in FIELDS and attributes.get("type") != "hidden":
            inside_label = any(name == "label" for name, _ in self.stack)
            self.fields.append((attributes, inside_label))
        elif tag == "table":
            self.tables += 1
        elif tag == "caption":
            self.captions += 1
        elif tag == "th":
            self.header_cells.append(attributes)
        elif tag == "a":
            self.links.append([])
        elif tag == "button":
            self.buttons.append([])
        elif tag == "script":
            self.scripts += 1
        if tag not in VOID:
            self.stack.append((tag, attributes))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        names = [name for name, _ in self.stack]
        if "title" in names:
            self.title += data
        if "a" in names and self.links:
            self.links[-1].append(data)
        if "button" in names and self.buttons:
            self.buttons[-1].append(data)


def check(html: str) -> None:
    page = Page(html)
    assert page.lang == "en"
    assert page.title.strip().endswith("| AgentSentinel")
    assert page.title.strip() != "| AgentSentinel"
    assert page.headings.count(1) == 1, "one main heading"
    assert page.headings[0] == 1, "the main heading comes first"
    for before, after in zip(page.headings, page.headings[1:], strict=False):
        assert after <= before + 1, f"heading level skipped: h{before} to h{after}"
    assert len(page.ids) == len(set(page.ids)), "IDs are unique"
    for attributes, inside_label in page.fields:
        labelled = inside_label or attributes.get("id") in page.label_for
        assert labelled, f"field {attributes.get('name')} has no label"
    assert page.captions == page.tables, "every table has a caption"
    for cell in page.header_cells:
        assert cell.get("scope") in {"col", "row"}, "every header cell has a scope"
    for text in page.links + page.buttons:
        assert "".join(text).strip(), "every link and button has text"
    assert page.scripts == 0
    assert page.inline_styles == 0
    assert 'href="#main"' in html
    assert '<main id="main"' in html


@pytest.fixture
def every_page(desk, audit, signed_in, browser):
    """The pages each member of staff can open, with something on each."""
    refund, correlation_id = desk.hold()
    other, _ = desk.hold("update_address", ("HIGH_RISK",))
    audit.add(1, correlation_id, "action_received", {"request": {"tool": "x"}})
    audit.add(2, correlation_id, "decision_made", decision="HUMAN_REVIEW")
    critical = audit.open_incident(3)
    closed = audit.open_incident(4, severity="high", kind="other_customer")
    audit.close_incident(5, closed)
    audit.add(
        6,
        str(uuid.uuid4()),
        "agent_quarantined",
        {"agent_id": "AGT-001", "cause": "kill_switch", "reason": "Fraud team alert"},
        actor="USRASA001",
    )
    signed_in(ADMIN).submit("/settings", "/settings", {"lapse_minutes": "90"})
    pages = [
        ("anyone", browser, "/sign-in"),
        ("anyone", browser, "/sign-in?ended=1"),
        ("anyone", browser, "/nowhere"),
    ]
    for staff_id in (MAKER, CHECKER, ANALYST, ADMIN, AUDITOR):
        member = signed_in(staff_id)
        paths = [
            "/approvals",
            "/approvals?view=open",
            "/approvals?view=settled",
            f"/approvals/{refund}",
            f"/approvals/{other}",
            "/settings",
            "/reports",
            "/admin/staff",
            "/admin/changes",
            "/admin/audit",
            f"/admin/audit?correlation_id={correlation_id}",
            f"/approvals/{uuid.uuid4().hex[:6]}",
            "/incidents",
            "/incidents?view=all",
            f"/incidents/{critical}",
            f"/incidents/{closed}",
            "/incidents/INC-999999",
            "/timelines",
            "/timelines?correlation_id=not-a-correlation-id",
            f"/timelines/{correlation_id}",
            f"/timelines/{uuid.uuid4()}",
            "/overview",
            "/overview?decision=BLOCK&tool=issue_refund&risk=high",
            "/overview?before=2",
        ]
        pages.extend((staff_id, member, path) for path in paths)
    return pages


def test_every_page_is_well_structured(every_page):
    checked = 0
    for who, browser, path in every_page:
        response = browser.get(path)
        assert response.status_code in {200, 403, 404}, (who, path)
        try:
            check(response.text)
        except AssertionError as exc:
            raise AssertionError(f"{path} as {who}: {exc}") from exc
        checked += 1
    assert checked == 123


def test_a_page_with_a_refused_form_is_well_structured(desk, signed_in):
    approval_id, _ = desk.hold()
    page = f"/approvals/{approval_id}"
    refused = signed_in(MAKER).submit(
        page, f"{page}/review", {"decision": "proceed", "comment": "x"}
    )
    assert refused.status_code == 422
    check(refused.text)
    assert 'role="alert"' in refused.text
