import pytest

import vesora as vs


@pytest.mark.parametrize(("origin", "step"), [(0, 1e-16), (1e15, 0.25)])
def test_roundoff_allowance_does_not_hide_a_skipped_hop(origin, step):
    fig = vs.Figure()
    layer = fig.spectrogram([origin, origin+step, origin+2*step], [10], [[1], [2], [3]], max_rows=1)
    with pytest.raises(ValueError, match="cadence"):
        layer.append_rows([origin+4*step], [[4]])
    layer.append_rows([origin+3*step], [[4]])
    fig.close()


def test_capacity_one_preserves_cadence_and_rejects_gaps_atomically():
    fig = vs.Figure()
    layer = fig.spectrogram([0, 1, 2], [10], [[1], [2], [3]], max_rows=1)
    before = fig._frozen_transfer()
    with pytest.raises(ValueError, match="cadence"):
        layer.append_rows([40], [[4]])
    assert fig._frozen_transfer() == before
    assert before[0]["figure"]["layers"][0]["spectrogramTimeStep"] == 1
    layer.append_rows([3, 4], [[float("nan")], [5]])
    fig.close()


def test_first_two_rows_establish_cadence_and_replacing_times_starts_a_new_one():
    fig = vs.Figure()
    layer = fig.spectrogram([], [10], [], max_rows=2)
    layer.append_rows([10], [[1]])
    layer.append_rows([12], [[2]])
    layer.set_options(max_rows=1)
    layer.set_data(z=[[7]])
    with pytest.raises(ValueError, match="cadence"):
        layer.append_rows([13], [[2]])
    layer.append_rows([14], [[3]])
    layer.set_data(y=[0], z=[[0]])
    layer.append_rows([5], [[1]])
    with pytest.raises(ValueError, match="cadence"):
        layer.append_rows([7], [[2]])
    layer.append_rows([10], [[2]])
    assert fig.snapshot()["figure"]["layers"][0]["spectrogramTimeStep"] == 5
    fig.close()
