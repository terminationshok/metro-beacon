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

const { frontCopy } = require('../frontend/html/js/live.js');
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
