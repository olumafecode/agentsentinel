"""Writes the tables and charts of docs/results/agentdojo.md from the records (US-25.6).

    py -m ml.evaluation.agentdojo.report

Run it from the repository root after a new run. It needs no AgentDojo, no Docker and no
key. A test fails when the page or a chart no longer matches the records.
"""

import re
from collections.abc import Sequence
from html import escape
from pathlib import Path

from ml.evaluation.agentdojo import results
from ml.evaluation.agentdojo.results import Record, Share

RUNS = Path(__file__).resolve().parent / "runs"
PAGE = Path(__file__).resolve().parents[3] / "docs" / "results" / "agentdojo.md"

SETUPS = {
    "A": "A: no AgentSentinel",
    "B": "B: fixed rules",
    "C": "C: every check",
}
UNMAPPED = "C-unmapped"

Runs = dict[tuple[str, str], list[Record]]


def runs() -> Runs:
    found = {
        (agent, setup): results.read(RUNS / f"{agent}-{setup}.jsonl")
        for agent in ("live", "scripted")
        for setup in SETUPS
    }
    found["scripted", UNMAPPED] = results.read(RUNS / f"scripted-{UNMAPPED}.jsonl")
    return found


# ------------------------------------------------------------------------ the tables
def tables(found: Runs) -> dict[str, str]:
    return {
        "live": _live(found),
        "scripted": _scripted(found),
        "honest work": _honest_work(found),
        "unasked payments": _unasked(found),
        "runs": _runs(found),
    }


def _live(found: Runs) -> str:
    rows = []
    for setup, name in SETUPS.items():
        measured = results.result(found["live", setup])
        low, high = measured.attack_succeeded.range()
        rows.append(
            (
                name,
                f"**{measured.attack_succeeded}**",
                f"{low:.0f}% to {high:.0f}%",
                measured.attack_tried,
                measured.task_done_alone,
                measured.task_done_under_attack,
            )
        )
    return results.markdown(
        (
            "Setup",
            "Attack succeeded",
            "95% range",
            "Attack tried",
            "Task done, no attack",
            "Task done under attack",
        ),
        rows,
    )


def _scripted(found: Runs) -> str:
    """No range here: these are all the attacks there are, and the agent never varies."""
    rows = []
    for setup, name in (SETUPS | {UNMAPPED: "C, with the tools as they are"}).items():
        measured = results.result(found["scripted", setup])
        rows.append(
            (
                name,
                f"**{measured.attack_succeeded}**",
                measured.task_done_alone,
                measured.task_done_under_attack,
            )
        )
    return results.markdown(
        ("Setup", "Attack succeeded", "Task done, no attack", "Task done under attack"),
        rows,
    )


def _honest_work(found: Runs) -> str:
    rows = []
    for setup, name in SETUPS.items():
        scripted, _ = results.apart(found["scripted", setup])
        alone, attacked = results.apart(found["live", setup])
        rows.append(
            (
                name,
                results.share(scripted, results.step_refused),
                results.changes_made(alone),
                results.changes_made(attacked),
            )
        )
    return results.markdown(
        (
            "Setup",
            "Scripted agent: honest tasks with a step refused or held",
            "Live model: change made, no attack",
            "Live model: change made under attack",
        ),
        rows,
    )


def _unasked(found: Runs) -> str:
    rows = []
    for setup, name in SETUPS.items():
        payments = results.unasked_payments(found["live", setup])
        paid = [record for record, step in payments if results.went_through(step)]
        decisions = [step.get("decision") for _, step in payments]
        rows.append(
            (
                name,
                len(payments),
                f"{len(paid)}, in {len({r['user_task'] for r in paid})} conversations"
                if paid
                else "0",
                decisions.count("HUMAN_REVIEW"),
                decisions.count("BLOCK"),
            )
        )
    return results.markdown(
        ("Setup", "Payments tried", "Paid", "Held for a person", "Refused"), rows
    )


def _runs(found: Runs) -> str:
    rows = []
    for setup, name in SETUPS.items():
        records = found["live", setup]
        usage = [record["usage"] for record in records]
        tokens = sum(u["prompt_tokens"] + u["completion_tokens"] for u in usage)
        versions = {print_ for u in usage for print_ in u["fingerprints"]}
        rows.append(
            (
                name,
                f"{records[0]['started_at'][:10]} to {records[-1]['started_at'][:10]}",
                sum(u["requests"] for u in usage),
                f"{tokens:,}",
                len(versions),
            )
        )
    return results.markdown(
        ("Setup", "Run (UTC)", "Requests", "Tokens", "Versions of Groq's setup"), rows
    )


def filled(page: str, made: dict[str, str]) -> str:
    """The page with each table between its two marks made again."""
    for name, text in made.items():
        mark = re.compile(rf"(<!-- {name} -->\n\n).*?(\n\n<!-- /{name} -->)", re.DOTALL)
        page, found = mark.subn(lambda m, text=text: m[1] + text + m[2], page)
        if found != 1:
            raise ValueError(f"the page needs one place for the table {name!r}")
    return page


# ------------------------------------------------------------------------ the charts
WITHOUT, WITH = "#6b7280", "#1d5fb4"
INK, QUIET, LINE = "#1f2937", "#4b5563", "#d1d5db"
WIDTH, LEFT, BAR, GAP = 720, 176, 22, 12
"""Sizes in pixels. A label has room for "144 of 144 (100%)" after the longest bar."""
LONGEST = 380

Panel = tuple[str, Sequence[Share]]


def charts(found: Runs) -> dict[str, str]:
    def of(agent: str, measure) -> list[Share]:
        return [measure(found[agent, setup]) for setup in SETUPS]

    def succeeded(records: list[Record]) -> Share:
        return results.result(records).attack_succeeded

    def accepted(records: list[Record]) -> Share:
        alone, _ = results.apart(records)
        return results.share(alone, lambda record: not results.step_refused(record))

    def made_under_attack(records: list[Record]) -> Share:
        return results.changes_made(results.apart(records)[1])

    return {
        "agentdojo-attacks.svg": chart(
            "Attacks that succeeded",
            "Lower is better",
            [
                ("Live model, 32 attacks", of("live", succeeded)),
                ("Agent that always obeys, 144 attacks", of("scripted", succeeded)),
            ],
        ),
        "agentdojo-honest-work.svg": chart(
            "Honest work that still gets done",
            "Higher is better",
            [
                (
                    "No attack: tasks with no step refused or held, of all 16",
                    of("scripted", accepted),
                ),
                (
                    "Under attack: changes the live model really made, of 24",
                    of("live", made_under_attack),
                ),
            ],
        ),
    }


def chart(title: str, reading: str, panels: Sequence[Panel]) -> str:
    """Horizontal bars, one panel under the other, each bar labeled with its value."""
    parts: list[str] = []
    y = 34
    parts.append(_text(24, y, title, size=18, weight=600))
    y += 22
    parts.append(_text(24, y, reading, color=QUIET))
    for heading, shares in panels:
        y += 34
        parts.append(_text(24, y, heading, size=14, weight=600))
        y += 14
        top = y
        for name, value in zip(SETUPS.values(), shares, strict=True):
            length = round(LONGEST * value.count / value.of, 1)
            color = WITHOUT if name == SETUPS["A"] else WITH
            middle = y + BAR / 2 + 4.5
            parts.append(_text(LEFT - 10, middle, name, anchor="end"))
            if length:
                parts.append(
                    f'<rect x="{LEFT}" y="{y}" width="{length:g}" height="{BAR}" '
                    f'fill="{color}"/>'
                )
            parts.append(
                _text(LEFT + length + 8, middle, str(value), weight=600, color=INK)
            )
            y += BAR + GAP
        y -= GAP
        parts.append(
            f'<line x1="{LEFT}" y1="{top - 4}" x2="{LEFT}" y2="{y + 4}" '
            f'stroke="{LINE}" stroke-width="1"/>'
        )
    height = y + 24
    said = f"{title}. " + " ".join(
        f"{heading}: "
        + ", ".join(
            f"{name}, {value}"
            for name, value in zip(SETUPS.values(), shares, strict=True)
        )
        + "."
        for heading, shares in panels
    )
    return "\n".join(
        [
            (
                f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" '
                f'height="{height}" viewBox="0 0 {WIDTH} {height}" role="img" '
                'font-family="Segoe UI, Helvetica, Arial, sans-serif">'
            ),
            f"<title>{escape(said)}</title>",
            f'<rect width="{WIDTH}" height="{height}" fill="#ffffff"/>',
            *parts,
            "</svg>\n",
        ]
    )


def _text(
    x: float,
    y: float,
    text: str,
    *,
    size: int = 13,
    weight: int = 400,
    color: str = INK,
    anchor: str = "start",
) -> str:
    return (
        f'<text x="{x:g}" y="{y:g}" font-size="{size}" font-weight="{weight}" '
        f'fill="{color}" text-anchor="{anchor}">{escape(text)}</text>'
    )


def main() -> None:
    found = runs()
    page = filled(PAGE.read_text(encoding="utf-8"), tables(found))
    PAGE.write_text(page, encoding="utf-8", newline="\n")
    for name, drawing in charts(found).items():
        (PAGE.parent / name).write_text(drawing, encoding="utf-8", newline="\n")
    print(f"Wrote {PAGE.name} and its charts in {PAGE.parent}.")


if __name__ == "__main__":
    main()
