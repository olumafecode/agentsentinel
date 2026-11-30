"""Run the evaluation notebooks and check their committed outputs (US-04.5).

A notebook here is committed with its outputs, so its numbers can be read on GitHub
without running anything. ``check`` runs it again and compares every text output
with the committed one, so a notebook cannot quietly drift from the model it
describes; ml/evaluation/tests/test_notebooks.py does the same in CI. Figures are
not compared, since their bytes differ between machines, but the numbers they draw
come from the same data as the tables.

What a library writes to stderr while a notebook runs, such as Matplotlib's notice
that it is building its font cache on a new machine, depends on the machine and not
on the results. It is neither saved nor compared. An error in a cell is still shown
and still fails the check.
"""

import warnings
from collections.abc import Iterator
from pathlib import Path

import nbformat
from nbclient import NotebookClient
from nbformat import NotebookNode

HERE = Path(__file__).resolve().parent
RISK_MODEL_NOTEBOOK = HERE / "risk-model-validation.ipynb"
NOTEBOOKS = (RISK_MODEL_NOTEBOOK,)

TIMEOUT_SECONDS = 600
KERNEL = "python3"
FIGURE = "[figure]"
"""What a figure's output is compared as."""


def read(path: Path) -> NotebookNode:
    return nbformat.read(path, as_version=4)


def execute(path: Path) -> NotebookNode:
    """Run every cell of the notebook at ``path`` in a fresh kernel, in its folder."""
    notebook = read(path)
    client = NotebookClient(
        notebook,
        timeout=TIMEOUT_SECONDS,
        kernel_name=KERNEL,
        record_timing=False,
        resources={"metadata": {"path": str(path.parent)}},
    )
    with warnings.catch_warnings():
        # On Windows, pyzmq notes that it runs a selector thread for the Proactor
        # event loop. That is how it is meant to work there, so the note is dropped.
        warnings.filterwarnings(
            "ignore",
            message="Proactor event loop does not implement add_reader",
            category=RuntimeWarning,
        )
        client.execute()
    for cell in notebook.cells:
        if cell.cell_type == "code":
            cell.outputs = [output for output in cell.outputs if not _stderr(output)]
    # Only the language matters; the Python version would differ between machines.
    notebook.metadata["language_info"] = {"name": "python"}
    return notebook


def write(notebook: NotebookNode, path: Path) -> None:
    nbformat.validate(notebook)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        nbformat.write(notebook, handle)


def text_outputs(notebook: NotebookNode) -> list[list[str]]:
    """Each code cell's outputs as text, in order. A figure counts as FIGURE."""
    return [list(_texts(cell)) for cell in notebook.cells if cell.cell_type == "code"]


def differences(committed: NotebookNode, fresh: NotebookNode) -> list[str]:
    """Where a fresh run's outputs differ from the committed ones; empty if nowhere."""
    old, new = text_outputs(committed), text_outputs(fresh)
    if len(old) != len(new):
        return [f"the notebook has {len(new)} code cells; the committed one {len(old)}"]
    found = []
    for number, (before, after) in enumerate(zip(old, new, strict=True), start=1):
        if before != after:
            found.append(
                f"code cell {number} shows {_preview(after)}; the committed notebook "
                f"shows {_preview(before)}"
            )
    return found


def errors(notebook: NotebookNode) -> list[str]:
    """The error each failed code cell shows, if any did."""
    return [
        f"{output.ename}: {output.evalue}"
        for cell in notebook.cells
        if cell.cell_type == "code"
        for output in cell.outputs
        if output.output_type == "error"
    ]


def _stderr(output: NotebookNode) -> bool:
    return output.output_type == "stream" and output.name == "stderr"


def _texts(cell: NotebookNode) -> Iterator[str]:
    for output in cell.outputs:
        kind = output.output_type
        if _stderr(output):
            continue
        if kind == "stream":
            yield output.text
        elif kind == "error":
            yield f"{output.ename}: {output.evalue}"
        elif "image/png" in output.data:
            yield FIGURE
        elif "text/markdown" in output.data:
            yield output.data["text/markdown"]
        else:
            yield output.data.get("text/plain", "")


def _preview(texts: list[str]) -> str:
    joined = " ".join(" ".join(texts).split())
    return repr(joined[:120] + ("..." if len(joined) > 120 else ""))
