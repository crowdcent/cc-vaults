import pytest
from helpers import install_sim


@pytest.fixture
def sim():
    sim = install_sim()
    yield sim
    sim.close()
