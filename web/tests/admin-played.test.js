import assert from 'node:assert/strict';
import {test} from 'node:test';
import {dayStart, lastDays, playsPath} from '../../web_admin/js/played.js';

const none = {channel: '', day: '', query: '', credited: false};

test('a day runs from local midnight to the next', () => {
    assert.equal(dayStart('2026-10-25', 0), new Date(2026, 9, 25).getTime());
    assert.equal(dayStart('2026-10-31', 1), new Date(2026, 10, 1).getTime());
});

test('the address carries only the filters that are set', () => {
    assert.equal(playsPath('plays', none, null), 'plays');
    assert.equal(playsPath('plays/csv', Object.assign({}, none, {channel: 'owr', credited: true}), null), 'plays/csv?channel=owr&credited=1');
    assert.equal(playsPath('plays', Object.assign({}, none, {query: 'a & b'}), '17:4'), 'plays?q=a+%26+b&after=17%3A4');
    assert.equal(playsPath('plays', Object.assign({}, none, {day: '2026-12-17'}), null),
        `plays?from=${dayStart('2026-12-17', 0)}&to=${dayStart('2026-12-17', 1)}`);
});

test('the days to choose from run back from today', () => {
    assert.deepEqual(lastDays(3, new Date(2026, 2, 1, 0, 30)), ['2026-03-01', '2026-02-28', '2026-02-27']);
    // No day is lost or doubled where the clocks change.
    const days = lastDays(91, new Date(2026, 11, 17, 23, 30));
    assert.equal(new Set(days).size, 91);
    assert.equal(days[90], '2026-09-18');
});
