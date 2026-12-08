import {test, expect} from '@playwright/test';

test('Tab reaches the x range and arrow keys adjust shared axes and announce both endpoints', async ({page}) => {
  await page.goto('/tests/browser/harness.html');
  await page.evaluate(async () => {
    const {subplots} = await import('/packages/core/dist/runtime.js');
    const {mountViewer} = await import('/packages/core/dist/viewer.js');
    const fig = subplots({rows: 2, cols: 1, shareX: true, height: 400});
    fig.panel(0, 0).plot([0, 50], [2, 3]);
    fig.panel(1, 0).plot([50, 100], [4, 5]);
    const viewer = mountViewer(fig, document.querySelector('#chart'));
    await fig.ready();
    window.rangeFixture = {fig, viewer};
  });
  const range = page.getByRole('slider', {name: 'Visible x range', exact: true});
  await page.getByRole('group', {name: /^Plot controls/}).focus();
  await page.keyboard.press('Tab');
  await expect(range).toBeFocused();
  const expectRange = async (start, end) => {
    await expect(range).toHaveAttribute('aria-valuetext', `${start} to ${end}`);
    await expect(range).toHaveAccessibleDescription(new RegExp(`^${start} to ${end}\\. Left and Right pan\\.`));
    expect(Number(await range.getAttribute('aria-valuenow'))).toBeCloseTo(start);
    for (const bounds of await page.evaluate(() => window.rangeFixture.fig.panelEntries().map(({view}) => view.xDomain))) {
      expect(bounds[0]).toBeCloseTo(start);
      expect(bounds[1]).toBeCloseTo(end);
    }
  };
  await page.keyboard.press('ArrowUp');
  await expectRange(25, 75);
  await page.keyboard.press('ArrowRight');
  await expectRange(30, 80);
  await page.keyboard.press('ArrowLeft');
  await expectRange(25, 75);
  await page.keyboard.press('End');
  await expectRange(50, 100);
  await page.keyboard.press('ArrowRight');
  await expectRange(50, 100);
  await page.keyboard.press('Home');
  await expectRange(0, 50);
  await page.keyboard.press('ArrowDown');
  await expectRange(0, 100);
  await page.keyboard.press('Escape');
  await expect.poll(() => page.evaluate(() => window.rangeFixture.fig.panelEntries().every(({view}) => view.xDomain === undefined))).toBe(true);
  await expect(range).toBeFocused();
  await page.keyboard.press('Tab');
  await expect(range).not.toBeFocused();
  await page.evaluate(() => { window.rangeFixture.viewer.dispose(); window.rangeFixture.fig.close(); });
});

test('keyboard range edits stay on the frozen time axis of the eligible panel', async ({page}) => {
  await page.goto('/tests/browser/harness.html');
  const origin = Date.UTC(2025, 0, 1);
  await page.evaluate(async origin => {
    const {subplots} = await import('/packages/core/dist/runtime.js');
    const {mountViewer} = await import('/packages/core/dist/viewer.js');
    const fig = subplots({rows: 1, cols: 2});
    fig.panel(0, 0).scatter([0, 1], [0, 1]);
    const panel = fig.panel(0, 1);
    panel.setView({xScale: 'time', xFormat: {kind: 'date', locale: 'en-GB', options: {hour: '2-digit', minute: '2-digit', second: '2-digit'}}});
    panel.plot([origin, origin + 80_000], [0, 1]);
    const viewer = mountViewer(fig, document.querySelector('#chart'));
    await fig.ready();
    fig.freezeInspection();
    panel.setView({xDomain: [origin + 40_000, origin + 80_000]});
    window.frozenRange = {fig, panel, viewer};
  }, origin);
  const range = page.getByRole('slider', {name: 'Visible x range'});
  await range.focus();
  await page.keyboard.press('ArrowUp');
  await expect(range).toHaveAttribute('aria-valuenow', String(origin + 20_000));
  await expect(range).toHaveAttribute('aria-valuetext', /00:00:20.* to .*00:01:00/);
  const state = await page.evaluate(() => {
    const {fig, panel} = window.frozenRange;
    return {main: fig.getInspectionView('main').xDomain, frozen: fig.getInspectionView(panel.id).xDomain, live: fig.panelView(panel.id).xDomain};
  });
  expect(state.main).toBeUndefined();
  expect(state.frozen).toEqual([origin + 20_000, origin + 60_000]);
  expect(state.live).toEqual([origin + 40_000, origin + 80_000]);
  await page.evaluate(() => window.frozenRange.fig.resumeLive());
  await expect(range).toHaveAttribute('aria-valuenow', String(origin + 40_000));
  await page.evaluate(() => { window.frozenRange.viewer.dispose(); window.frozenRange.fig.close(); });
});
