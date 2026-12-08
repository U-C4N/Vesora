import {test, expect} from '@playwright/test';

test('event layers share lane positions, tick labels, hover and brush membership after snapshot import', async ({page}) => {
  await page.goto('/tests/browser/advanced-harness.html');
  await page.waitForFunction(() => window.loaded);
  await page.evaluate(async () => {
    const original = core.figure({width: 800, height: 420});
    const first = original.eventTimeline([{start: 0, end: 1, lane: 'Acquire', id: 'a'}]);
    const second = original.eventTimeline([
      {start: 0, end: 1, lane: 'Readout', id: 'b'},
      {start: 2, end: 3, lane: 'Acquire', id: 'c'},
    ]);
    const restored = core.figure();
    restored.applySnapshot(original.snapshot(), new Map(
      [...original.registry.entries()].map(([id, entry]) => [id, entry.values.slice().buffer]),
    ));
    original.close();
    window.firstId = first.id;
    window.secondId = second.id;
    window.group = core.linkObservations(restored, {
      datasetId: 'run', rowIds: ['b', 'c'], members: [{layerId: second.id}],
    });
    window.tickLabels = [];
    const fillText = CanvasRenderingContext2D.prototype.fillText;
    CanvasRenderingContext2D.prototype.fillText = function(label, ...args) {
      window.tickLabels.push(label);
      return fillText.call(this, label, ...args);
    };
    await window.mount(restored);
  });
  expect(await page.evaluate(() => [...new Set(tickLabels.filter(label => ['Acquire', 'Readout'].includes(label)))].sort())).toEqual(['Acquire', 'Readout']);
  const hover = async (x, y, eventId, lane) => {
    await page.mouse.move(...await page.evaluate(([x, y]) => screenPoint(x, y), [x, y]));
    await expect.poll(() => page.evaluate(() => events.hover.at(-1))).toMatchObject({eventId, lane});
  };
  await hover(.5, 1, 'b', 'Readout');
  await hover(.5, 0, 'a', 'Acquire');
  await hover(2.5, 0, 'c', 'Acquire');
  const [a, b] = await page.evaluate(() => [screenPoint(.2, .9), screenPoint(.8, 1.1)]);
  await page.keyboard.down('Shift');
  await page.mouse.move(...a);
  await page.mouse.down();
  await page.mouse.move(...b, {steps: 4});
  await page.mouse.up();
  await page.keyboard.up('Shift');
  await expect.poll(() => page.evaluate(() => group.query().ids)).toEqual(['b']);
  const selected = await page.evaluate(() => {
    group.selectBounds(secondId, {x: [2.1, 2.9], y: [-.1, .1]});
    return group.query().ids;
  });
  expect(selected).toEqual(['c']);
  await page.evaluate(async () => {
    fig.updateVisibility(fig.spec.layers.find(layer => layer.id === firstId), false);
    await fig.ready();
  });
  await hover(.5, 1, 'b', 'Readout');
  await page.evaluate(async () => {
    fig.removeLayer(firstId);
    await fig.ready();
  });
  await hover(.5, 0, 'b', 'Readout');
  await hover(2.5, 1, 'c', 'Acquire');
  const numericBounds = await page.evaluate(async () => {
    fig.updateVisibility(fig.spec.layers.find(layer => layer.id === secondId), false);
    fig.plot([0, 1], [20, 25]);
    await fig.ready();
    return fig.view.panels[0].bounds.y;
  });
  expect(numericBounds[0]).toBeLessThan(20);
  expect(numericBounds[1]).toBeGreaterThan(25);
});
