import {describe, expect, it} from 'vitest';
import {figure} from '../../packages/core/src/figure';

describe('retained spectrogram cadence', () => {
  it.each([[0, 1e-16], [1e15, 0.25]])('detects a skipped hop for origin %s and step %s', async (origin, step) => {
    const fig = figure();
    const layer = fig.spectrogram([origin, origin+step, origin+2*step], [10], [[1], [2], [3]], {maxRows: 1});
    await expect(layer.appendRows([origin+4*step], [[4]])).rejects.toThrow(/cadence/);
    await layer.appendRows([origin+3*step], [[4]]);
    fig.close();
  });

  it('rejects a gap after initial eviction without changing data or stream state', async () => {
    const fig = figure();
    const layer = fig.spectrogram([0, 1, 2], [10], [[1], [2], [3]], {maxRows: 1});
    const before = fig.snapshot(), state = fig.getStreamingState(layer.id);
    await expect(layer.appendRows([40], [[4]])).rejects.toThrow(/cadence/);
    expect(fig.snapshot()).toEqual(before);
    expect(fig.getStreamingState(layer.id)).toEqual(state);
    expect(Array.from(fig.registry.get(layer.spec.data.z).values)).toEqual([3]);
    await layer.appendRows([3, 4], [[NaN], [5]]);
    fig.close();
  });

  it('learns from single appends, keeps the step across a resize and value edits, and resets it for new times', async () => {
    const fig = figure();
    const layer = fig.spectrogram([], [10], [], {maxRows: 2});
    await layer.appendRows([10], [[1]]);
    await layer.appendRows([12], [[2]]);
    layer.setOptions({maxRows: 1});
    layer.setData({z: [[7]]});
    await expect(layer.appendRows([13], [[2]])).rejects.toThrow(/cadence/);
    await layer.appendRows([14], [[3]]);
    layer.setData({y: [0], z: [[0]]});
    await layer.appendRows([5], [[1]]);
    await expect(layer.appendRows([7], [[2]])).rejects.toThrow(/cadence/);
    await layer.appendRows([10], [[2]]);
    fig.close();
  });

  it('restores known cadence from snapshots and learns from the next timestamp in older single-row scenes', async () => {
    const fig = figure();
    const layer = fig.spectrogram([0, 1, 2], [10], [[1], [2], [3]], {maxRows: 1});
    const snapshot = fig.snapshot(), restored = figure();
    const buffers = new Map(Array.from(fig.registry.entries(), ([id, entry]) =>
      [id, entry.values.slice().buffer as ArrayBuffer]));
    restored.applySnapshot(snapshot, buffers);
    await expect(restored.appendSpectrogramRows(layer.id, [40], [[4]])).rejects.toThrow(/cadence/);
    const legacy = structuredClone(snapshot);
    delete legacy.figure.layers[0].spectrogramTimeStep;
    restored.applySnapshot(legacy, buffers);
    await restored.appendSpectrogramRows(layer.id, [40], [[4]]);
    await expect(restored.appendSpectrogramRows(layer.id, [41], [[5]])).rejects.toThrow(/cadence/);
    await restored.appendSpectrogramRows(layer.id, [78], [[5]]);
    const invalid = structuredClone(snapshot);
    invalid.figure.layers[0].spectrogramTimeStep = -1;
    const before = restored.snapshot();
    expect(() => restored.applySnapshot(invalid, buffers)).toThrow(/cadence/);
    expect(restored.snapshot()).toEqual(before);
    restored.close();
    fig.close();
  });
});
