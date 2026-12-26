const { test } = require('node:test');
const assert = require('node:assert/strict');
const { board } = require('../frontend/html/js/ranking.js');

const events = ['alert', 'muni', 'alert', 'air', 'traffic', 'alert', 'alert'].map((kind, i) => ({
  kind, key: String(i), sent: 10 + i, end: Date.now() + 3600000, local: true,
  detail: 'different ' + i, title: 'different ' + i
}));

test('the server owns grouping, order, and overflow, including air placement', () => {
  const result = board(events, { groups: [[3], [0, 2], [4], [1]], overflow: [[5], [6]] });
  assert.deepEqual(result.groups, [[events[3]], [events[0], events[2]], [events[4]], [events[1]]]);
  assert.deepEqual(result.overflow, [[events[5]], [events[6]]]);
});

test('honor intentionally empty and short selections', () => {
  assert.deepEqual(board(events, { groups: [] }).groups, []);
  assert.deepEqual(board(events, { groups: [[1]] }).groups, [[events[1]]]);
});

test('older servers keep the four-tile browser fallback', () => {
  assert.equal(board(events).groups.length, 4);
  assert.deepEqual(board(events).overflow, []);
});

const { cardLocation, frontCopy, frontTiming, detailTiming, pollVisible } = require('../frontend/html/js/live.js');
test('visible dashboard polls, hidden tabs stop and returning resumes immediately', async () => {
  let listener, scheduled, calls = 0;
  const doc = { hidden: false, addEventListener: (_, fn) => { listener = fn; } };
  const task = async () => ++calls === 1 ? 5000 : 60000;
  const schedule = (fn, delay) => { scheduled = { fn, delay }; return 1; };
  const cancel = () => { scheduled = undefined; };
  await pollVisible(task, doc, schedule, cancel);
  assert.equal(calls, 1);
  assert.equal(scheduled.delay, 5000);
  await scheduled.fn();
  assert.equal(calls, 2);
  assert.equal(scheduled.delay, 60000);
  doc.hidden = true;
  listener();
  assert.equal(scheduled, undefined);
  assert.equal(calls, 2);
  doc.hidden = false;
  listener();
  await Promise.resolve();
  assert.equal(calls, 3);
  assert.equal(scheduled.delay, 60000);
});
test('changing ranking preference during a request queues an immediate refresh', async () => {
  let change, release, scheduled, calls = 0;
  const doc = { hidden: false, addEventListener() {} };
  const target = { addEventListener: (_, fn) => { change = fn; } };
  const task = () => ++calls === 1 ? new Promise(resolve => { release = resolve; }) : 60000;
  const schedule = (fn, delay) => { scheduled = { fn, delay }; return 1; };
  const cancel = () => { scheduled = undefined; };
  const initial = pollVisible(task, doc, schedule, cancel, target);
  change();
  assert.equal(calls, 1);
  release(60000);
  await initial;
  assert.equal(scheduled.delay, 0);
  await scheduled.fn();
  assert.equal(calls, 2);
  assert.equal(scheduled.delay, 60000);
  await change();
  assert.equal(calls, 3);
});
test('one flood front names each county once and keeps individual reports intact', () => {
  const lead = { kind: 'traffic', title: 'US-101 N · Flood', floodRoute: 'US-101',
    summary: 'CHP : Left lane affected in Millbrae', area: 'San Mateo', source: '511 Traffic' };
  const group = [lead, { ...lead, area: 'Marin' }, { ...lead, area: 'San Mateo County' }];
  assert.deepEqual(frontCopy(lead, group),
    ['US-101 Flooding', 'Left lane affected in Millbrae']);
  assert.equal(cardLocation(lead, group), 'Marin County · San Mateo County');
  assert.deepEqual(frontCopy(lead), ['US-101 N · Flood', 'Left lane affected in Millbrae']);
});
test('shorten exact Muni shuttle announcements while preserving the original detail and dates', () => {
  const title = 'Bus shuttles providing F Line service all day today.';
  const alert = { kind: 'muni', title, summary: '', detail: title };
  assert.deepEqual(frontCopy(alert), ['F Line bus shuttles', 'Buses provide service all day.']);
  assert.equal(alert.detail, title);
  assert.deepEqual(frontCopy({ ...alert, summary: 'Board at Jones' }), [title, 'Board at Jones']);
});
test('format weather and traffic excerpts without modifying original bulletins', () => {
  assert.deepEqual(frontCopy({ kind: 'alert', title: 'Flood', summary: 'significant flooding' }),
    ['Flood', 'Significant flooding']);
  assert.deepEqual(frontCopy({ kind: 'traffic', title: 'I-80 · Fog', summary: 'CHP : Fog on I-80' }),
    ['I-80 · Fog', 'Fog on I-80']);
});

test('every card footer uses timing, including open-ended and synthetic events', () => {
  const sent = Date.UTC(2026, 11, 26, 0);
  const end = sent + 3 * 3600000;
  const planned = { kind: 'alert', start: sent, end, planned: true, sent: sent - 3600000 };
  assert.equal(frontTiming([planned]), 'Starts Dec 25, 4:00 PM');
  assert.equal(frontTiming([{ ...planned, planned: false }]), 'Until Dec 25, 7:00 PM');
  const traffic = { kind: 'traffic', openEnded: true, sent, end, source: '511 Traffic' };
  assert.equal(frontTiming([traffic]), 'Reported Dec 25, 4:00 PM');
  assert.equal(detailTiming(traffic), 'Reported Dec 25, 4:00 PM');
  assert.equal(frontTiming([{ ...traffic, syntheticSent: true }], { Traffic: { checked: end } }),
    'Checked Dec 25, 7:00 PM');
  const muni = { kind: 'muni', openEnded: true, start: sent, end, syntheticSent: true, sent };
  assert.equal(frontTiming([muni]), 'Since Dec 25, 4:00 PM');
  assert.equal(frontTiming([{ ...muni, start: 0 }]), 'Time unavailable');
  assert.equal(frontTiming([{ kind: 'air', openEnded: true, sent, end }]), 'Measured Dec 25, 4:00 PM');
  assert.equal(detailTiming(planned), 'Starts Dec 25, 4:00 PM · Until Dec 25, 7:00 PM · Issued Dec 25, 3:00 PM');
  const flood = { ...traffic, floodRoute: 'US-101' };
  assert.equal(frontTiming([flood, { ...flood, sent: end }, { ...flood, sent: end + 1, syntheticSent: true }]),
    'Latest report Dec 25, 7:00 PM');
});
