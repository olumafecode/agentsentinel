"""tools/board/setup_board.py sync-stories changes only the stories it is given.

The board is the working copy once sprints are planned, so syncing a story must not
move it between columns, and must not create a second issue for a story that has one.

Each test starts from a copy of the committed state file and sets up what it needs,
so the tests keep passing after the board itself has been synced.
"""

import argparse
import copy
import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BOARD = ROOT / "tools" / "board"
STATE = json.loads(
    (BOARD / ".board-state-olumafecode-agentsentinel.json").read_text(encoding="utf-8")
)
BACKLOG = json.loads((BOARD / "backlog.json").read_text(encoding="utf-8"))

spec = importlib.util.spec_from_file_location("setup_board", BOARD / "setup_board.py")
setup_board = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = setup_board
spec.loader.exec_module(setup_board)


class FakeGH:
    """Answers the board's GitHub calls and remembers them."""

    def __init__(self, labels):
        self.labels = labels
        self.graphql_calls = []
        self.rest_calls = []
        self.next_number = 190

    def graphql(self, query, variables=None, mutation=False):
        self.graphql_calls.append((query, variables or {}))
        if "createIssue(" in query:
            number = self.next_number
            self.next_number += 1
            url = f"https://github.com/olumafecode/agentsentinel/issues/{number}"
            return {
                "createIssue": {
                    "issue": {"id": f"I_{number}", "number": number, "url": url}
                }
            }
        if "addProjectV2ItemById(" in query:
            return {
                "addProjectV2ItemById": {
                    "item": {"id": f"PVTI_{variables['contentId']}"}
                }
            }
        return {}

    def rest(self, method, path, body=None):
        self.rest_calls.append((method, path, body))
        if method == "GET":
            return 0, [{"name": name} for name in self.labels], ""
        return 0, {}, ""

    def field_updates(self):
        return [
            v for q, v in self.graphql_calls if "updateProjectV2ItemFieldValue" in q
        ]


@pytest.fixture
def board(tmp_path):
    """A board on a copy of the real state file, so the tests never write the real one.

    Stories named in ``missing`` have no issue yet."""

    def make(stories, labels=(), missing=()):
        args = argparse.Namespace(
            repo="olumafecode/agentsentinel", pause=0, stories=stories
        )
        b = setup_board.Board(args)
        b.state = copy.deepcopy(STATE)
        for sid in missing:
            b.state["issues"].pop(f"story:{sid}", None)
        b.state_path = tmp_path / "state.json"
        b.gh = FakeGH(list(labels))
        return b

    return make


def test_every_story_on_the_board_is_in_the_backlog():
    ids = {s["id"] for s in BACKLOG["stories"]}
    on_board = {k.split(":", 1)[1] for k in STATE["issues"] if k.startswith("story:")}
    assert on_board <= ids, on_board - ids
    assert STATE["issues"]["story:US-23a"]["number"] == 37


def test_an_existing_story_is_rewritten_and_keeps_its_status(board):
    b = board("US-22", labels=["type:story", "FR-15", "NFR-05", "blocked"])
    b.state["issues"]["story:US-22"]["set"]["points"] = 99  # the board shows old points
    b.state["issues"]["story:US-22"]["set"]["status"] = "In progress"  # mid-sprint
    b.sync_stories()
    story = b.stories["US-22"]
    patch = next(
        c for c in b.gh.rest_calls if c[0] == "PATCH" and c[1].endswith("/issues/36")
    )
    assert patch[2]["title"] == f"US-22 {story['title']}"
    assert story["acceptance"][0] in patch[2]["body"]
    put = next(c for c in b.gh.rest_calls if c[0] == "PUT")
    assert put[1].endswith("/issues/36/labels")
    assert sorted(put[2]["labels"]) == sorted(
        ["blocked", *setup_board.story_labels(story)]
    )
    fields = b.state["fields"]
    (update,) = b.gh.field_updates()
    values = [v for k, v in update.items() if k.startswith("f")]
    assert values == [fields["points"]["id"]]
    assert update["v0"] == {"number": float(story["points"])}
    assert b.state["issues"]["story:US-22"]["set"]["status"] == "In progress"
    assert not any("createIssue(" in q for q, _ in b.gh.graphql_calls)


def test_a_missing_story_is_created_in_the_backlog_under_its_feature(board):
    b = board("US-35", missing=["US-35"])
    b.sync_stories()
    story = b.stories["US-35"]
    create = next(v for q, v in b.gh.graphql_calls if "createIssue(" in q)
    assert (
        create["title"]
        == "US-35 Give auditors full read access without administrator rights"
    )
    assert create["parentIssueId"] == STATE["issues"]["feature:F-08"]["id"]
    assert create["milestoneId"] == STATE["milestones"]["M4"]
    labels = STATE["labels"]
    assert create["labelIds"] == [
        labels[n] for n in ["type:story", "FR-14", "FR-15", "NFR-06", "UC-09"]
    ]
    record = b.state["issues"]["story:US-35"]
    assert record["number"] == 190
    assert record["set"] == {
        "status": "Backlog",
        "priority": story["priority"],
        "points": story["points"],
        "sprint": story["sprint"],
    }
    saved = json.loads(b.state_path.read_text(encoding="utf-8"))
    assert saved["issues"]["story:US-35"]["number"] == 190


def test_the_features_get_their_story_lists_rewritten(board):
    b = board("US-35,US-23b", missing=["US-35", "US-23b"])
    b.sync_stories()
    patched = {c[1].rsplit("/", 1)[1]: c[2] for c in b.gh.rest_calls if c[0] == "PATCH"}
    assert set(patched) == {"8", "9"}
    assert "US-35 Give auditors full read access" in patched["8"]["body"]
    assert "US-23a Deploy a Kubernetes profile" in patched["9"]["body"]
    assert "US-23b Scale the gateway" in patched["9"]["body"]


def test_unchanged_labels_are_left_alone(board):
    story = next(s for s in BACKLOG["stories"] if s["id"] == "US-05")
    b = board("US-05", labels=setup_board.story_labels(story))
    b.sync_stories()
    assert not [c for c in b.gh.rest_calls if c[0] == "PUT"]


def test_an_unknown_story_stops_before_any_change(board):
    b = board("US-35,US-99")
    with pytest.raises(SystemExit, match="US-99"):
        b.sync_stories()
    assert not b.gh.graphql_calls and not b.gh.rest_calls


def test_the_dry_run_says_what_would_change(tmp_path, monkeypatch, capsys):
    state = copy.deepcopy(STATE)
    state["issues"].pop("story:US-35", None)
    path = tmp_path / ".board-state-olumafecode-agentsentinel.json"
    path.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(setup_board, "HERE", tmp_path)
    args = argparse.Namespace(repo="olumafecode/agentsentinel", stories="US-22,US-35")
    setup_board.sync_dry_run(args)
    out = capsys.readouterr().out
    assert "update #36   US-22" in out
    assert "status unchanged" in out
    assert "create       US-35" in out
    assert "update #8    F-08" in out
