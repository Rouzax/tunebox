import assert from 'node:assert/strict';
import {test} from 'node:test';
import {
    addGroup, addStation, decodeHashPart, deleteGroup, deleteStation, diffStates, duplicateStation, exportName, groupImageWaiting, historyLabel, historyTarget, importSummary, invalidText, logoHint, logoPreview, moveGroup,
    matchesStation, groupSummary, moveStation, newStation, renameGroup, replaceStation, saveMessage, setEnabled, setGroupImage, setSettings, stationsByGroup, tickets, validId,
} from '../../web_admin/js/state.js';

function base() {
    return {
        defaults: {},
        player: {default_channel: 'b'},
        groups: ['G', 'H'],
        channels: [
            newStation('a', 'A', 'G'),
            newStation('b', 'B', 'G'),
            newStation('c', 'C', null),
            newStation('d', 'D', 'H'),
        ],
    };
}

test('stationsByGroup lists ungrouped first, then groups in order', () => {
    const groups = stationsByGroup(base());
    assert.deepEqual(groups.map((g) => [g.name, g.rows.map((r) => r.id)]), [
        [null, ['c']], ['G', ['a', 'b']], ['H', ['d']],
    ]);
});

test('functions never change their input', () => {
    const state = base();
    const copy = JSON.parse(JSON.stringify(state));
    moveStation(state, 'b', -1);
    deleteStation(state, 'a');
    renameGroup(state, 'G', 'X');
    assert.deepEqual(state, copy);
});

test('moveStation moves within the group only', () => {
    let state = moveStation(base(), 'b', -1);
    assert.deepEqual(stationsByGroup(state)[1].rows.map((r) => r.id), ['b', 'a']);
    state = moveStation(state, 'b', -1);
    assert.deepEqual(stationsByGroup(state)[1].rows.map((r) => r.id), ['b', 'a']);
});

test('deleteStation clears the default', () => {
    const {state, clearedDefault} = deleteStation(base(), 'b');
    assert.equal(clearedDefault, true);
    assert.equal(state.player.default_channel, undefined);
    assert.equal(state.channels.some((r) => r.id === 'b'), false);
    assert.equal(deleteStation(base(), 'a').clearedDefault, false);
});

test('disabling the default clears it too', () => {
    const {state, clearedDefault} = setEnabled(base(), 'b', false);
    assert.equal(clearedDefault, true);
    assert.equal(state.channels.find((r) => r.id === 'b').enabled, false);
});

test('duplicateStation picks a free id and keeps the place', () => {
    let result = duplicateStation(base(), 'a');
    assert.equal(result.id, 'a-copy');
    assert.equal(result.state.channels[1].id, 'a-copy');
    assert.equal(result.state.channels[1].doc.id, 'a-copy');
    assert.equal(result.state.channels[1].doc.name, 'A (copy)');
    result = duplicateStation(result.state, 'a');
    assert.equal(result.id, 'a-copy-2');
});

test('groups: add, rename (rows follow), move, delete only when empty', () => {
    let state = addGroup(base(), 'New');
    assert.deepEqual(state.groups, ['G', 'H', 'New']);
    state = renameGroup(state, 'G', 'Gee');
    assert.deepEqual(state.groups, ['Gee', 'H', 'New']);
    assert.equal(state.channels[0].group, 'Gee');
    state = moveGroup(state, 'New', -1);
    assert.deepEqual(state.groups, ['Gee', 'New', 'H']);
    assert.deepEqual(deleteGroup(state, 'H').groups, state.groups);
    assert.deepEqual(deleteGroup(state, 'New').groups, ['Gee', 'H']);
});

test('addStation puts a station at the end of its group', () => {
    const state = addStation(base(), newStation('e', 'E', 'G'));
    assert.deepEqual(stationsByGroup(state)[1].rows.map((r) => r.id), ['a', 'b', 'e']);
});

test('validId', () => {
    assert.equal(validId('radio-538'), true);
    assert.equal(validId('Radio'), false);
    assert.equal(validId('-x'), false);
    assert.equal(validId(''), false);
});

test('diffStates lists changed leaves by station id', () => {
    const before = base();
    const after = JSON.parse(JSON.stringify(before));
    after.channels[0].doc.name = 'Renamed';
    after.channels.pop();
    after.player.default_channel = 'a';
    const paths = diffStates(before, after).map((d) => d.path);
    assert.ok(paths.includes('channels.a.doc.name'));
    assert.ok(paths.includes('channels.d'));
    assert.ok(paths.includes('player.default_channel'));
});

test('diffStates reports a new order', () => {
    const before = base();
    const after = moveStation(before, 'b', -1);
    assert.deepEqual(diffStates(before, after).map((d) => d.path), ['order']);
    assert.deepEqual(diffStates(before, before), []);
});

test('replaceStation keeps the place and the group order', () => {
    const row = newStation('a', 'Renamed', 'G');
    const state = replaceStation(base(), 'a', row);
    assert.equal(state.channels.find((r) => r.id === 'a').doc.name, 'Renamed');
    assert.deepEqual(stationsByGroup(state)[1].rows.map((r) => r.id), ['a', 'b']);
    const moved = replaceStation(base(), 'c', newStation('c', 'C', 'H'));
    assert.deepEqual(stationsByGroup(moved).map((g) => g.name), ['G', 'H']);
    assert.deepEqual(stationsByGroup(moved)[1].rows.map((r) => r.id), ['d', 'c']);
});

test('setSettings keeps the numbers given and drops the empty ones', () => {
    const state = base();
    const next = setSettings(state, {
        defaults: {delay_s: 9, poll_interval_s: 12, history_size: undefined},
        latitude: undefined,
        longitude: undefined,
        defaultChannel: '',
    });
    assert.deepEqual(next.defaults, {delay_s: 9, poll_interval_s: 12});
    assert.deepEqual(next.player, {});
    assert.equal(next.channels, state.channels);
    assert.deepEqual(state.player, {default_channel: 'b'});
});

test('setSettings takes the location only as a pair, and the default station', () => {
    const next = setSettings(base(), {defaults: {}, latitude: 52.1, longitude: 5.1, defaultChannel: 'c'});
    assert.deepEqual(next.player, {latitude: 52.1, longitude: 5.1, default_channel: 'c'});
    const half = setSettings(base(), {defaults: {}, latitude: 52.1, longitude: undefined, defaultChannel: ''});
    assert.deepEqual(half.player, {});
});

test('a malformed hash part is not a station id', () => {
    assert.equal(decodeHashPart('owr'), 'owr');
    assert.equal(decodeHashPart('a%20b'), 'a b');
    assert.equal(decodeHashPart('%'), null);
});

test('the save message says what happened', () => {
    assert.equal(saveMessage({changed: true, applied: true}, 'Saved.'), 'Saved.');
    assert.equal(saveMessage({changed: false, applied: true}, 'Saved.'), 'No changes to save.');
    assert.equal(saveMessage({changed: true, applied: false}, 'Saved.'),
        'Saved, but not live yet: tunebox could not start the change. The log says why.');
    assert.equal(saveMessage({changed: false, applied: false}, 'Saved.'),
        'Nothing new to save, but the stored change is still not live. The log says why.');
});

test('a page draw is current only until the next route', () => {
    const pages = tickets();
    const first = pages.take();
    assert.equal(first(), true);
    const second = pages.take();
    assert.equal(first(), false);
    assert.equal(second(), true);
});

test('a logo preview comes from the panel for an upload only', () => {
    assert.deepEqual(logoPreview('blob:' + 'a'.repeat(64)), {kind: 'blob', src: '/admin/api/logos/' + 'a'.repeat(64)});
    assert.deepEqual(logoPreview('https://img.example/x.png'), {kind: 'url', src: null});
    assert.deepEqual(logoPreview(''), {kind: 'none', src: null});
    assert.deepEqual(logoPreview('blob:../x'), {kind: 'none', src: null});
});

test('a link without a download says when it will be shown', () => {
    const link = 'https://img.example/g.png';
    const waiting = 'Shown once a station in the group is on.';
    assert.equal(logoHint(link, null), 'Shown after saving.');
    assert.equal(logoHint(link, {value: link, src: null, waiting}), waiting);
    assert.equal(logoHint('https://img.example/other.png', {value: link, src: null, waiting}), 'Shown after saving.');
    assert.equal(logoHint(link, {value: link, src: null, waiting: null}), 'Shown after saving.');
});

test('a group image waits for a station that is on', () => {
    assert.equal(groupImageWaiting([{enabled: false}, {enabled: false}]), 'Shown once a station in the group is on.');
    assert.equal(groupImageWaiting([]), 'Shown once a station in the group is on.');
    assert.equal(groupImageWaiting([{enabled: false}, {enabled: true}]), null);
});

test('a save from a page older than the stored shape asks for a reload', () => {
    assert.equal(invalidText('group_images: missing'), 'This page is out of date: reload it, then make the change again.');
    assert.equal(invalidText('channels[0].id: missing'), 'channels[0].id: missing');
});

test('the import summary counts the changes and repeats the notes', () => {
    const lines = importSummary([{path: 'a'}, {path: 'b'}], ['[server] is a start-up setting and was left out']);
    assert.deepEqual(lines, ['2 differences with what is stored now.', '[server] is a start-up setting and was left out']);
    assert.deepEqual(importSummary([{path: 'a'}], []), ['1 difference with what is stored now.']);
    assert.deepEqual(importSummary([], []), ['The file matches what is stored now.']);
});

test('historyLabel names a panel import apart from the first-start import', () => {
    assert.equal(historyLabel('import', 'panel'), 'Imported from a file');
    assert.equal(historyLabel('import', null), 'Imported from tunebox.toml');
    assert.equal(historyLabel('import', undefined), 'Imported from tunebox.toml');
    assert.equal(historyLabel('edit', 'panel'), 'Changed in the panel');
    assert.equal(historyLabel('file', null), 'Taken from tunebox.toml');
    assert.equal(historyLabel('restore', 'x'), 'Restored');
    assert.equal(historyLabel('other', null), 'other');
});

test('historyTarget leaves out the target of an import, which its label already says', () => {
    assert.equal(historyTarget('import', 'panel'), null);
    assert.equal(historyTarget('edit', 'owr'), 'owr');
    assert.equal(historyTarget('edit', null), null);
});

test('exportName reads the filename the server sent, with a fallback', () => {
    assert.equal(exportName('attachment; filename="tunebox-2026-10-21.toml"'), 'tunebox-2026-10-21.toml');
    assert.equal(exportName(null), 'tunebox.toml');
    assert.equal(exportName('attachment'), 'tunebox.toml');
    assert.equal(exportName(null, 'tunebox-plays.csv'), 'tunebox-plays.csv');
});

test('diffStates keys each state once', () => {
    const make = (suffix) => ({
        defaults: {},
        player: {},
        groups: [],
        channels: Array.from({length: 300}, (_, i) => newStation(`s${i}`, `Name ${i}${suffix}`, null)),
    });
    const started = performance.now();
    const changes = diffStates(make(''), make('x'));
    assert.ok(performance.now() - started < 1000);
    assert.equal(changes.length, 300);
});

test('a new station leaves codec and kbps for the stream check to fill', () => {
    const stream = newStation('a', 'A', null).doc.streams[0];
    assert.deepEqual(stream, {name: 'Default', url: 'https://'});
});

test('the find box matches a name or an id, in any case', () => {
    const row = newStation('radio-538', 'Radio 538', null);
    assert.ok(matchesStation(row, '538'));
    assert.ok(matchesStation(row, 'RADIO'));
    assert.ok(matchesStation(row, 'radio-5'));
    assert.ok(matchesStation(row, '  '));
    assert.ok(!matchesStation(row, 'qmusic'));
});

test('a folded group counts its stations and those that are off', () => {
    const on = newStation('a', 'A', 'G');
    const off = {...newStation('b', 'B', 'G'), enabled: false};
    assert.equal(groupSummary([on]), '1 station');
    assert.equal(groupSummary([on, off, off]), '3 stations · 2 off');
});

test('every state builder keeps the group images', () => {
    const images = {G: 'https://x.test/g.png'};
    const state = {...base(), group_images: images};
    for (const next of [
        setSettings(state, {defaults: {}, latitude: undefined, longitude: undefined, defaultChannel: ''}),
        addStation(state, newStation('z', 'Z', 'G')),
        replaceStation(state, 'a', {...state.channels[0], group: null}),
        duplicateStation(state, 'a').state,
        deleteStation(state, 'a').state,
        moveStation(state, 'a', 1),
        setEnabled(state, 'a', false).state,
        addGroup(state, 'New'),
        moveGroup(state, 'G', 1),
    ]) {
        assert.deepEqual(next.group_images, images);
    }
});

test('renaming a group moves its image; deleting drops it', () => {
    const state = {...base(), groups: ['G', 'H', 'E'], group_images: {G: 'https://x.test/g.png', E: 'https://x.test/e.png'}};
    assert.deepEqual(renameGroup(state, 'G', 'Gee').group_images, {Gee: 'https://x.test/g.png', E: 'https://x.test/e.png'});
    assert.deepEqual(deleteGroup(state, 'E').group_images, {G: 'https://x.test/g.png'});
});

test('a group that keeps its stations keeps its image', () => {
    const state = {...base(), group_images: {G: 'https://x.test/g.png'}};
    assert.deepEqual(deleteGroup(state, 'G').group_images, {G: 'https://x.test/g.png'});
});

test('an image-only change shows in the diff', () => {
    const before = {...base(), group_images: {}};
    const after = setGroupImage(before, 'G', 'https://x.test/g.png');
    assert.deepEqual(diffStates(before, after).map((c) => c.path), ['group_images.G']);
    assert.deepEqual(setGroupImage(after, 'G', '').group_images, {});
    assert.deepEqual(setGroupImage(after, 'G', null).group_images, {});
    assert.deepEqual(setGroupImage(before, 'G', '  blob:ab  ').group_images, {G: 'blob:ab'});
    assert.deepEqual(before.group_images, {});
});

test('a group named __proto__ is a plain key, never the prototype', () => {
    const state = {...base(), groups: ['G', '__proto__'], group_images: {}};
    const set = setGroupImage(state, '__proto__', 'https://x.test/p.png');
    assert.equal(Object.getPrototypeOf(set.group_images), Object.prototype);
    assert.deepEqual(Object.keys(set.group_images), ['__proto__']);
    const renamed = renameGroup(set, '__proto__', 'P');
    assert.deepEqual(renamed.group_images, {P: 'https://x.test/p.png'});
    const back = renameGroup(renamed, 'P', '__proto__');
    assert.equal(Object.getPrototypeOf(back.group_images), Object.prototype);
    assert.deepEqual(Object.keys(back.group_images), ['__proto__']);
    assert.deepEqual(deleteGroup(back, '__proto__').group_images, {});
    assert.equal({}.polluted, undefined);
});
