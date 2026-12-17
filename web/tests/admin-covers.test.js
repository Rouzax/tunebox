import assert from 'node:assert/strict';
import {test} from 'node:test';
import {albumLink, emptyText, listPath, releaseText, searchText, songName, stateLine, totalsText, viewLabel} from '../../web_admin/js/covers.js';

test('album links are checked as the server checks them', () => {
    assert.equal(albumLink(' https://www.deezer.com/en/album/655089251?utm_source=x '), 'https://www.deezer.com/en/album/655089251?utm_source=x');
    assert.equal(albumLink('https://deezer.com/album/1'), 'https://deezer.com/album/1');
    assert.equal(albumLink('https://deezer.page.link/AbC'), null);
    assert.equal(albumLink('https://www.deezer.com/album/1234567890123'), null);
    assert.equal(albumLink('http://www.deezer.com/album/1'), null);
    assert.equal(albumLink('https://www.deezer.com/track/1'), null);
});

test('list paths carry the view, the search and the cursor', () => {
    assert.equal(listPath('cover', '', null), 'covers?view=cover');
    assert.equal(listPath('all', 'a b', '17:a: b|c'), 'covers?view=all&q=a%20b&after=17%3Aa%3A%20b%7Cc');
});

test('a place says what it holds or why it is empty', () => {
    assert.equal(stateLine({state: 'shown', image: '/c.jpg'}), '');
    assert.equal(emptyText({state: 'none'}), 'None');
    assert.equal(stateLine({state: 'none'}), '');
    assert.equal(emptyText({state: 'mashup'}), 'Mashup');
    assert.equal(emptyText({state: 'not_song'}), 'Not a song');
    assert.equal(emptyText({state: 'no_artist'}), 'No artist');
    assert.equal(stateLine({state: 'looking'}), 'Still looking');
    assert.equal(stateLine({state: 'unasked'}), 'Looked up when the song plays');
    assert.equal(stateLine({state: 'failed', reason: 'gone'}), 'Fetch failed: the image is gone');
    assert.equal(stateLine({state: 'failed', reason: 'odd'}), 'Fetch failed: odd');
    assert.equal(stateLine({state: 'lost'}), 'Image lost: upload it again');
    assert.equal(stateLine({state: 'fix', image: '/c.jpg'}), 'Your fix');
    assert.equal(stateLine({state: 'fix', image: null}), 'Your fix: no photo');
});

test('covers and photos are counted apart', () => {
    const totals = {songs: 9, cover: 5, photo: 6, cover_missing: 3, photo_missing: 2, fixed: 1};
    assert.equal(totalsText(totals), 'Last 30 days: 9 songs · 5 with a song cover · 6 with an artist photo · 1 fixed by you');
    assert.equal(viewLabel('cover', 'Cover missing', totals), 'Cover missing (3)');
    assert.equal(viewLabel('photo', 'Photo missing', totals), 'Photo missing (2)');
    assert.equal(viewLabel('all', 'All', totals), 'All');
});

test('release marks and the prefilled search', () => {
    assert.equal(releaseText(true), 'release cover');
    assert.equal(releaseText(false), 'not a release cover');
    assert.equal(releaseText(null), 'not checked');
    assert.equal(searchText({artist: 'AGENTS OF TIME', title: 'Hearts Collide'}), 'AGENTS OF TIME Hearts Collide');
});

test('an entry without an artist or a title is named by what it has', () => {
    assert.equal(songName({artist: 'FISHER', title: 'Stay'}), 'FISHER - Stay');
    assert.equal(songName({artist: '', title: 'C2130 16 Dec 2026'}), 'C2130 16 Dec 2026');
    assert.equal(songName({artist: 'JESSICA', title: ''}), 'JESSICA');
});
