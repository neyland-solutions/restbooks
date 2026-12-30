// The Better pages' arithmetic (static/better/figures.js), run by Node's own test runner from tests/test_better_view.py.
import test from 'node:test';
import assert from 'node:assert/strict';
import { addMonths, axisLabel, change, chooseMonth, scale, tree, whole } from './figures.mjs';

test('months cross the year both ways', () => {
  assert.equal(addMonths('2026-01', -1), '2025-12');
  assert.equal(addMonths('2026-11', -11), '2025-12');
  assert.equal(addMonths('2026-12', 1), '2027-01');
});

test('the month shown: asked for, else kept, else the last to end; never the future', () => {
  assert.equal(chooseMonth('2026-03', null, '2026-12-30'), '2026-03');
  assert.equal(chooseMonth('2026-12', null, '2026-12-30'), '2026-12');
  assert.equal(chooseMonth('2027-01', '2026-05', '2026-12-30'), '2026-05');
  for (const bad of [undefined, '', '2026-13', 'March', '2026-3']) assert.equal(chooseMonth(bad, null, '2027-01-04'), '2026-12');
});

test('a move reads as a percentage only when it means one', () => {
  assert.deepEqual(change(11000, 10000), { dir: 1, text: '10%' });
  assert.deepEqual(change(0, 10000), { dir: -1, text: '100%' });
  assert.deepEqual(change(10001, 10000), { dir: 1, text: 'under 1%' });
  assert.deepEqual(change(500, 500), { dir: 0, text: 'No change' });
  assert.deepEqual(change(20000, -50000), { dir: 1, text: '$700' });        // a loss turned into income
  assert.deepEqual(change(-20000, 50000), { dir: -1, text: '$700' });
  assert.deepEqual(change(50000, 0), { dir: 1, text: '$500' });
  assert.deepEqual(change(5000000, 100), { dir: 1, text: '$49,999' });      // not 4,999,900%
  assert.deepEqual(change(30, 0), { dir: 1, text: 'under $1' });
});

test('whole dollars never show a minus zero', () => {
  assert.equal(whole(-40), '$0');
  assert.equal(whole(-123456), '-$1,235');
});

test('the scale holds every value, zero included, on round steps', () => {
  assert.equal(scale([0, 0]), null);
  for (const values of [[4200000, 211550], [-178766, 421234], [-500, -90000], [1, 0], [987654321, -3]]) {
    const s = scale(values);
    assert.ok(s.top >= Math.max(0, ...values) && s.bottom <= Math.min(0, ...values), String(values));
    assert.ok(Math.abs(s.top / s.step - Math.round(s.top / s.step)) < 1e-9 && s.step >= 100 && (s.top - s.bottom) / s.step <= 6);
  }
  assert.equal(axisLabel(0, 1000000), '$0');
  assert.equal(axisLabel(1250000, 250000), '$12.5K');
  assert.equal(axisLabel(-250000, 250000), '-$2.5K');
  assert.equal(axisLabel(250000000, 50000000), '$2.5M');
  assert.equal(axisLabel(50000, 10000), '$500');
});

test('sub-accounts roll into their parent, which keeps what posted to it directly', () => {
  const nodes = tree([
    { account: 'Payroll', account_id: 'p', cents: [100, 5] }, { account: 'Payroll:Wages', account_id: 'w', cents: [1000, 50] },
    { account: 'Payroll:Wages:Bonus', account_id: 'b', cents: [10, 0] }, { account: 'Rent', account_id: 'r', cents: [7, 7] },
    { account: 'Office:Paper', account_id: 'o', cents: [3, 0] },
  ]);
  assert.deepEqual(nodes.map((n) => [n.name, n.cents, n.own]), [['Payroll', [1110, 55], [100, 5]], ['Rent', [7, 7], [7, 7]], ['Office', [3, 0], null]]);
  assert.deepEqual([nodes[0].children[0].cents, nodes[0].children[0].own, nodes[0].children[0].children[0].id], [[1010, 50], [1000, 50], 'b']);
});
