// Covers: the songs of the last 30 days, each with its song cover and its
// artist photo side by side, filtered to what is missing, and the forms
// that fix one. Song text comes from the stations' feeds and goes in as
// text only (dom.js).
import {button, el, icon, when} from './dom.js';
import {stationName} from './usage.js';

// The types the server takes for a cover upload; the bytes decide there.
export const COVER_TYPES = ['image/jpeg', 'image/png', 'image/webp'];
const VIEWS = [['cover', 'Cover missing'], ['photo', 'Photo missing'], ['all', 'All'], ['fixed', 'Fixed by you']];
const DEBOUNCE_MS = 300;
// The server's bounds on a search text (TEXT_MAX) and an album link (URL_MAX).
const TEXT_MAX = 300;
const LINK_MAX = 2048;
// Mirrors coversearch._ALBUM: the whole input, Deezer's own host.
const ALBUM = /^https:\/\/(?:www\.)?deezer\.com(?:\/[a-z]{2})?\/album\/[0-9]{1,12}(?:\?[^\s#]*)?$/;
const LINK_RULE = 'Paste a Deezer album link (https://www.deezer.com/album/...). Share links (deezer.page.link) are not followed.';
const REASONS = {
    gone: 'the image is gone',
    unreachable: 'the image host did not answer',
    too_large: 'the image is too large',
    not_image: 'the answer is not an image',
    disk_low: 'the disk is almost full',
    refused: 'the link is not a catalogue image',
    unwritable: 'tunebox cannot write its cover folder',
    crashed: 'tunebox could not save it',
};
// What an empty place says in its box, and what stands under a place.
const EMPTY_TEXT = {mashup: 'Mashup', not_song: 'Not a song', no_artist: 'No artist'};
const STATE_TEXT = {
    looking: 'Still looking',
    unasked: 'Looked up when the song plays',
    fix: 'Your fix',
    fetching: 'Your fix · fetching',
};

export function emptyText(place) {
    return EMPTY_TEXT[place.state] || 'None';
}

// '' where the picture, or the text in the empty box, says it all.
export function stateLine(place) {
    if (place.state === 'failed') {
        return `Fetch failed: ${REASONS[place.reason] || place.reason}`;
    }
    if (place.state === 'lost') {
        return 'Image lost: upload it again';
    }
    if (place.state === 'fix' && !place.image) {
        return 'Your fix: no photo';
    }
    return STATE_TEXT[place.state] || '';
}

export function totalsText(t) {
    return `Last 30 days: ${t.songs} songs · ${t.cover} with a song cover · ${t.photo} with an artist photo · ${t.fixed} fixed by you`;
}

// The two missing views say how many songs they hold.
export function viewLabel(view, label, totals) {
    const count = {cover: totals.cover_missing, photo: totals.photo_missing}[view];
    return count === undefined ? label : `${label} (${count})`;
}

export function listPath(view, query, after) {
    let path = `covers?view=${view}`;
    if (query) {
        path += `&q=${encodeURIComponent(query)}`;
    }
    if (after) {
        path += `&after=${encodeURIComponent(after)}`;
    }
    return path;
}

export function albumLink(text) {
    const trimmed = text.trim();
    return ALBUM.test(trimmed) ? trimmed : null;
}

export function releaseText(release) {
    if (release === null || release === undefined) {
        return 'not checked';
    }
    return release ? 'release cover' : 'not a release cover';
}

export function songName(row) {
    return [row.artist, row.title].filter(Boolean).join(' - ');
}

// 'YYYY-MM-DD' as the browser writes a day; new Date(text) would read it
// as UTC and show the day before west of Greenwich.
export function dayText(text) {
    const [year, month, day] = text.split('-').map(Number);
    return new Date(year, month - 1, day).toLocaleDateString();
}

// 'deezer artist: Jessica' as 'Jessica (Deezer)'.
export function matchText(match) {
    const found = /^(deezer|itunes)(?: artist)?: (.*)$/i.exec(match || '');
    return found ? `${found[2]} (${found[1].toLowerCase() === 'itunes' ? 'iTunes' : 'Deezer'})` : match || '';
}

const KINDS = {single: 'Single', album: 'Album', ep: 'EP', compile: 'Compilation'};

// The lines under a large image: first what tunebox knows itself, then what
// the catalogue says; a line without a value is left out.
export function detailRows(place, kind, details) {
    const yours = place.state === 'fix';
    const d = details || {};
    return [
        [yours ? 'Chosen by you' : 'Found as', matchText(place.match)],
        [yours ? 'Set on' : 'Looked up', place.at ? new Date(place.at * 1000).toLocaleDateString() : ''],
        [kind === 'cover' ? 'Album' : 'Artist', d.name],
        ['Album artist', d.artist],
        ['Type', KINDS[d.kind] || d.kind],
        ['Released', d.released ? dayText(d.released) : ''],
        ['Label', d.label],
        ['Genre', d.genre],
        ['Fans on Deezer', typeof d.fans === 'number' ? d.fans.toLocaleString() : ''],
    ].filter(([, value]) => value);
}

export function searchText(row) {
    return `${row.artist} ${row.title}`.trim();
}

function unreachable(ctx) {
    return () => ctx.message('Could not reach tunebox.');
}

export function render(root, ctx) {
    const current = ctx.stillOpen;
    const page = {view: 'cover', query: '', next: null, rows: []};
    const totals = el('p', {class: 'cover-totals hint'});
    const note = el('p', {class: 'warning', hidden: true}, icon('warning'),
        ' tunebox keeps its song list in memory only (it could not open tunebox.db), so the list is empty until a restart. Fixes still apply.');
    const unread = el('p', {class: 'warning', hidden: true}, icon('warning'),
        ' tunebox could not read its song list just now. Reload the page to try again; fixes still apply.');
    const list = el('ul', {class: 'cover-list'});
    const more = button('history', 'More', () => load(true).catch(unreachable(ctx)), {class: 'quiet', hidden: true});
    const views = VIEWS.map(([value, label]) => el('button', {
        type: 'button', class: 'quiet', 'data-view': value, 'aria-pressed': String(value === page.view),
        onclick: () => {
            page.view = value;
            for (const choice of views) {
                choice.setAttribute('aria-pressed', String(choice.dataset.view === value));
            }
            load(false).catch(unreachable(ctx));
        },
    }, label));
    const search = el('input', {type: 'search', name: 'cover-search', placeholder: 'Artist or title', maxlength: String(TEXT_MAX)});
    let timer = null;
    search.addEventListener('input', () => {
        clearTimeout(timer);
        timer = setTimeout(() => {
            page.query = search.value.trim();
            load(false).catch(unreachable(ctx));
        }, DEBOUNCE_MS);
    });

    // A newer read wins: an older answer that arrives late is dropped.
    let serial = 0;
    async function load(append) {
        serial += 1;
        const mine = serial;
        const answer = await ctx.request('GET', listPath(page.view, page.query, append ? page.next : null));
        if (!current() || mine !== serial || answer.status === 401) {
            return;
        }
        if (!answer.ok) {
            ctx.fail(answer.data);
            return;
        }
        const data = answer.data;
        note.hidden = data.available !== false;
        unread.hidden = data.readable !== false;
        totals.textContent = totalsText(data.totals);
        VIEWS.forEach(([value, label], index) => {
            views[index].textContent = viewLabel(value, label, data.totals);
        });
        page.rows = append ? page.rows.concat(data.rows) : data.rows;
        page.next = data.next;
        list.replaceChildren(...(page.rows.length ? page.rows.map((row) => rowNode(row)) : [el('li', {class: 'hint'}, 'Nothing to show.')]));
        more.hidden = !page.next;
    }

    // Opens one form in a row's panel; the same button again closes it.
    function open(panel, form, build) {
        if (!panel.hidden && panel.dataset.form === form) {
            panel.hidden = true;
            return;
        }
        panel.dataset.form = form;
        panel.replaceChildren(...build());
        panel.hidden = false;
    }

    // One of the two places of a row: what it is, its image or why there is
    // none, and what can be done about it.
    function placeNode(row, kind, panel) {
        const place = row[kind];
        const label = kind === 'cover' ? 'Song cover' : 'Artist photo';
        const key = kind === 'cover' ? row.key : row.photo_key;
        const build = () => kind === 'cover' ? coverForms(row) : photoForm(row);
        const line = stateLine(place);
        // Without an artist there is nobody to search a photo of.
        const fix = place.state === 'no_artist' ? null
            : el('button', {type: 'button', class: 'quiet', 'aria-label': `Fix the ${label.toLowerCase()}`, onclick: () => open(panel, kind, build)}, 'Fix');
        const undo = place.fix
            ? el('button', {type: 'button', class: 'quiet', onclick: () => clear(kind, key).catch(unreachable(ctx))}, 'Back to automatic')
            : null;
        return el('div', {class: 'cover-place', 'data-place': kind, 'data-state': place.state},
            el('span', {class: 'cover-label'}, label),
            place.image
                ? el('button', {type: 'button', class: 'cover-open', 'aria-label': `Show the ${label.toLowerCase()} large`, onclick: () => enlarge(row, kind, label)},
                    el('img', {src: place.image, alt: label, loading: 'lazy', width: '96', height: '96'}))
                : el('span', {class: 'cover-empty'}, emptyText(place)),
            line ? el('span', {class: `cover-state state-${place.state}`}, line) : null,
            fix, undo);
    }

    // The image large, with what is known of it. The catalogue is asked
    // once the dialog is open, so the image never waits for the answer.
    function enlarge(row, kind, label) {
        const place = row[kind];
        const lines = el('dl', {class: 'cover-details'});
        const note = el('p', {class: 'hint', role: 'status'}, 'Looking up details...');
        const link = el('p', {hidden: true});
        const show = (details) => lines.replaceChildren(...detailRows(place, kind, details).flatMap(
            ([name, value]) => [el('dt', null, name), el('dd', null, value)]));
        // Escape, focus kept inside and given back on close are the
        // dialog element's own.
        const dialog = el('dialog', {class: 'cover-large', 'aria-label': `${label}: ${songName(row)}`},
            el('div', {class: 'cover-large-body'},
                el('img', {src: place.image, alt: label}),
                el('h3', null, songName(row)), el('p', {class: 'hint'}, label),
                lines, note, link,
                button('close', 'Close', () => dialog.close(), {class: 'quiet'})));
        dialog.addEventListener('click', (event) => {
            // The body fills the dialog, so only the backdrop is the
            // dialog itself.
            if (event.target === dialog) {
                dialog.close();
            }
        });
        dialog.addEventListener('close', () => dialog.remove());
        show(null);
        root.append(dialog);
        dialog.showModal();
        ctx.request('POST', 'covers/details', {image: place.image.split('/').pop()}).then((answer) => {
            if (answer.status === 401) {
                dialog.close();
                return;
            }
            const details = answer.ok ? answer.data.details : null;
            show(details);
            if (details && details.link) {
                link.replaceChildren(el('a', {href: details.link, target: '_blank', rel: 'noopener noreferrer'},
                    `Open on ${details.source === 'itunes' ? 'Apple Music' : 'Deezer'}`));
                link.hidden = false;
            }
            note.textContent = answer.status === 429 ? 'Too many lookups at once. Close this and try again in a minute.'
                : !answer.ok || !answer.data.answered ? 'The catalogue did not answer; open the image again later for more.'
                    : !details && place.match && matchText(place.match) !== place.match ? 'The catalogue no longer lists this image.'
                        : '';
        }).catch(() => {
            note.textContent = 'Could not reach tunebox.';
        });
    }

    function rowNode(row) {
        const channels = ctx.config.state.channels;
        const panel = el('div', {class: 'cover-fix', hidden: true});
        const heard = row.last_at === null
            ? 'Not heard in 30 days'
            : `${row.channels.map((id) => stationName(channels, id)).join(', ')} · ${when(row.last_at / 1000)}`;
        const kinds = ['cover', 'photo'].filter((kind) => row[kind]);
        return el('li', {class: 'cover-row', 'data-key': row.key},
            el('div', {class: 'cover-places'}, kinds.map((kind) => placeNode(row, kind, panel))),
            el('div', {class: 'cover-text'},
                el('span', {class: 'name'}, songName(row)),
                el('span', {class: 'hint'}, heard),
                kinds.filter((kind) => row[kind].fix).map((kind) => el('span', {class: 'hint'},
                    `Your ${kind}: ${row[kind].fix.label}`))),
            panel);
    }

    // Sends a change or a search; resolves the data of a good answer, null
    // when the page moved on, the session ended (the login shows) or the
    // refusal went to ctx.fail.
    async function post(path, body) {
        const answer = await ctx.request('POST', path, body);
        if (!current() || answer.status === 401) {
            return null;
        }
        if (!answer.ok) {
            ctx.fail(answer.data);
            return null;
        }
        return answer.status === 204 ? {} : answer.data;
    }

    async function afterChange(text) {
        ctx.message(text);
        await load(false);
    }

    async function pick(token) {
        if (await post('covers/fix', {token})) {
            await afterChange('Saved. It shows in the player once tunebox has downloaded it.');
        }
    }

    async function clear(kind, key) {
        if (await post('covers/fix/clear', {key})) {
            await afterChange(kind === 'cover'
                ? 'Back to automatic: tunebox looks the cover up again.'
                : 'Back to automatic: tunebox looks the artist photo up again for every song by this artist.');
        }
    }

    function choices(box, answer, photo) {
        const said = answer.unanswered.map((name) => el('p', {class: 'warning'}, icon('warning'),
            ` ${name === 'itunes' ? 'iTunes' : 'Deezer'} did not answer; try again later.`));
        const grid = el('div', {class: 'cover-choices'}, answer.choices.map((choice) => el('button', {
            type: 'button', class: 'cover-choice', onclick: () => pick(choice.token).catch(unreachable(ctx)),
        },
        el('img', {src: choice.thumb, alt: '', loading: 'lazy'}),
        el('span', {class: 'name'}, photo ? choice.artist : `${choice.artist} - ${choice.album}`),
        el('span', {class: 'hint'}, photo
            ? `${(choice.fans || 0).toLocaleString()} fans · ${releaseText(choice.release)}`
            : (choice.source === 'itunes' ? 'iTunes' : 'Deezer')))));
        const none = photo && answer.no_photo
            ? button('close', 'No photo', () => pick(answer.no_photo).catch(unreachable(ctx)), {class: 'quiet'})
            : null;
        box.replaceChildren(...said, answer.choices.length ? grid : el('p', {class: 'hint'}, 'No results.'), ...(none ? [none] : []));
    }

    // A form with one text field that asks covers/search; body(text, note)
    // gives the request, or null after it has said why not in note. The
    // button waits for the answer: the server runs one search at a time.
    function searchForm(label, value, maxlength, body, photo) {
        const input = el('input', {name: 'cover-query', value, maxlength: String(maxlength), required: true});
        const submit = el('button', {type: 'submit'}, 'Search');
        const results = el('div', {class: 'cover-results'});
        const note = el('p', {class: 'hint', role: 'alert'});
        const form = el('form', {class: 'cover-search'},
            el('label', null, label, input),
            el('div', {class: 'actions'}, submit), note, results);
        form.addEventListener('submit', (event) => {
            event.preventDefault();
            const request = body(input.value, note);
            if (!request) {
                return;
            }
            note.textContent = 'Searching...';
            submit.disabled = true;
            post('covers/search', request).then((answer) => {
                note.textContent = '';
                if (answer) {
                    choices(results, answer, photo);
                }
            }).catch(unreachable(ctx)).then(() => {
                submit.disabled = false;
            });
        });
        return form;
    }

    function uploadPart(row) {
        const note = el('span', {class: 'hint', role: 'alert'});
        const picker = el('input', {type: 'file', name: 'cover-file', hidden: true, accept: COVER_TYPES.join(',')});
        picker.addEventListener('change', async () => {
            const file = picker.files[0];
            picker.value = '';
            if (!file) {
                return;
            }
            if (!COVER_TYPES.includes(file.type)) {
                note.textContent = 'Upload a JPEG, PNG or WebP image.';
                return;
            }
            if (file.size > ctx.limits.logo_max) {
                note.textContent = `The image is larger than ${ctx.limits.logo_max / 1000000} MB.`;
                return;
            }
            note.textContent = '';
            const query = new URLSearchParams({key: row.key, artist: row.artist, title: row.title}).toString();
            let answer;
            try {
                answer = await ctx.upload(file, null, `covers/upload?${query}`);
            } catch (error) {
                note.textContent = 'Could not reach tunebox.';
                return;
            }
            if (!current() || answer.status === 401) {
                return;
            }
            if (!answer.ok) {
                ctx.fail(answer.data);
                return;
            }
            await afterChange('Uploaded. It shows once tunebox has copied it.');
        });
        return el('div', {class: 'actions'}, button('arrow_upward', 'Upload an image', () => picker.click(), {class: 'quiet'}), picker, note);
    }

    function coverForms(row) {
        const base = {key: row.key, artist: row.artist, title: row.title};
        return [
            searchForm('Search Deezer and iTunes', searchText(row), TEXT_MAX,
                (text) => Object.assign({kind: 'cover', text: text.trim()}, base), false),
            searchForm('Or paste a Deezer album link', '', LINK_MAX, (text, note) => {
                const found = albumLink(text);
                if (!found) {
                    note.textContent = LINK_RULE;
                    return null;
                }
                return Object.assign({kind: 'link', text: found}, base);
            }, false),
            uploadPart(row),
        ];
    }

    function photoForm(row) {
        return [
            el('p', {class: 'hint'}, `One photo serves every song by exactly "${row.artist}", so a change here shows on all of them.`),
            searchForm('Search Deezer artists', row.artist, TEXT_MAX,
                (text) => ({kind: 'photo', key: row.photo_key, artist: row.artist, title: '', text: text.trim()}), true),
        ];
    }

    root.replaceChildren(
        el('section', {class: 'covers-page'},
            el('h2', null, 'Covers'),
            totals, note, unread,
            el('div', {class: 'actions ranges'}, views),
            search, list, more));
    load(false).catch(unreachable(ctx));
}
