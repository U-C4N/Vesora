import pytest

import vesora as vs


@pytest.mark.parametrize("shared", [False, True])
def test_timeline_bounds_use_panel_lanes_and_keep_shared_names_aligned(shared):
    fig = vs.subplots(1, 2, sharey=shared)
    try:
        fig.panel(0, 0).event_timeline([{"start": 0, "end": 1, "lane": "Acquire"}])
        panel = fig.panel(0, 1)
        first = panel.event_timeline([{"start": 0, "end": 1, "lane": "Prepare"}])
        second = panel.event_timeline([
            {"start": 0, "end": 1, "lane": "Measure"},
            {"start": 0, "end": 1, "lane": "Prepare"},
        ])
        group = fig.link_observations(dataset_id="run", row_ids=["m", "p"], members=[second])
        measure = 2 if shared else 1
        for y, row in [(measure, "m"), (measure - 1, "p")]:
            group.select_bounds(second.id, {"x": [.25, .75], "y": [y, y]})
            assert group.query()["ids"] == [row]
        first.set_visible(False)
        group.select_bounds(second.id, {"x": [.25, .75], "y": [measure, measure]})
        assert group.query()["ids"] == ["m"]
        first.remove()
        group.select_bounds(second.id, {"x": [.25, .75], "y": [measure - 1, measure - 1]})
        assert group.query()["ids"] == ["m"]
    finally:
        fig.close()
