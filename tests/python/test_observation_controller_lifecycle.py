import pytest
import vesora as vs


def link(fig, layer, id=None):
    return fig.link_observations(id=id, dataset_id="trial", row_ids=["a", "b"], members=[layer])


def test_default_id_after_removing_first_group():
    fig = vs.Figure()
    first = link(fig, fig.scatter([0, 1], [2, 3]))
    second = link(fig, fig.scatter([0, 1], [2, 3]))
    first.dispose()
    following = link(fig, fig.scatter([0, 1], [2, 3]))
    assert following.id != second.id
    second.select_ids(["a"])
    assert second.query()["ids"] == ["a"]
    assert not following.query()["active"]
    fig.close()


def test_reuse_isolates_events_revisions_and_disposal():
    fig = vs.Figure()
    layer = fig.scatter([0, 1], [2, 3])
    old = link(fig, layer, "same")
    revision = old.query()["revision"]
    fig.set_observation_groups([])
    replacement = link(fig, layer, "same")
    with pytest.raises(RuntimeError, match="STALE|removed|disposed"):
        old.query()
    with pytest.raises(RuntimeError, match="STALE|removed|disposed"):
        old.clear()
    with pytest.raises(RuntimeError, match="STALE"):
        replacement.query(revision=revision)
    fig._emit("selection", {"kind":"points", "layerId":layer.id, "indices":[1], "count":1, "truncated":False})
    assert fig.snapshot()["figure"]["observationGroups"][0]["sequence"] == 1
    old.dispose()
    assert replacement.query()["ids"] == ["b"]
    replacement.dispose()
    fig.close()


def test_preserves_selection_edits_and_detaches_from_replaced_dictionary():
    fig = vs.Figure()
    old = link(fig, fig.scatter([0, 1], [2, 3]))
    groups = fig.snapshot()["figure"]["observationGroups"]
    groups[0].update(selectedIds=["b"], sequence=1)
    fig.set_observation_groups(groups)
    assert old.query()["ids"] == ["b"]
    groups[0]["members"][0]["rowIds"].reverse()
    fig.set_observation_groups(groups)
    with pytest.raises(RuntimeError, match="STALE|removed"):
        old.query()
    old.dispose()
    assert fig.snapshot()["figure"]["observationGroups"] == groups
    fig.close()


def test_layer_removal_releases_selection_listener_and_invalid_edit_keeps_owner():
    fig = vs.Figure()
    layer = fig.scatter([0, 1], [2, 3])
    old = link(fig, layer, "named")
    layer.remove()
    assert len(fig._events["selection"]) == 0
    replacement = link(fig, fig.scatter([1, 2], [3, 4]), "named")
    invalid = fig.snapshot()["figure"]["observationGroups"]
    invalid[0]["rowIds"].pop()
    with pytest.raises(ValueError):
        fig.set_observation_groups(invalid)
    old.dispose()
    replacement.select_ids(["b"])
    assert replacement.query()["ids"] == ["b"]
    fig.close()
    assert len(fig._events["selection"]) == 0
    replacement.dispose()


def test_creation_listener_can_replace_the_group_before_constructor_returns():
    fig = vs.Figure()
    layer = fig.scatter([0, 1], [2, 3])
    replacement = []

    def replace():
        fig._listeners.remove(replace)
        fig.set_observation_groups([])
        replacement.append(link(fig, layer, "named"))

    fig._listeners.append(replace)
    old = link(fig, layer, "named")
    with pytest.raises(RuntimeError, match="STALE"):
        old.clear()
    old.dispose()
    assert replacement[0].query()["ids"] == ["a", "b"]
    assert len(fig._events["selection"]) == 1
    fig.close()
