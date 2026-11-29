"""Fixtures for the training tests: the split files and one training run.

The splits are rebuilt from the seed into a temporary folder, without the test split,
so every test here also shows that training never needs it. Training runs once per
test session; it takes a few seconds.
"""

import pytest

from data.synthetic.dataset import generate
from data.synthetic.dataset.files import write_splits
from data.synthetic.models import DatasetSplit, LabelledActionEvent
from ml.training.risk.train import train


@pytest.fixture(scope="session")
def dataset():
    return generate()


@pytest.fixture(scope="session")
def split_files(dataset, tmp_path_factory):
    folder = tmp_path_factory.mktemp("splits")
    written = write_splits(dataset, folder)
    written[DatasetSplit.TEST.value].unlink()
    return folder


@pytest.fixture(scope="session")
def trained(split_files):
    return train(split_files)


@pytest.fixture(scope="session")
def events(dataset):
    """Every event as a LabelledActionEvent, by split."""
    return {
        split: [
            LabelledActionEvent.model_validate(dict(event.row))
            for event in dataset.split(split)
        ]
        for split in DatasetSplit
    }
