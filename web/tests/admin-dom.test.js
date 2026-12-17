import assert from 'node:assert/strict';
import {test} from 'node:test';
import {isoDay, when} from '../../web_admin/js/dom.js';

test('times read as an ISO date and a 24-hour clock, in local time', () => {
    const evening = new Date(2026, 0, 5, 21, 7, 59).getTime() / 1000;
    assert.equal(when(evening), '2026-01-05 21:07');
    assert.equal(isoDay(new Date(2026, 0, 5, 0, 0)), '2026-01-05');
    assert.equal(when(new Date(2026, 11, 17, 0, 3).getTime() / 1000), '2026-12-17 00:03');
});
