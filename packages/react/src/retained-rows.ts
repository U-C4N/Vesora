import type {StreamState} from '@vesora/core';

type Window = Record<string, StreamState>;
type Range = [start: number, end: number];
interface Epoch<Row> {
  ids: Set<string>;
  rows: Map<number, Row>;
  ranges: Range[];
}

/** Application rows remain available to live, pending and displayed frames.
 * All series created in the same epoch share the same sequence-to-row map. */
export class RetainedRows<Row extends object> {
  private epochs: Epoch<Row>[] = [];
  private windows: Record<'live'|'pending'|'displayed', Window> = {live:{}, pending:{}, displayed:{}};

  replace(rows: readonly Row[], streams: Window): void {
    const states = Object.values(streams);
    if (states.length) {
      const epoch: Epoch<Row> = {ids: new Set(states.map(state => state.streamId)), rows: new Map(), ranges: []};
      this.epochs.push(epoch);
      this.store(epoch, rows, states[0]);
    }
    this.windows.live = streams;
    this.prune();
  }

  append(rows: readonly Row[], before: StreamState, streams: Window): void {
    const epoch = this.epochs.find(value => value.ids.has(before.streamId));
    const after = Object.values(streams)[0];
    if (epoch && after && after.nextSequence > before.nextSequence) this.store(epoch, rows, after);
    this.windows.live = streams;
    this.prune();
  }

  private store(epoch: Epoch<Row>, rows: readonly Row[], state: StreamState): void {
    // An oversized batch contributes only its retained suffix.
    const count = Math.min(rows.length, state.retained);
    const first = state.nextSequence - count, offset = rows.length - count;
    for (let i = 0; i < count; i++) epoch.rows.set(first + i, rows[offset + i]);
  }

  pin(kind: 'pending'|'displayed', streams: Window): void {
    this.windows[kind] = streams;
    if (kind === 'displayed') this.windows.pending = {};
    this.prune();
  }

  row(streamId: string, sequence: number): Row|undefined {
    const visible = Object.values(this.windows).some(window => Object.values(window).some(state =>
      state.streamId === streamId && sequence >= state.nextSequence - state.retained && sequence < state.nextSequence));
    if (visible) return this.epochs.find(epoch => epoch.ids.has(streamId))?.rows.get(sequence);
  }

  liveRows(): readonly Row[] {
    const state = Object.values(this.windows.live)[0];
    const epoch = state && this.epochs.find(value => value.ids.has(state.streamId));
    if (!epoch) return [];
    const rows: Row[] = [];
    for (let i = state.nextSequence - state.retained; i < state.nextSequence; i++) {
      const row = epoch.rows.get(i);
      if (row !== undefined) rows.push(row);
    }
    return rows;
  }

  /** Number of retained references, for resource regression tests. */
  get retainedReferences(): number {return this.epochs.reduce((count, epoch) => count + epoch.rows.size, 0);}
  clear(): void {this.epochs = []; this.windows = {live:{}, pending:{}, displayed:{}};}

  private prune(): void {
    const states = Object.values(this.windows).flatMap(Object.values);
    this.epochs = this.epochs.filter(epoch => {
      const active = states.filter(state => epoch.ids.has(state.streamId));
      if (!active.length) return false;
      const ranges: Range[] = [];
      for (const state of active.sort((a,b) => (a.nextSequence-a.retained) - (b.nextSequence-b.retained))) {
        if (!state.retained) continue;
        const start = state.nextSequence - state.retained, last = ranges.at(-1);
        if (last && start <= last[1]) last[1] = Math.max(last[1], state.nextSequence);
        else ranges.push([start, state.nextSequence]);
      }
      // Subtract the new union from the old one. Unchanged rows and gaps
      // between a frozen and a live window are never visited.
      for (const [start, end] of epoch.ranges) {
        let cursor = start;
        for (const [keepStart, keepEnd] of ranges) {
          if (keepEnd <= cursor) continue;
          if (keepStart >= end) break;
          while (cursor < keepStart) epoch.rows.delete(cursor++);
          cursor = Math.max(cursor, keepEnd);
        }
        while (cursor < end) epoch.rows.delete(cursor++);
      }
      epoch.ranges = ranges;
      return true;
    });
  }
}
