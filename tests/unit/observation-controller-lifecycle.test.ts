import {describe, expect, it} from 'vitest';
import {linkObservations} from '../../packages/core/src/analysis';
import {Figure, type Layer} from '../../packages/core/src/figure';

function link(fig: Figure, layer: Layer, id?: string) {
  return linkObservations(fig, {id, datasetId: 'trial', rowIds: ['a', 'b'], members: [{layer}]});
}

describe('observation controller ownership', () => {
  it('chooses an unused default ID after removing the first of several groups', () => {
    const fig = new Figure();
    const first = link(fig, fig.scatter([0, 1], [2, 3]));
    const second = link(fig, fig.scatter([0, 1], [2, 3]));
    first.dispose();
    const next = link(fig, fig.scatter([0, 1], [2, 3]));
    expect(next.id).not.toBe(second.id);
    second.selectIds(['a']);
    expect(second.query().ids).toEqual(['a']);
    expect(next.query().active).toBe(false);
    fig.close();
  });

  it('isolates events, revisions and disposal when an explicit ID is reused', () => {
    const fig = new Figure(), layer = fig.scatter([0, 1], [2, 3]);
    const old = link(fig, layer, 'same'), revision = old.query().revision;
    fig.setObservationGroups([]);
    const replacement = link(fig, layer, 'same');
    expect(() => old.query()).toThrow(/STALE|removed|disposed/);
    expect(() => old.clear()).toThrow(/STALE|removed|disposed/);
    expect(() => replacement.query({revision})).toThrow(/STALE/);
    fig.emit('selection', {kind:'points', layerId:layer.id, indices:[1], count:1, truncated:false});
    expect(fig.spec.observationGroups![0].sequence).toBe(1);
    old.dispose();
    expect(replacement.query().ids).toEqual(['b']);
    replacement.dispose(); fig.close();
  });

  it('preserves selection edits and detaches from replaced dictionaries and imported scenes', () => {
    const fig = new Figure(), layer = fig.scatter([0, 1], [2, 3]);
    const old = link(fig, layer);
    const groups = structuredClone(fig.spec.observationGroups!);
    groups[0].selectedIds = ['b']; groups[0].sequence++;
    fig.setObservationGroups(groups);
    expect(old.query().ids).toEqual(['b']);
    groups[0].members[0].rowIds.reverse();
    fig.setObservationGroups(groups);
    expect(() => old.query()).toThrow(/STALE|removed/);
    old.dispose();
    expect(fig.spec.observationGroups![0].members[0].rowIds).toEqual(['b','a']);
    fig.setObservationGroups([]);
    const beforeImport = link(fig, layer);
    const scene = fig.snapshot(), buffers = new Map([...fig.registry.entries()].map(([id,e])=>[id,e.values.slice().buffer as ArrayBuffer]));
    fig.applySnapshot(scene, buffers);
    beforeImport.dispose();
    expect(fig.spec.observationGroups).toEqual(scene.figure.observationGroups);
    fig.close();
  });

  it('releases a removed layer owner and keeps the replacement after an invalid edit', () => {
    const fig = new Figure(), layer = fig.scatter([0, 1], [2, 3]);
    const old = link(fig, layer, 'named');
    layer.remove();
    const replacement = link(fig, fig.scatter([1, 2], [3, 4]), 'named');
    const invalid = structuredClone(fig.spec.observationGroups!);
    invalid[0].rowIds.pop();
    expect(() => fig.setObservationGroups(invalid)).toThrow();
    old.dispose();
    replacement.selectIds(['b']);
    expect(replacement.query().ids).toEqual(['b']);
    fig.close();
    replacement.dispose();
  });

  it('retains the replacement owner across synchronous figure change callbacks', () => {
    const fig = new Figure(), layer = fig.scatter([0, 1], [2, 3]);
    let replacement:ReturnType<typeof link>;
    const notify = fig.changed.bind(fig);
    fig.changed = () => {
      fig.changed = notify;
      notify();
      fig.setObservationGroups([]);
      replacement = link(fig, layer, 'named');
    };
    const old = link(fig, layer, 'named');
    expect(() => old.query()).toThrow(/STALE|removed/);
    old.dispose();
    expect(replacement!.query().ids).toEqual(['a','b']);
    fig.close();
  });
});
