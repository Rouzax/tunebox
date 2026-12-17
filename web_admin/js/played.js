// Played: every play tunebox logged, newest first, with filters and a CSV
// file. Song text comes from the stations' feeds and goes in as text only
// (dom.js).
import {button, el, icon, isoDay, when} from './dom.js';
import {songName} from './covers.js';
import {exportName} from './state.js';
import {stationName} from './usage.js';

const DEBOUNCE_MS = 300;
const TEXT_MAX = 300;
// The log goes back 90 days, so to some hour of the 91st.
const DAYS = 91;

// The first moment of the day 'YYYY-MM-DD' in this browser's time, plus
// days; a day the clocks change is an hour shorter or longer.
export function dayStart(text, days) {
    const [year, month, day] = text.split('-').map(Number);
    return new Date(year, month - 1, day + days).getTime();
}

// The last count days up to now, newest first.
export function lastDays(count, now) {
    return Array.from({length: count}, (_, back) => isoDay(new Date(now.getFullYear(), now.getMonth(), now.getDate() - back)));
}

// filter: {channel, day, query, credited}. Only what is set is sent.
export function playsPath(path, filter, after) {
    const fields = new URLSearchParams();
    if (filter.channel) {
        fields.set('channel', filter.channel);
    }
    if (filter.day) {
        fields.set('from', String(dayStart(filter.day, 0)));
        fields.set('to', String(dayStart(filter.day, 1)));
    }
    if (filter.query) {
        fields.set('q', filter.query);
    }
    if (filter.credited) {
        fields.set('credited', '1');
    }
    if (after) {
        fields.set('after', after);
    }
    const query = fields.toString();
    return query ? `${path}?${query}` : path;
}

function unreachable(ctx) {
    return () => ctx.message('Could not reach tunebox.');
}

export function render(root, ctx) {
    const current = ctx.stillOpen;
    const channels = ctx.config.state.channels;
    const filter = {channel: '', day: '', query: '', credited: false};
    let next = null;
    const note = el('p', {class: 'warning', hidden: true}, icon('warning'),
        ' tunebox cannot read its play log right now. Reload the page to try again.');
    const list = el('ul', {class: 'play-list'});
    const more = button('history', 'More', () => load(true).catch(unreachable(ctx)), {class: 'quiet', hidden: true});

    function change(name, value) {
        filter[name] = value;
        load(false).catch(unreachable(ctx));
    }

    const station = el('select', {name: 'play-station', onchange: () => change('channel', station.value)},
        el('option', {value: ''}, 'All stations'),
        channels.map((channel) => el('option', {value: channel.id}, stationName(channels, channel.id))));
    const day = el('select', {name: 'play-day', onchange: () => change('day', day.value)},
        el('option', {value: ''}, 'All days'),
        lastDays(DAYS, new Date()).map((value) => el('option', {value}, value)));
    const credited = el('input', {type: 'checkbox', name: 'play-credited', onchange: () => change('credited', credited.checked)});
    const search = el('input', {type: 'search', name: 'play-search', placeholder: 'Artist or title', maxlength: String(TEXT_MAX)});
    let timer = null;
    search.addEventListener('input', () => {
        clearTimeout(timer);
        timer = setTimeout(() => change('query', search.value.trim()), DEBOUNCE_MS);
    });

    function playNode(play) {
        return el('li', {class: 'play-row'},
            el('span', {class: 'hint'}, when(play.at / 1000)),
            el('span', {class: 'hint'}, stationName(channels, play.channel)),
            el('span', {class: 'play-song'}, songName(play)),
            play.played_by ? el('span', {class: 'hint play-by'}, `Played by ${play.played_by}`) : null);
    }

    // A newer read wins: an older answer that arrives late is dropped.
    let serial = 0;
    async function load(append) {
        serial += 1;
        const mine = serial;
        const answer = await ctx.request('GET', playsPath('plays', filter, append ? next : null));
        if (!current() || mine !== serial || answer.status === 401) {
            return;
        }
        if (!answer.ok) {
            ctx.fail(answer.data);
            return;
        }
        const data = answer.data;
        note.hidden = data.available && data.readable;
        next = data.next;
        more.hidden = !next;
        const rows = data.plays.map(playNode);
        if (append) {
            list.append(...rows);
        } else {
            list.replaceChildren(...(rows.length ? rows : [el('li', {class: 'hint'}, 'Nothing to show.')]));
        }
    }

    async function download() {
        const answer = await ctx.request('GET', playsPath('plays/csv', filter, null), undefined, {asText: true});
        if (!current() || answer.status === 401) {
            return;
        }
        if (!answer.ok) {
            ctx.fail(answer.data);
            return;
        }
        // Reading the answer as text drops its byte order mark, by which
        // Excel knows UTF-8.
        const url = URL.createObjectURL(new Blob(['\ufeff', answer.data], {type: 'text/csv'}));
        const link = el('a', {href: url, download: exportName(answer.disposition, 'tunebox-plays.csv'), hidden: true});
        document.body.append(link);
        link.click();
        link.remove();
        URL.revokeObjectURL(url);
    }

    root.replaceChildren(
        el('section', {class: 'played-page'},
            el('h2', null, 'Played'),
            el('p', {class: 'hint'}, 'Every song of the last 90 days, as the station sent it. A station without "Always poll" is logged only around the times someone listens.'),
            note,
            el('div', {class: 'play-filters'},
                el('label', null, 'Station', station),
                el('label', null, 'Day', day),
                el('label', {class: 'check'}, credited, 'Only with "Played by"')),
            search,
            el('div', {class: 'actions'},
                button('arrow_downward', 'Download as CSV', () => download().catch(unreachable(ctx)), {class: 'quiet'})),
            list, more));
    load(false).catch(unreachable(ctx));
}
