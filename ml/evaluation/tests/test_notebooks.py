"""The evaluation notebooks show what they compute (US-04.5).

Each notebook runs in a fresh kernel and its text outputs are compared with the
committed ones, as 'py -m ml.evaluation check' does. A notebook whose tables no
longer match the model fails here until it is run again and committed.
"""

import nbformat
import pytest
from nbformat.v4 import new_code_cell, new_notebook, new_output

from ml.evaluation.notebooks import (
    FIGURE,
    NOTEBOOKS,
    differences,
    errors,
    execute,
    read,
    text_outputs,
)


@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda path: path.name)
def test_the_committed_notebook_shows_what_it_computes_now(path):
    fresh = execute(path)

    assert errors(fresh) == []
    assert differences(read(path), fresh) == []


@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda path: path.name)
def test_the_notebook_is_committed_after_a_full_run(path):
    committed = read(path)
    code = [cell for cell in committed.cells if cell.cell_type == "code"]

    assert [cell.execution_count for cell in code] == list(range(1, len(code) + 1))
    assert errors(committed) == []
    assert committed.metadata["language_info"] == {"name": "python"}


def notebook(*outputs):
    return new_notebook(cells=[new_code_cell("x", outputs=list(outputs))])


def stream(text):
    return new_output("stream", name="stdout", text=text)


def figure(png):
    return new_output("display_data", data={"image/png": png, "text/plain": "<Figure>"})


def table(text):
    return new_output(
        "display_data", data={"text/markdown": text, "text/plain": "<Markdown>"}
    )


def test_a_changed_number_is_reported_with_its_cell():
    found = differences(notebook(table("| 0.25 |")), notebook(table("| 0.26 |")))

    assert found == [
        "code cell 1 shows '| 0.26 |'; the committed notebook shows '| 0.25 |'"
    ]


def test_a_figure_is_compared_only_as_a_figure():
    committed = notebook(stream("done\n"), figure("aGVsbG8="))
    fresh = notebook(stream("done\n"), figure("d29ybGQ="))

    assert text_outputs(fresh) == [["done\n", FIGURE]]
    assert differences(committed, fresh) == []


def test_a_notice_on_stderr_is_not_compared():
    notice = new_output(
        "stream",
        name="stderr",
        text="Matplotlib is building the font cache; this may take a moment.\n",
    )

    assert (
        differences(notebook(stream("done\n")), notebook(notice, stream("done\n")))
        == []
    )


def test_a_notice_on_stderr_is_not_kept_from_a_run(tmp_path):
    path = tmp_path / "notice.ipynb"
    cell = new_code_cell(
        'import sys\nprint("a notice", file=sys.stderr, flush=True)\nprint("done")'
    )
    nbformat.write(new_notebook(cells=[cell]), path)

    fresh = execute(path)

    assert [output.output_type for output in fresh.cells[0].outputs] == ["stream"]
    assert text_outputs(fresh) == [["done\n"]]


def test_a_notebook_with_another_number_of_cells_is_reported():
    longer = new_notebook(cells=[new_code_cell("x"), new_code_cell("y")])

    assert differences(notebook(), longer) == [
        "the notebook has 2 code cells; the committed one 1"
    ]


def test_an_error_in_a_cell_is_reported():
    failed = notebook(
        new_output("error", ename="ValueError", evalue="no model", traceback=[])
    )

    assert errors(failed) == ["ValueError: no model"]
