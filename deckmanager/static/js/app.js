/* Deck Manager — client logic. Plain JS, no build step. */

const state = {
  view: 'decks',
  decks: [],
  deck: null,
  collOffset: 0,
  collColors: new Set(),
  labChanges: [],
  labCall: null,
  replyFrame: null,
  comboOpts: [],
  comboCursor: -1,
  comboPick: null,
  comboTimer: null,
  version: null,
  storage: null,
  alive: null,
  versions: [],
  hand: null,
  cardOpen: null,
  cardCopies: [],
  wish: [],
  importFile: null,
  restoreFile: null,
  report: null,
};

const COLORS = ['W', 'U', 'B', 'R', 'G', 'C'];
// Defined in style.css, where a theme can adjust them.
const MANA_HEX = Object.fromEntries(COLORS.map((c) => [c, `var(--mana-${c.toLowerCase()})`]));

// Each has a matching [data-theme] block in style.css.
const THEMES = [
  ['slate', 'Slate', 'Grey and gold'],
  ['plains', 'Plains', 'Light parchment'],
  ['island', 'Island', 'Deep blue'],
  ['swamp', 'Swamp', 'Black and violet'],
  ['mountain', 'Mountain', 'Ember red'],
  ['forest', 'Forest', 'Dark green'],
];

// ------------------------------------------------------------------ helpers

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: opts.body instanceof FormData ? {} : { 'Content-Type': 'application/json' },
    ...opts,
  });
  if (!res.ok) {
    let detail = `Request failed (${res.status})`;
    try { detail = (await res.json()).detail || detail; } catch (_) { /* keep default */ }
    throw new Error(detail);
  }
  const type = res.headers.get('content-type') || '';
  return type.includes('json') ? res.json() : res.text();
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function toast(msg, bad = false) {
  const host = document.getElementById('toastHost');
  const el = document.createElement('div');
  el.className = 'toast' + (bad ? ' bad' : '');
  el.textContent = msg;
  host.appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

function pips(identity) {
  const list = (identity && identity.length) ? identity : ['C'];
  return `<span class="pips">${list.map((c) => `<i class="pip pip-${c}"></i>`).join('')}</span>`;
}

function spineStyle(identity) {
  const list = (identity && identity.length) ? identity : ['C'];
  if (list.length === 1) return `background:${MANA_HEX[list[0]]}`;
  const stops = list.map((c, i) => {
    const a = Math.round((i / list.length) * 100);
    const b = Math.round(((i + 1) / list.length) * 100);
    return `${MANA_HEX[c]} ${a}%, ${MANA_HEX[c]} ${b}%`;
  }).join(', ');
  return `background:linear-gradient(180deg, ${stops})`;
}

// Double-faced cards are stored with both faces joined by " // " -- a 30-char
// mana cost or a 66-char type line. The narrow columns show the front face and
// keep the whole string in the tooltip.
function front(text) {
  return String(text ?? '').split(' // ')[0];
}

function fmtSize(bytes) {
  if (!bytes) return 'empty';
  const mb = bytes / 1048576;
  return mb >= 1 ? `${mb.toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

function money(n) {
  return `$${(Number(n) || 0).toLocaleString(undefined,
    { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

// A value safe to drop into a double-quoted inline handler.
function arg(v) { return esc(JSON.stringify(v)); }

const ROLE_NAMES = { ramp: 'Ramp', draw: 'Card draw', removal: 'Removal', wipe: 'Board wipe' };

// Fisher-Yates. Array.sort with a random comparator is not a shuffle -- it
// biases toward the original order and the bias is exactly what a sample hand
// is meant to reveal.
function shuffle(list) {
  for (let i = list.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [list[i], list[j]] = [list[j], list[i]];
  }
  return list;
}

function debounce(fn, ms) {
  let t;
  return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

// --------------------------------------------------------------------- ui

const ui = {

  go(view) {
    state.view = view;
    document.querySelectorAll('.view').forEach((v) => v.classList.add('hidden'));
    document.getElementById(`view-${view}`).classList.remove('hidden');
    document.querySelectorAll('#nav button').forEach((b) =>
      b.classList.toggle('on', b.dataset.view === view));

    if (view === 'decks') this.loadDecks();
    if (view === 'collection') this.loadCollection(true);
    if (view === 'wishlist') this.loadWishlist();
    if (view === 'friends') this.loadFriends();
    if (view === 'play') this.loadPlay();
    if (view === 'stats') this.loadStats();
    if (view === 'lab') this.loadLab();
    if (view === 'import') this.pollEnrich();
    if (view === 'settings') this.loadSettings();
    this.loadFootStats();
  },

  // ------------------------------------------------------------ overview

  async loadFootStats() {
    try {
      const s = await api('/api/stats');
      document.getElementById('footStats').innerHTML = `
        <div><b>${(s.copies || 0).toLocaleString()}</b> cards owned</div>
        <div><b>${(s.printings || 0).toLocaleString()}</b> unique printings</div>
        <div><b>${s.decks}</b> decks · <b>${s.assigned}</b> committed</div>
        <div><b>$${(s.value || 0).toLocaleString()}</b> est. value</div>`;
      if (s.version && !state.version) this.showVersion({ current: s.version });
    } catch (_) { /* sidebar stats are optional */ }
  },

  // --------------------------------------------------------------- decks

  async loadDecks() {
    state.decks = await api('/api/decks');
    this.renderDecks();
  },

  // Filtering and sorting happen here rather than on the server: the whole
  // list is already in hand, and a round trip per keystroke would be slower
  // than the keystroke.
  renderDecks() {
    const host = document.getElementById('deckGrid');

    if (!state.decks.length) {
      host.innerHTML = `<div class="empty" style="grid-column:1/-1">
        <h3>No decks yet</h3>
        <p>Import a ManaBox CSV to pull in your deck binders, or build one from scratch.</p>
        <button class="btn primary mt" onclick="ui.go('import')">Go to import</button>
      </div>`;
      return;
    }

    const q = (document.getElementById('deckSearch').value || '').trim().toLowerCase();
    const order = {
      name: (a, b) => a.name.localeCompare(b.name),
      size: (a, b) => b.card_count - a.card_count || a.name.localeCompare(b.name),
      updated: (a, b) => String(b.updated_at || '').localeCompare(String(a.updated_at || '')),
    }[document.getElementById('deckSort').value];

    const decks = state.decks
      .filter((d) => !q
        || d.name.toLowerCase().includes(q)
        || (d.commander || '').toLowerCase().includes(q))
      .sort(order || (() => 0));

    if (!decks.length) {
      host.innerHTML = `<div class="empty" style="grid-column:1/-1">
        <h3>Nothing matches “${esc(q)}”</h3>
        <p>${state.decks.length} deck${state.decks.length === 1 ? '' : 's'} in total.</p>
      </div>`;
      return;
    }

    host.innerHTML = decks.map((d) => {
      const ci = d.color_identity && d.color_identity.length ? d.color_identity : ['C'];
      const bar = ci.map((c) => `<i style="background:${MANA_HEX[c]}"></i>`).join('');
      const size = d.card_count;
      const flag = d.format === 'commander' && size !== 100
        ? `<span style="color:var(--warn)">${size}</span>` : size;
      // The commander's illustration sits behind the tile. Its URL is derived
      // from the cached card image rather than stored, so keep the plain card
      // image as a second try -- artMissing walks it down from there.
      const art = d.commander_art_crop
        ? `<img class="art" src="${esc(d.commander_art_crop)}" alt="" loading="lazy"
                data-fallback="${esc(d.commander_art || '')}" onerror="ui.artMissing(this)">
           <span class="scrim"></span>`
        : '';
      return `<div class="deck-tile" onclick="ui.openDeck(${d.id})">
        ${art}
        <div class="bar">${bar}</div>
        <h3>${esc(d.name)}</h3>
        <div class="cmdr">${d.commander ? esc(d.commander) : '<span class="faint">No commander set</span>'}</div>
        <div class="meta">
          <span>${d.bracket ? `B${d.bracket} · ` : ''}${flag} cards${d.maybe_count ? ` · ${d.maybe_count} maybe` : ''}</span>
          <span>${d.wins || d.losses ? `${d.wins}–${d.losses} · ` : ''}${d.source === 'manabox' ? 'from CSV' : 'built here'}</span>
        </div>
      </div>`;
    }).join('');
  },

  // A derived art_crop URL that 404s shouldn't leave a broken image in the
  // tile: try the plain card image once, then drop both layers and let the
  // panel show through as it did before.
  artMissing(img) {
    const fallback = img.dataset.fallback;
    img.dataset.fallback = '';
    if (fallback) {
      img.classList.add('full-card');
      img.src = fallback;
      return;
    }
    const scrim = img.parentElement && img.parentElement.querySelector('.scrim');
    if (scrim) scrim.remove();
    img.remove();
  },

  async openDeck(id) {
    state.deck = await api(`/api/decks/${id}`);
    const d = state.deck;

    document.getElementById('deckName').textContent = d.name;
    document.getElementById('deckNotes').value = d.notes || '';

    const s = d.stats;
    document.getElementById('deckSub').innerHTML =
      `${s.total} cards · ${s.lands} lands · avg mana value ${s.avg_cmc} · $${s.value.toLocaleString()}`;

    this.renderDeckCards();
    this.renderCurve(s);
    this.renderBreakdown(s);
    this.renderRoles(d);
    this.loadReport(id);
    this.loadFeedback(id);
    this.checkLegality(id);
    this.loadGames(id);
    this.loadVersions(id);

    document.querySelectorAll('.view').forEach((v) => v.classList.add('hidden'));
    document.getElementById('view-deck').classList.remove('hidden');
    state.view = 'deck';
  },

  async checkLegality(deckId) {
    const host = document.getElementById('legality');
    host.innerHTML = '';
    let r;
    try { r = await api(`/api/decks/${deckId}/legality`); } catch (_) { return; }

    if (!r.checked) {
      host.innerHTML = `<div class="legal-ok">${esc(r.reason)}</div>`;
      return;
    }
    if (r.ok) {
      host.innerHTML = `<div class="legal-ok">Legal ${esc(r.format)} deck: ${r.total} cards${
        r.commander ? `, all inside ${esc(r.commander)}'s colour identity ${pips(r.identity)}` : ''}.</div>`;
      return;
    }

    let html = '<div class="legal-warn">';
    for (const issue of r.issues) {
      html += `<h4>${esc(issue.title)}</h4>`;
      html += issue.cards.map((c) => `<div class="item">
        <span class="nm">${esc(c.name)}</span>
        <span class="why">${esc(c.why)}</span>
        <button class="btn small" onclick="ui.showCard('${c.scryfall_id}')">View</button>
      </div>`).join('');
    }
    if (r.unknown.length) {
      html += `<h4 style="margin-top:10px">${r.unknown.length} card(s) not checked</h4>
        <div class="why">No Scryfall data yet — run a lookup on the Import screen.</div>`;
    }
    host.innerHTML = html + '</div>';
  },

  // --------------------------------------------------------- report card

  async loadReport(deckId) {
    const host = document.getElementById('deckReport');
    if (!state.report || state.report.deckId !== deckId) {
      state.report = null;
      host.innerHTML = '<div class="faint small">Working it out…</div>';
    }
    let r;
    try { r = await api(`/api/decks/${deckId}/report`); }
    catch (e) {
      if (state.deck.id === deckId) host.innerHTML = `<div class="faint small">${esc(e.message)}</div>`;
      return;
    }
    if (state.deck.id !== deckId) return;   // another deck was opened meanwhile
    state.report = { ...r, deckId };

    const row = (part, label, value, note, cls = '') => `
      <button class="report-row" onclick="ui.showReport('${part}')">
        <span class="nm">${label}<span class="faint">${note}</span></span>
        <b class="${cls}">${value}</b>
      </button>`;
    const grade = (g) => (g === 'A' || g === 'B' ? 'good' : g === 'C' ? 'fair' : 'poor');
    const b = r.bracket, w = r.results;
    let html = r.graded ? '' : `<div class="faint small mb">${esc(r.reason)}</div>`;
    if (r.graded) {
      html += row('consistency', 'Consistency', r.consistency.grade,
        `${r.consistency.smooth}% smooth starts`, grade(r.consistency.grade));
      html += row('balance', 'Balance', r.balance.grade, r.balance.short.length
        ? `short on ${esc(r.balance.short[0].label.toLowerCase())}` : 'every role covered',
        grade(r.balance.grade));
      html += row('speed', 'Speed', r.speed.label, `average mana value ${r.speed.average}`);
    }
    if (state.deck.format === 'commander') {
      html += row('bracket', 'Bracket', b.yours || (b.floor < 5 ? `${b.floor}+` : 5), b.yours
        ? (b.too_low ? `the list says ${b.floor}${b.floor < 5 ? ' or higher' : ''}` : `${esc(b.yours_name)}, set by you`)
        : b.floor === 1 ? 'nothing rules out 1 or 2' : `${esc(b.name)}${b.floor < 5 ? ' or higher' : ''}`,
        b.too_low ? 'poor' : '');
    }
    html += row('results', 'Results', w.games ? `${w.rate}%` : '—',
      w.games ? `${w.games} game${w.games === 1 ? '' : 's'} logged` : 'no games logged');
    host.innerHTML = html;
  },

  showReport(part) {
    const r = state.report;
    if (!r) return;
    const line = (k, v) => `<div class="r"><span>${k}</span><span>${v}</span></div>`;
    if (part === 'bracket') return this.showBracket();

    if (part === 'consistency') {
      const c = r.consistency;
      return this.modal(`<h3>Consistency: ${c.grade}</h3>
        <p class="small muted">${esc(c.advice)}</p>
        <div class="breakdown">
          ${line('Smooth starts', `${c.smooth}%`)}
          ${line('Short of mana by turn four', `${c.short}%`)}
          ${line('Flooded by turn four', `${c.flooded}%`)}
          ${line('First hands with two to five lands', `${c.playable}%`)}
        </div>
        <p class="faint small mt">From 3,000 simulated games. Short means fewer than four lands
          and cheap ramp cards seen by turn four; flooded means seven lands or more. Hands outside
          two to five lands are mulliganed. Colours, tapped lands and card draw aren't counted.</p>`);
    }
    if (part === 'balance') {
      const b = r.balance;
      return this.modal(`<h3>Balance: ${b.grade}</h3>
        <p class="small muted">${b.short.length
          ? `Below the usual amount of ${b.short.map((s) =>
            `${esc(s.label.toLowerCase())} (${s.by} short)`).join(', ')}.`
          : 'Every role meets the usual starting point.'}</p>
        <div class="breakdown">${b.roles.map((x) =>
          line(esc(x.label), `${x.n} / ${x.target}`)).join('')}</div>
        <p class="faint small mt">Measured against rough Commander starting points, so a deck with
          an unusual plan can score low and be fine. Roles are estimated from card text; open a
          card to correct one.</p>`);
    }
    if (part === 'speed') {
      const s = r.speed;
      return this.modal(`<h3>Speed: ${s.label}</h3>
        <p class="small muted">Not a grade. Slow decks win too, if the table is slow.</p>
        <div class="breakdown">
          ${line('Average mana value, without lands', s.average)}
          ${line('Ramp costing two or less', s.cheap_ramp)}
          ${s.commander_turn ? line('Commander usually castable by', s.commander_turn > s.last_turn
            ? `after turn ${s.last_turn}` : `turn ${s.commander_turn}`) : ''}
        </div>
        <p class="faint small mt">The commander turn is the middle result of 3,000 simulated games.
          It ignores colours and cost reductions.</p>`);
    }
    const w = r.results;
    return this.modal(`<h3>Results</h3>
      <div class="breakdown">
        ${line('Won', w.win)}${line('Lost', w.loss)}${line('Drew', w.draw)}
        ${w.games ? line('Win rate', `${w.rate}%`) : ''}
      </div>
      <p class="faint small mt">${w.games < 10
        ? 'Log at least ten games before reading much into this. ' : ''}An even share of a
        four-player table is 25%.</p>`);
  },

  showBracket() {
    const b = state.report.bracket;
    const cards = (list) => list.map((c) => (c.scryfall_id
      ? `<button class="chip" onclick="ui.showCard('${esc(c.scryfall_id)}')">${esc(c.name)}</button>`
      : `<span class="chip">${esc(c.name)}</span>`)).join('');
    const holding = b.reasons.filter((r) => r.floor === b.floor && b.floor > 1);

    this.modal(`<h3>${b.floor === 1 ? 'Fits any bracket' : `Bracket ${b.floor}${b.floor < 5 ? ' or higher' : ''}`}</h3>
      <p class="small muted">${b.floor === 1
        ? `Nothing in the list rules out bracket 1 or 2. Bracket 1 is for theme decks that
           aren't built to win, so most decks like this are a 2 or above.`
        : `${esc(b.name)} is the lowest bracket whose limits this list fits. To fit a lower one,
           look at: ${holding.map((r) => esc(r.title)).join(', ')}.`}</p>
      ${b.reasons.map((r) => `<div class="section-head"><h4>${esc(r.title)}</h4>
          <span class="n">${r.floor > 1 ? `needs ${r.floor}${r.floor < 5 ? '+' : ''}` : 'fine anywhere'}</span></div>
        <div class="chips">${cards(r.cards)}</div>
        <p class="faint small">${esc(r.why)}</p>`).join('')}
      ${b.reasons.some((r) => r.title.includes('combo')) ? ''
        : '<div class="section-head"><h4>Two-card combos</h4></div>'}
      <div class="row small">${b.combos_checked
        ? `<span class="faint">${b.reasons.some((r) => r.title.includes('combo'))
          ? 'Combos checked with' : 'None found by'} Commander Spellbook.</span>`
        : `<span class="faint grow">Not checked yet, so the bracket could be higher.</span>
           <button class="btn small" id="bracketCombos" onclick="ui.checkBracketCombos()">Check combos</button>`}</div>
      <label class="field mt"><span>Your bracket for this deck</span>
        <select onchange="ui.setBracket(this.value)">
          <option value="0">Not set</option>
          ${Object.entries(b.names).map(([n, name]) =>
            `<option value="${n}" ${+n === b.yours ? 'selected' : ''}>${n}: ${esc(name)}</option>`).join('')}
        </select></label>
      ${b.too_low ? `<p class="small" style="color:var(--bad)">The list has cards bracket ${b.yours}
        doesn't allow. Tell the table before you play it as one.</p>` : ''}
      <p class="faint small">Brackets also depend on how you mean to play, so the final call is
        yours. Deck Lab keeps its suggestions inside the bracket you set.${b.unknown
          ? ` ${b.unknown} card(s) have no details yet and weren't fully checked.` : ''}
        Rules from <a href="https://magic.wizards.com/en/formats/commander" target="_blank"
        rel="noopener">Wizards</a> as of ${esc(b.rules_date)}; Game Changers list from
        ${esc(b.list_date)}.</p>`);
  },

  async checkBracketCombos() {
    const btn = document.getElementById('bracketCombos'), deckId = state.deck.id;
    btn.disabled = true;
    btn.textContent = 'Checking…';
    try { await api(`/api/decks/${deckId}/combos`); }
    catch (e) {
      btn.disabled = false;
      btn.textContent = 'Check combos';
      return toast(e.message, true);
    }
    await this.loadReport(deckId);
    // Only redraw the window if it's still the one on screen.
    if (btn.isConnected && state.deck.id === deckId) this.showBracket();
  },

  async setBracket(value) {
    const deckId = state.deck.id;
    try {
      await api(`/api/decks/${deckId}`, {
        method: 'PATCH', body: JSON.stringify({ bracket: +value }),
      });
    } catch (e) { return toast(e.message, true); }
    await this.loadReport(deckId);
    if (document.querySelector('.modal') && state.deck.id === deckId) this.showBracket();
  },

  // --------------------------------------------------------------- roles

  renderRoles(d) {
    document.getElementById('deckRoles').innerHTML = d.roles.map((r) => `
      <button class="role-row" onclick="ui.showRole('${r.role}')"
              title="A rough starting point is about ${r.target}">
        <span>${esc(r.label)}</span>
        <span class="val ${r.n < r.target ? 'short' : ''}">${r.n} / ${r.target}</span>
        <span class="track"><i style="width:${Math.min(100, (r.n / r.target) * 100)}%"></i></span>
      </button>`).join('')
      + '<div class="faint small mt">Estimated from card text. Open a card to correct it.</div>';
  },

  showRole(role) {
    const info = state.deck.roles.find((r) => r.role === role);
    const cards = state.deck.cards.filter((c) => (role === 'lands'
      ? front(c.type_line).includes('Land') : c.roles.includes(role)));
    this.modal(`<h3>${esc(info.label)}: ${info.n}</h3>
      ${cards.map((c) => `<div class="rank-row" style="cursor:pointer"
          onclick="ui.showCard('${c.scryfall_id}')">
        <span class="n">${c.quantity}×</span><span class="nm">${esc(c.name)}</span>
      </div>`).join('') || '<div class="faint small">None in this deck.</div>'}`);
  },

  async saveRoles(name, reset) {
    const picked = [...document.querySelectorAll('#cardRoles input:checked')].map((i) => i.value);
    await api('/api/roles', {
      method: 'POST', body: JSON.stringify({ name, roles: reset ? null : picked }),
    });
    toast(reset ? 'Back to the estimate' : 'Roles saved');
    this.refreshBehind();
    if (reset) this.showCard(state.cardOpen);
  },

  // --------------------------------------------------------------- games

  async loadGames(deckId) {
    let g;
    try { g = await api(`/api/decks/${deckId}/games`); } catch (_) { return; }
    document.getElementById('deckGames').innerHTML = g.games.length
      ? `<div class="mb"><b>${g.win}–${g.loss}${g.draw ? `–${g.draw}` : ''}</b>
           <span class="faint small">${g.rate}% won</span></div>
         <div style="max-height:190px;overflow-y:auto">${g.games.map((x) => `
           <div class="version-row"><span class="nm" title="${esc(x.notes || '')}">
             ${{ win: 'Won', loss: 'Lost', draw: 'Drew' }[x.result]}${x.opponents ? ` vs ${esc(x.opponents)}` : ''}
             <span class="faint">${esc(x.played_on)}${x.notes ? ` · ${esc(x.notes)}` : ''}</span></span>
             <button class="btn small ghost" title="Delete this game"
                     onclick="ui.deleteGame(${x.id})">×</button></div>`).join('')}</div>`
      : '<div class="faint small">No games logged yet.</div>';
  },

  logGame() {
    const d = new Date();
    const today = [d.getFullYear(), d.getMonth() + 1, d.getDate()]
      .map((n) => String(n).padStart(2, '0')).join('-');
    this.modal(`<h3>Log a game</h3>
      <label class="field"><span>Date</span>
        <input type="date" id="gameDate" value="${today}" max="${today}"></label>
      <label class="field"><span>Against (optional)</span>
        <input type="text" id="gameOpp" placeholder="Atraxa, Krenko, Edgar Markov"></label>
      <label class="field"><span>Notes (optional)</span>
        <input type="text" id="gameNotes" placeholder="Flooded out on turn six"></label>
      <div class="row">
        <button class="btn primary" onclick="ui.saveGame('win')">Won</button>
        <button class="btn" onclick="ui.saveGame('loss')">Lost</button>
        <button class="btn" onclick="ui.saveGame('draw')">Draw</button>
      </div>`);
  },

  async saveGame(result) {
    try {
      await api(`/api/decks/${state.deck.id}/games`, {
        method: 'POST',
        body: JSON.stringify({
          result,
          played_on: document.getElementById('gameDate').value,
          opponents: document.getElementById('gameOpp').value,
          notes: document.getElementById('gameNotes').value,
        }),
      });
      this.closeModal();
      this.loadGames(state.deck.id);
      this.loadReport(state.deck.id);
    } catch (e) { toast(e.message, true); }
  },

  async deleteGame(id) {
    if (!confirm('Delete this game?')) return;
    await api(`/api/games/${id}`, { method: 'DELETE' });
    this.loadGames(state.deck.id);
    this.loadReport(state.deck.id);
  },

  // -------------------------------------------------------------- combos

  async findCombos() {
    this.modal('<h3>Combos</h3><p class="small muted">Asking Commander Spellbook…</p>', 'wide');
    const deckId = state.deck.id;
    let r;
    try { r = await api(`/api/decks/${deckId}/combos`); }
    catch (e) { this.closeModal(); return toast(e.message, true); }

    const row = (c) => `<details class="combo-card">
      <summary><b>${c.cards.map(esc).join(' + ')}</b>
        <div class="small muted">${c.produces.map(esc).join(', ')}</div>
        ${c.missing.map((m) => `<span class="chip ${m.owned ? 'free' : 'conflict'}">${
          m.owned ? 'you own' : 'need'} ${esc(m.name)}</span>
          <button class="btn small" onclick="event.preventDefault();
            ui.comboAdd(${arg(m.name)}, ${m.owned})">${m.owned ? 'Add to deck' : 'Wishlist'}</button>`).join(' ')}
        ${c.also_needs.length ? `<div class="faint small">Also needs: ${c.also_needs.map(esc).join(', ')}</div>` : ''}
      </summary>
      ${c.prerequisites ? `<div class="steps">${esc(c.prerequisites)}</div>` : ''}
      <div class="steps">${esc(c.description)}</div>
      <a class="small" href="${esc(c.url)}" target="_blank" rel="noopener">View on Commander Spellbook</a>
    </details>`;

    this.modal(`<h3>Combos</h3>
      <div class="section-head"><h4>In this deck</h4><span class="n">${r.included.length}</span></div>
      ${r.included.map(row).join('') || '<div class="faint small">No known combos in this deck.</div>'}
      <div class="section-head"><h4>One card away</h4><span class="n">${r.almost_total}</span></div>
      ${r.almost.map(row).join('') || '<div class="faint small">Nothing close.</div>'}
      ${r.almost_total > r.almost.length ? `<div class="faint small">Showing ${r.almost.length}:
        cards you own first, then the most popular.</div>` : ''}
      <p class="faint small mt">Combo data from
        <a href="https://commanderspellbook.com" target="_blank" rel="noopener">Commander Spellbook</a>.</p>`, 'wide');
    this.loadReport(deckId);   // the bracket can count these now
  },

  async comboAdd(name, owned) {
    try {
      await api(owned ? `/api/decks/${state.deck.id}/cards` : '/api/wishlist', {
        method: 'POST', body: JSON.stringify({ name, quantity: 1 }),
      });
      toast(owned ? `Added ${name} to the deck` : `Added ${name} to the wishlist`);
      if (owned) this.openDeck(state.deck.id);
    } catch (e) { toast(e.message, true); }
  },

  renderDeckCards() {
    const groups = {
      Commander: [], Creature: [], Instant: [], Sorcery: [], Artifact: [],
      Enchantment: [], Planeswalker: [], Battle: [], Land: [], Other: [],
    };

    for (const c of state.deck.cards) {
      if (c.is_commander) { groups.Commander.push(c); continue; }
      const t = c.type_line || '';
      const key = Object.keys(groups).find((k) => k !== 'Commander' && k !== 'Other' && t.includes(k));
      groups[key || 'Other'].push(c);
    }

    let html = '';
    for (const [label, cards] of Object.entries(groups)) {
      if (!cards.length) continue;
      const n = cards.reduce((a, c) => a + c.quantity, 0);
      html += `<div class="section-head"><h4>${label}</h4><span class="n">${n}</span></div>
        <div class="card-list">${cards.map((c) => this.cardRow(c)).join('')}</div>`;
    }
    const maybe = state.deck.maybeboard || [];
    if (maybe.length) {
      const n = maybe.reduce((a, c) => a + c.quantity, 0);
      html += `<div class="section-head">
          <h4>Maybeboard</h4><span class="n">${n}</span>
          <span class="faint small">candidates — not counted in the deck,
            its curve, its legality, or what you've committed copies to</span>
        </div>
        <div class="card-list">${maybe.map((c) => this.cardRow(c, true)).join('')}</div>`;
    }

    document.getElementById('deckCards').innerHTML = html
      || `<div class="empty"><h3>Empty deck</h3><p>Add cards with the box above.</p></div>`;
  },

  cardRow(c, maybe = false) {
    // Warn when a card is committed to more decks than you physically own.
    const elsewhere = (c.also_in || []).map((d) =>
      `<span class="chip conflict">also in ${esc(d.name)}</span>`).join('');
    const shortfall = c.owned < c.quantity
      ? `<span class="chip conflict">own ${c.owned}</span>` : '';
    const cmdr = c.is_commander ? '<span class="chip cmdr">commander</span>' : '';

    return `<div class="card-row with-actions ${c.is_commander ? 'is-commander' : ''}
                 ${maybe ? 'is-maybe' : ''}"
                 onclick="ui.showCard('${c.scryfall_id}')">
      <i class="spine" style="${spineStyle(c.color_identity)}"></i>
      <span class="qty">${c.quantity}×</span>
      <span class="name">${esc(c.name)}</span>
      <span class="type" title="${esc(c.type_line || '')}">${esc(front(c.type_line) || '—')}</span>
      <span class="chips">${cmdr}${shortfall}${elsewhere}</span>
      <span class="cost mono" title="${esc(c.mana_cost || '')}">${esc(front(c.mana_cost))}</span>
      <span class="actions" onclick="event.stopPropagation()">
        ${maybe ? '' : `<button
          title="${c.is_commander ? 'Remove as commander' : 'Make commander, or add as a partner'}"
          onclick="ui.setCommander('${c.scryfall_id}', ${!c.is_commander})">${c.is_commander ? '☆' : '★'}</button>`}
        ${c.is_commander ? '' : `<button
          title="${maybe ? 'Move into the deck' : 'Move to the maybeboard'}"
          onclick="ui.setMaybe('${c.scryfall_id}', ${!maybe})">${maybe ? '↑' : '?'}</button>`}
        <button title="Add a copy" onclick="ui.bump('${c.scryfall_id}', 1)">+</button>
        <button class="rm" title="Remove" onclick="ui.bump('${c.scryfall_id}', -1)">−</button>
      </span>
    </div>`;
  },

  async setMaybe(scryfallId, maybe) {
    await api(`/api/decks/${state.deck.id}/cards/${scryfallId}`, {
      method: 'PATCH', body: JSON.stringify({ category: maybe ? 'maybe' : '' }),
    });
    toast(maybe ? 'Moved to the maybeboard' : 'Moved into the deck');
    this.openDeck(state.deck.id);
  },

  renderCurve(s) {
    const max = Math.max(1, ...Object.values(s.curve));
    let html = '';
    for (let i = 0; i <= 7; i++) {
      const n = s.curve[i] || 0;
      const blocks = Math.round((n / max) * 16);
      html += `<div class="col" title="${n} card(s) at mana value ${i}${i === 7 ? '+' : ''}">
        <div class="blocks">${'<i></i>'.repeat(blocks)}</div>
        <div class="lbl">${i === 7 ? '7+' : i}</div>
      </div>`;
    }
    document.getElementById('curve').innerHTML = html;
  },

  renderBreakdown(s) {
    const total = Object.values(s.colors).reduce((a, b) => a + b, 0) || 1;
    document.getElementById('colorBar').innerHTML = COLORS
      .filter((c) => s.colors[c])
      .map((c) => `<i style="background:${MANA_HEX[c]};width:${(s.colors[c] / total) * 100}%"
                      title="${c}: ${s.colors[c]}"></i>`)
      .join('');

    const rows = Object.entries(s.types)
      .sort((a, b) => b[1] - a[1])
      .map(([k, v]) => `<div class="r"><span>${k}</span><span>${v}</span></div>`);
    rows.push(`<div class="r"><span>Average mana value</span><span>${s.avg_cmc}</span></div>`);
    document.getElementById('breakdown').innerHTML = rows.join('');
  },

  // ------------------------------------------- card search with preview

  async searchCards() {
    const input = document.getElementById('addCardInput');
    const menu = document.getElementById('comboMenu');
    const q = input.value.trim();

    state.comboPick = null;
    if (q.length < 2) { menu.classList.add('hidden'); return; }

    clearTimeout(state.comboTimer);
    state.comboTimer = setTimeout(async () => {
      let data;
      // Scope the search to this deck so results respect the commander's colours.
      const url = `/api/cardsearch?q=${encodeURIComponent(q)}`
        + (state.deck ? `&deck_id=${state.deck.id}` : '');
      try { data = await api(url); }
      catch (_) { return; }

      state.comboOpts = [];
      let html = '';

      // A non-null identity means a commander is set and results are filtered.
      if (data.identity) {
        html += `<div class="combo-note">Limited to your commander's colours
                   ${pips(data.identity)}</div>`;
      }

      for (const card of data.results) {
        html += `<div class="combo-group">${esc(card.name)}
                   ${card.owned ? `· you own ${card.owned}` : '· not owned'}</div>`;
        for (const p of card.printings) {
          const i = state.comboOpts.length;
          state.comboOpts.push(p);
          html += `<div class="combo-opt" data-i="${i}"
                        onmouseenter="ui.comboHover(${i})" onclick="ui.comboChoose(${i})">
            ${p.image_small ? `<img src="${p.image_small}" alt="">` : ''}
            <span class="nm">${esc(p.type_line || '')}</span>
            <span class="set">${esc(p.set_code || '')} ${esc(p.collector_number || '')}</span>
            ${p.owned ? `<span class="own">${p.owned}×</span>` : ''}
            ${p.owned > 1 ? `<button class="all" title="Add every copy you own"
              onclick="event.stopPropagation(); ui.comboChoose(${i}, ${p.owned})">all ${p.owned}</button>` : ''}
          </div>`;
        }
      }

      // Names Scryfall knows but the collection doesn't have yet.
      if (data.suggestions && data.suggestions.length) {
        html += '<div class="combo-group">Not in your collection</div>';
        for (const name of data.suggestions) {
          const i = state.comboOpts.length;
          state.comboOpts.push({ name, unowned: true });
          html += `<div class="combo-opt" data-i="${i}"
                        onmouseenter="ui.comboHover(${i})" onclick="ui.comboChoose(${i})">
            <span class="nm">${esc(name)}</span>
            <span class="set">Scryfall</span></div>`;
        }
      }

      if (!state.comboOpts.length) {
        const why = data.identity
          ? 'No matches in your commander\'s colours'
          : 'No matches';
        html += `<div class="combo-opt"><span class="nm faint">${why}</span></div>`;
      }
      menu.innerHTML = html;
      menu.classList.remove('hidden');
      state.comboCursor = -1;
    }, 180);
  },

  comboHover(i) {
    state.comboCursor = i;
    document.querySelectorAll('.combo-opt').forEach((el) =>
      el.classList.toggle('cursor', +el.dataset.i === i));

    // Show the full card art beside the menu.
    const opt = state.comboOpts[i];
    let preview = document.getElementById('comboPreview');
    if (!opt || !opt.image_normal) { if (preview) preview.remove(); return; }
    if (!preview) {
      preview = document.createElement('div');
      preview.id = 'comboPreview';
      preview.className = 'combo-preview';
      document.getElementById('comboMenu').appendChild(preview);
    }
    preview.innerHTML = `<img src="${opt.image_normal}" alt="">`;
    preview.style.top = `${Math.max(0, document.querySelector(`.combo-opt[data-i="${i}"]`).offsetTop - 20)}px`;
  },

  comboChoose(i, qty) {
    const opt = state.comboOpts[i];
    if (!opt) return;
    state.comboPick = opt;
    document.getElementById('addCardInput').value = opt.name;
    this.closeCombo();
    this.addCard(qty);
  },

  comboKey(e) {
    const menu = document.getElementById('comboMenu');
    const open = !menu.classList.contains('hidden');

    if (e.key === 'Enter') {
      e.preventDefault();
      if (open && state.comboCursor >= 0) this.comboChoose(state.comboCursor);
      else this.addCard();
      return;
    }
    if (e.key === 'Escape') { this.closeCombo(); return; }
    if (!open || !state.comboOpts.length) return;

    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const step = e.key === 'ArrowDown' ? 1 : -1;
      const n = state.comboOpts.length;
      this.comboHover((state.comboCursor + step + n) % n);
      const el = document.querySelector(`.combo-opt[data-i="${state.comboCursor}"]`);
      if (el) el.scrollIntoView({ block: 'nearest' });
    }
  },

  closeCombo() {
    document.getElementById('comboMenu').classList.add('hidden');
    state.comboCursor = -1;
  },

  async addCard(qtyOverride) {
    const input = document.getElementById('addCardInput');
    const qtyBox = document.getElementById('addQty');
    const pick = state.comboPick;
    const name = input.value.trim();
    if (!name && !pick) return;

    const quantity = Math.max(1, qtyOverride || parseInt(qtyBox.value, 10) || 1);

    // A picked printing adds that exact version; typed text falls back to name.
    const body = pick && pick.scryfall_id
      ? { scryfall_id: pick.scryfall_id, name: pick.name, quantity }
      : { name: (pick && pick.name) || name, quantity };

    try {
      const r = await api(`/api/decks/${state.deck.id}/cards`, {
        method: 'POST', body: JSON.stringify(body),
      });
      input.value = '';
      state.comboPick = null;
      this.closeCombo();
      toast(`Added ${quantity}x ${r.name}`);
      await this.openDeck(state.deck.id);
      // Stay in the box so several cards can be entered in a row.
      const back = document.getElementById('addCardInput');
      if (back) back.focus();
    } catch (e) { toast(e.message, true); }
  },

  // --------------------------------------------------------------- stats

  async loadStats() {
    const host = document.getElementById('statsBody');
    host.innerHTML = '<div class="faint small">Crunching…</div>';

    let s;
    try { s = await api('/api/collection/stats'); }
    catch (e) { host.innerHTML = `<div class="empty"><h3>${esc(e.message)}</h3></div>`; return; }

    const t = s.totals;
    const bars = (rows, max) => rows.map((r) => `
      <div class="bar-row">
        <span class="lbl">${esc(r.key ?? r.name)}</span>
        <span class="track"><i style="width:${max ? (r.n / max) * 100 : 0}%"></i></span>
        <span class="val">${r.n.toLocaleString()}</span>
      </div>`).join('');

    const colorRows = Object.entries(s.colors)
      .map(([k, n]) => ({ key: k, n }))
      .concat([{ key: 'Colorless', n: s.colorless }]);
    const colorMax = Math.max(1, ...colorRows.map((r) => r.n));

    const typeRows = Object.entries(s.types)
      .map(([k, n]) => ({ key: k, n })).sort((a, b) => b.n - a.n);
    const curveMax = Math.max(1, ...Object.values(s.curve));

    // Value is only as current as the prices behind it, so say when they came
    // from rather than presenting a stale total as fact.
    const priceNote = (t.prices_as_of
      ? `Prices last refreshed ${t.prices_as_of}`
      : 'Prices are from whenever each card was first looked up')
      + (t.prices_undated
        ? ` · ${t.prices_undated.toLocaleString()} never re-priced` : '');

    host.innerHTML = `
      <div class="grid stat-row mb">
        <div class="stat"><div class="k">Total cards</div><div class="v">${t.copies.toLocaleString()}</div></div>
        <div class="stat"><div class="k">Unique printings</div><div class="v">${t.printings.toLocaleString()}</div></div>
        <div class="stat"><div class="k">Distinct names</div><div class="v">${t.distinct_names.toLocaleString()}</div></div>
        <div class="stat"><div class="k">Est. value</div><div class="v">$${t.value.toLocaleString()}</div></div>
      </div>

      <div class="grid stat-row mb">
        <div class="stat"><div class="k">In decks</div><div class="v">${t.assigned.toLocaleString()}</div></div>
        <div class="stat"><div class="k">Unassigned</div><div class="v">${t.unassigned.toLocaleString()}</div></div>
        <div class="stat"><div class="k">Idle value</div><div class="v">$${s.idle_value.toLocaleString()}</div></div>
        <div class="stat"><div class="k">Decks</div><div class="v">${t.decks}</div></div>
      </div>

      <div class="spread mb">
        <span class="small faint" id="priceNote">${esc(priceNote)}</span>
        <button class="btn small" onclick="ui.refreshPrices()">Refresh prices</button>
      </div>

      <div class="panel mb">
        <div class="eyebrow">Collection value over time</div>
        <div id="valueChart"></div>
      </div>

      ${t.unenriched ? `<div class="panel mb"><span class="small">
        ${t.unenriched} card(s) still need a Scryfall lookup — some numbers below will
        be low until that finishes.
        <button class="btn small" onclick="ui.enrich(false)">Look up now</button></span></div>` : ''}

      <div class="stats-grid">
        <div class="panel">
          <div class="eyebrow">Color identity</div>
          <div class="color-bar mb">${colorRows.filter((r) => r.n).map((r) =>
            `<i style="background:${MANA_HEX[r.key] || MANA_HEX.C};
                       width:${(r.n / colorRows.reduce((a, b) => a + b.n, 0)) * 100}%"></i>`).join('')}</div>
          ${bars(colorRows, colorMax)}
          <div class="bar-row" style="margin-top:6px;border-top:1px solid var(--line-soft);padding-top:6px">
            <span class="lbl">Multicolor</span><span class="track"></span>
            <span class="val">${s.multicolor.toLocaleString()}</span></div>
        </div>

        <div class="panel">
          <div class="eyebrow">Card types</div>
          ${bars(typeRows, Math.max(1, ...typeRows.map((r) => r.n)))}
        </div>

        <div class="panel">
          <div class="eyebrow">Mana curve (non-land)</div>
          <div class="curve">${Array.from({ length: 9 }, (_, i) => {
            const n = s.curve[String(i)] || 0;
            return `<div class="col" title="${n} at mana value ${i}${i === 8 ? '+' : ''}">
              <div class="blocks">${'<i></i>'.repeat(Math.round((n / curveMax) * 16))}</div>
              <div class="lbl">${i === 8 ? '8+' : i}</div></div>`;
          }).join('')}</div>
        </div>

        <div class="panel">
          <div class="eyebrow">Rarity</div>
          ${bars(s.rarity, Math.max(1, ...s.rarity.map((r) => r.n)))}
        </div>

        <div class="panel">
          <div class="eyebrow">Top sets</div>
          ${bars(s.sets, Math.max(1, ...s.sets.map((r) => r.n)))}
        </div>

        <div class="panel">
          <div class="eyebrow">Finish &amp; condition</div>
          ${bars(s.finish, Math.max(1, ...s.finish.map((r) => r.n)))}
          <div style="height:8px"></div>
          ${bars(s.condition, Math.max(1, ...s.condition.map((r) => r.n)))}
        </div>

        <div class="panel">
          <div class="eyebrow">Biggest price moves (90 days)</div>
          ${s.movers.map((m) => `<div class="rank-row" style="cursor:pointer"
              onclick="ui.showCard('${m.scryfall_id}')">
            <span class="nm">${esc(m.name)} <span class="faint">since ${esc(m.since)}</span></span>
            <span class="amt">${m.change > 0 ? '▲ +' : '▼ −'}${money(Math.abs(m.change))}</span></div>`).join('')
            || '<div class="faint small">Shows up once a price refresh finds changes.</div>'}
        </div>

        <div class="panel">
          <div class="eyebrow">Most valuable</div>
          ${s.most_valuable.map((c, i) => `<div class="rank-row">
            <span class="n">${i + 1}</span>
            <span class="nm">${esc(c.name)} <span class="faint">${esc(c.set_code || '')}</span></span>
            <span class="amt">$${(c.total || 0).toFixed(2)}</span></div>`).join('')
            || '<div class="faint small">No prices cached yet.</div>'}
        </div>

        <div class="panel">
          <div class="eyebrow">Deepest duplicates</div>
          ${s.duplicates.map((c, i) => `<div class="rank-row">
            <span class="n">${i + 1}</span>
            <span class="nm">${esc(c.name)}</span>
            <span class="amt">${c.owned}×</span></div>`).join('')
            || '<div class="faint small">Nothing with four or more copies.</div>'}
        </div>

        <div class="panel">
          <div class="eyebrow">Cards per deck</div>
          ${bars(s.decks.map((d) => ({ key: d.name, n: d.n })),
                 Math.max(1, ...s.decks.map((d) => d.n)))}
        </div>

        <div class="panel">
          <div class="eyebrow">Binders</div>
          ${bars(s.binders, Math.max(1, ...s.binders.map((r) => r.n)))}
        </div>
      </div>`;
    this.valueChart(document.getElementById('valueChart'), s.history);
  },

  // One line, spaced by real dates so a long gap between refreshes looks like
  // one. The value axis doesn't start at zero: the question is how it moved.
  valueChart(host, points) {
    if (points.length < 2) {
      host.innerHTML = `<div class="faint small">${points.length
        ? `Tracking started ${esc(points[0].day)} at ${money(points[0].value)}. ` : ''}
        A new point is added each day you open this page; refresh prices now and then
        so there's a change to see.</div>`;
      return;
    }
    const W = Math.max(320, host.clientWidth), H = 170, L = 62, R = 12, T = 12, B = 24;
    const at = points.map((p) => new Date(`${p.day}T00:00`).getTime());
    const values = points.map((p) => p.value);
    let lo = Math.min(...values), hi = Math.max(...values);
    const pad = (hi - lo) * 0.1 || hi * 0.05 || 1;
    lo = Math.max(0, lo - pad); hi += pad;
    const x = (t) => L + ((t - at[0]) / (at[at.length - 1] - at[0])) * (W - L - R);
    const y = (v) => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
    const label = (v) => (hi - lo < 10 ? money(v) : `$${Math.round(v).toLocaleString()}`);
    const last = points.length - 1;

    host.innerHTML = `<div class="vchart">
      <svg viewBox="0 0 ${W} ${H}" height="${H}" role="img"
           aria-label="Collection value from ${money(values[0])} on ${esc(points[0].day)}
             to ${money(values[last])} on ${esc(points[last].day)}">
        ${[0, 1, 2, 3].map((i) => lo + ((hi - lo) * i) / 3).map((v) => `
          <line class="grid-line" x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}"/>
          <text x="${L - 8}" y="${y(v) + 3}" text-anchor="end">${label(v)}</text>`).join('')}
        <text x="${L}" y="${H - 6}">${esc(points[0].day)}</text>
        <text x="${W - R}" y="${H - 6}" text-anchor="end">${esc(points[last].day)}</text>
        <polyline class="line" points="${points.map((p, i) => `${x(at[i])},${y(p.value)}`).join(' ')}"/>
        <line class="cross" y1="${T}" y2="${H - B}" visibility="hidden"/>
        <circle class="dot" r="4" cx="${x(at[last])}" cy="${y(values[last])}"/>
      </svg><div class="tip hidden"></div></div>
      <details class="small faint mt"><summary>Show as a table</summary>
        <div class="vtable breakdown">${points.slice().reverse().map((p) =>
          `<div class="r"><span>${esc(p.day)} · ${p.copies.toLocaleString()} cards</span>
            <span>${money(p.value)}</span></div>`).join('')}</div></details>`;

    const svg = host.querySelector('svg'), tip = host.querySelector('.tip');
    const cross = host.querySelector('.cross'), dot = host.querySelector('.dot');
    const mark = (i) => {
      dot.setAttribute('cx', x(at[i])); dot.setAttribute('cy', y(values[i]));
      cross.setAttribute('x1', x(at[i])); cross.setAttribute('x2', x(at[i]));
    };
    svg.addEventListener('pointermove', (e) => {
      const box = svg.getBoundingClientRect();
      const mx = ((e.clientX - box.left) / box.width) * W;
      let i = 0;
      at.forEach((t, j) => { if (Math.abs(x(t) - mx) < Math.abs(x(at[i]) - mx)) i = j; });
      mark(i);
      cross.setAttribute('visibility', 'visible');
      tip.textContent = `${points[i].day} · ${money(values[i])}`;
      tip.classList.remove('hidden');
      const px = (x(at[i]) / W) * box.width;
      tip.style.left = `${px > box.width / 2 ? px - tip.offsetWidth - 10 : px + 10}px`;
    });
    svg.addEventListener('pointerleave', () => {
      mark(last); cross.setAttribute('visibility', 'hidden'); tip.classList.add('hidden');
    });
  },

  async bump(scryfallId, delta) {
    const card = [...state.deck.cards, ...(state.deck.maybeboard || [])]
      .find((c) => c.scryfall_id === scryfallId);
    if (!card) return;
    const qty = card.quantity + delta;
    await api(`/api/decks/${state.deck.id}/cards/${scryfallId}`, {
      method: 'PATCH', body: JSON.stringify({ quantity: qty }),
    });
    this.openDeck(state.deck.id);
  },

  async setCommander(scryfallId, on) {
    await api(`/api/decks/${state.deck.id}/cards/${scryfallId}`, {
      method: 'PATCH', body: JSON.stringify(on ? { is_commander: true, quantity: 1 }
                               : { is_commander: false }),
    });
    toast(on ? 'Commander set' : 'No longer a commander');
    this.openDeck(state.deck.id);
  },

  // ----------------------------------------------------------- versions

  async loadVersions(deckId) {
    let versions;
    try { versions = await api(`/api/decks/${deckId}/versions`); } catch (_) { return; }
    state.versions = versions;

    document.getElementById('versions').innerHTML = versions.length
      ? versions.map((v) => `<div class="version-row">
          <span class="nm">${esc(v.label || 'checkpoint')}
            <span class="faint">${esc((v.created_at || '').slice(0, 16))} ·
              ${v.card_count} cards</span></span>
          <button class="btn small" title="Put the deck back to this"
                  onclick="ui.restoreVersion(${v.id})">Restore</button>
        </div>`).join('')
      : `<div class="faint small">Nothing saved yet. One is recorded automatically
         before a pasted list or an applied batch of Deck Lab changes.</div>`;
  },

  async saveVersion() {
    const label = prompt('Name this checkpoint', new Date().toLocaleString());
    if (label === null) return;
    try {
      await api(`/api/decks/${state.deck.id}/versions`, {
        method: 'POST', body: JSON.stringify({ label }),
      });
      toast('Checkpoint saved');
      this.loadVersions(state.deck.id);
    } catch (e) { toast(e.message, true); }
  },

  async restoreVersion(id) {
    const v = (state.versions || []).find((x) => x.id === id);
    const what = v ? `"${v.label}" (${v.card_count} cards)` : 'that version';
    if (!confirm(`Replace this deck's cards with ${what}?\n\n`
      + 'The deck as it stands now is recorded first, so this can be undone.')) return;

    const r = await api(`/api/decks/${state.deck.id}/versions/${id}/restore`,
                        { method: 'POST' });
    toast(`Restored ${r.restored} cards`);
    this.openDeck(state.deck.id);
  },

  // -------------------------------------------------------- sample hand

  sampleHand() {
    if (!state.deck) return;

    // The commander starts in the command zone, not the library, so it is not
    // part of what you shuffle. Everything else goes in once per copy.
    const library = [];
    for (const c of state.deck.cards) {
      if (c.is_commander) continue;
      for (let i = 0; i < c.quantity; i++) library.push(c);
    }
    if (!library.length) return toast('Nothing to draw — this deck is empty', true);

    state.hand = { library, deck: [], drawn: [], mulligans: 0 };

    const cmdr = state.deck.cards.filter((c) => c.is_commander);
    this.modal(`
      <h3>Sample hand</h3>
      <p class="small muted">${cmdr.length
        ? `${cmdr.map((c) => esc(c.name)).join(' and ')} ${cmdr.length > 1
          ? "start in the command zone, so they aren't"
          : "starts in the command zone, so it isn't"} shuffled in.`
        : 'No commander set, so the whole list is shuffled together.'}</p>
      <div class="note mb" id="handNote"></div>
      <div id="handCards" class="hand"></div>
      <div class="row mt">
        <button class="btn primary" onclick="ui.drawHand(0)">Shuffle &amp; draw 7</button>
        <button class="btn" onclick="ui.mulligan()">Mulligan</button>
        <button class="btn" onclick="ui.drawOne()">Draw one</button>
      </div>`, 'wide');
    this.drawHand(0);
  },

  drawHand(mulligans) {
    const h = state.hand;
    h.mulligans = mulligans;
    h.deck = shuffle(h.library.slice());
    h.drawn = h.deck.splice(0, 7);
    this.renderHand();
  },

  mulligan() { this.drawHand(state.hand.mulligans + 1); },

  drawOne() {
    const h = state.hand;
    if (!h.deck.length) return toast('Nothing left in the library', true);
    h.drawn.push(h.deck.shift());
    this.renderHand();
  },

  renderHand() {
    const h = state.hand;
    const lands = h.drawn.filter((c) => (c.type_line || '').includes('Land')).length;

    // London mulligan: you always draw seven and put one card per mulligan on
    // the bottom, so say how many rather than dealing a shorter hand.
    const bottom = h.mulligans
      ? ` · mulligan ${h.mulligans} — put ${h.mulligans} back on the bottom`
      : '';
    document.getElementById('handNote').textContent =
      `${h.drawn.length} cards · ${lands} land${lands === 1 ? '' : 's'} · `
      + `${h.deck.length} left in library${bottom}`;

    document.getElementById('handCards').innerHTML = h.drawn.map((c) => {
      const img = c.image_normal || c.image_small;
      return `<figure class="hand-card" title="${esc(c.type_line || '')}">
        ${img ? `<img src="${esc(img)}" alt="${esc(c.name)}" loading="lazy">`
              : `<span class="no-img">${esc(c.name)}</span>`}
        <figcaption>${esc(c.name)}</figcaption>
      </figure>`;
    }).join('');
  },

  async saveNotes() {
    const notes = document.getElementById('deckNotes').value;
    if (notes === (state.deck.notes || '')) return;
    await api(`/api/decks/${state.deck.id}`, {
      method: 'PATCH', body: JSON.stringify({ notes }),
    });
    state.deck.notes = notes;
    toast('Notes saved');
  },

  async newDeck() {
    const name = prompt('Name this deck');
    if (!name) return;
    try {
      const r = await api('/api/decks', { method: 'POST', body: JSON.stringify({ name }) });
      await this.openDeck(r.id);
      this.pasteList();
    } catch (e) { toast(e.message, true); }
  },

  pasteList() {
    this.modal(`
      <h3>Paste a decklist</h3>
      <p class="small muted mb">One card per line, like <span class="mono">1 Sol Ring</span>.
         Set codes and <span class="mono">Commander</span> / <span class="mono">Deck</span>
         headers are understood. Anything you own is matched against your collection;
         the rest is looked up on Scryfall.</p>
      <textarea id="bulkText" rows="14" placeholder="Commander
1 Ozai, the Phoenix King

Deck
1 Goblin Bombardment
1 Vengeful Bloodwitch
10 Mountain"></textarea>
      <label class="row small faint mt">
        <input type="checkbox" id="bulkReplace" style="width:auto">
        Replace everything currently in this deck
      </label>
      <div class="row mt">
        <button class="btn primary" onclick="ui.runBulk()">Add cards</button>
      </div>
      <div id="bulkResult" class="mt"></div>`);
    setTimeout(() => document.getElementById('bulkText').focus(), 50);
  },

  async runBulk() {
    const text = document.getElementById('bulkText').value;
    if (!text.trim()) return toast('Paste a list first', true);

    const replace = document.getElementById('bulkReplace').checked;
    const host = document.getElementById('bulkResult');
    host.innerHTML = '<span class="faint small">Adding cards…</span>';

    try {
      const r = await api(`/api/decks/${state.deck.id}/bulk`, {
        method: 'POST', body: JSON.stringify({ text, replace }),
      });
      // A line can carry several copies ("6 Forest"), so lines and cards differ.
      const summary = r.cards === r.total_cards
        ? `${r.cards} cards added, from all ${r.total} lines`
        : `${r.cards} of ${r.total_cards} cards added `
          + `(${r.added.length} of ${r.total} lines)`;
      const aside = r.maybe ? ` · ${r.maybe} on the maybeboard` : '';
      host.innerHTML = `
        <div class="change-row add"><span class="op">+</span>
          <span class="nm">${summary}${aside}</span></div>
        ${r.skipped.length ? `<div class="section-head"><h4>Skipped</h4>
          <span class="n">${r.skipped.length}</span></div>
          ${r.skipped.map((s) => `<div class="change-row">
            <span class="nm small">${esc(s)}</span></div>`).join('')}` : ''}`;
      toast(`Added ${r.cards} cards`);
      const id = state.deck.id;
      await this.openDeck(id);
      // openDeck swaps the view, so bring the results back into focus.
      if (r.skipped.length) this.modal(host.innerHTML
        + '<p class="small muted mt">Everything else was added to the deck.</p>');
    } catch (e) {
      host.innerHTML = `<div class="change-row remove"><span class="op">!</span>
        <span class="nm small">${esc(e.message)}</span></div>`;
    }
  },

  async renameDeck() {
    const name = prompt('New name', state.deck.name);
    if (!name) return;
    await api(`/api/decks/${state.deck.id}`, {
      method: 'PATCH', body: JSON.stringify({ name }),
    });
    this.openDeck(state.deck.id);
  },

  async copyDeck() {
    const r = await api(`/api/decks/${state.deck.id}/copy`, { method: 'POST' });
    toast(`Created "${r.name}"`);
    this.openDeck(r.id);
  },

  async deleteDeck() {
    if (!confirm(`Delete "${state.deck.name}"? This can't be undone.`)) return;
    await api(`/api/decks/${state.deck.id}`, { method: 'DELETE' });
    toast('Deck deleted');
    this.go('decks');
  },

  async exportDeck() {
    const text = await api(`/api/decks/${state.deck.id}/export`);
    const blob = new Blob([text], { type: 'text/plain' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `${state.deck.name.replace(/[^\w\s-]/g, '')}.txt`;
    a.click();
    URL.revokeObjectURL(a.href);
  },

  // ------------------------------------------------------- buy what's missing

  async buyMissing(includeBasics) {
    const basics = !!includeBasics;
    let r;
    try {
      r = await api(`/api/decks/${state.deck.id}/missing?include_basics=${basics}`);
    } catch (e) { return toast(e.message, true); }

    const basicsToggle = `<label class="row small faint mt">
      <input type="checkbox" style="width:auto" ${basics ? 'checked' : ''}
             onchange="ui.buyMissing(this.checked)"> Include basic lands</label>`;

    if (!r.missing.length) {
      this.modal(`<h3>Nothing to buy</h3>
        <p class="small muted">Every card in this deck is covered by copies you own
        that no other deck has claimed.</p>${basicsToggle}`);
      return;
    }

    const group = (reason, label, note) => {
      const rows = r.missing.filter((c) => c.reason === reason);
      if (!rows.length) return '';
      return `<div class="section-head"><h4>${label}</h4>
          <span class="n">${rows.reduce((a, c) => a + c.need, 0)}</span></div>
        <div class="faint small mb">${note}</div>
        ${rows.map((c) => {
          const each = c.price || 0;
          return `<div class="rank-row">
            <span class="n">${c.need}×</span>
            <span class="nm">${esc(front(c.name))}
              ${c.is_commander ? '<span class="chip cmdr">commander</span>' : ''}
              ${reason === 'in another deck'
                ? `<span class="faint small">own ${c.owned}, ${c.committed_elsewhere} committed</span>`
                : ''}</span>
            <span class="amt">${each ? `$${(each * c.need).toFixed(2)}` : '—'}</span>
          </div>`;
        }).join('')}`;
    };

    this.modal(`
      <h3>Buy missing cards</h3>
      <p class="small muted mb">${r.cards} card(s) across ${r.distinct} name(s) ·
         about <b class="gold">$${r.est_price.toLocaleString()}</b> at cached prices.</p>

      ${group('not owned', 'Not in your collection',
              'No copy of these in your collection.')}
      ${group('in another deck', 'Already sleeved elsewhere',
              'You own these, but every copy is committed to another deck.')}

      ${r.skipped_basics ? `<div class="faint small mt">
        ${r.skipped_basics} basic land(s) hidden.</div>` : ''}
      ${basicsToggle}

      <div class="eyebrow mt">Cart list</div>
      <textarea id="cartText" rows="6" readonly>${esc(r.cart_text)}</textarea>
      <div class="row mt">
        <button class="btn" onclick="ui.copyCart()">Copy list</button>
        <a class="btn primary" style="text-decoration:none" target="_blank" rel="noopener"
           href="${esc(r.tcg_url)}">Open TCGplayer Mass Entry</a>
      </div>
      <div class="faint small mt">The link pre-fills TCGplayer's Mass Entry box.
        If it comes up empty, paste the copied list in instead.</div>`);
  },

  async copyCart() {
    const box = document.getElementById('cartText');
    try {
      await navigator.clipboard.writeText(box.value);
      toast('Cart list copied');
    } catch (_) {
      box.select();
      toast('Press Ctrl+C to copy');
    }
  },

  labFromDeck() {
    this.go('lab');
    setTimeout(() => { document.getElementById('labDeck').value = state.deck.id; }, 120);
  },

  // ---------------------------------------------------------- collection

  async loadCollection(reset) {
    if (reset) state.collOffset = 0;

    const params = new URLSearchParams({
      q: document.getElementById('collSearch').value,
      type_filter: document.getElementById('collType').value,
      deck: document.getElementById('collDeck').value,
      sort: document.getElementById('collSort').value,
      unassigned: document.getElementById('collUnassigned').checked,
      color: [...state.collColors].join(''),
      limit: 200,
      offset: state.collOffset,
    });

    const data = await api(`/api/collection?${params}`);
    const host = document.getElementById('collList');

    if (!data.cards.length && reset) {
      host.innerHTML = `<div class="empty"><h3>Nothing matches</h3>
        <p>Try clearing the filters, or import a CSV if you haven't yet.</p></div>`;
      document.getElementById('collMore').classList.add('hidden');
      return;
    }

    const rows = data.cards.map((c) => {
      const chips = c.decks.map((d) =>
        `<span class="chip">${esc(d.name)}</span>`).join('')
        || '<span class="chip free">unassigned</span>';
      const over = c.assigned > c.owned
        ? `<span class="chip conflict">${c.assigned}/${c.owned} committed</span>` : '';
      return `<div class="card-row" onclick="ui.showCard('${c.scryfall_id}')">
        <i class="spine" style="${spineStyle(c.color_identity)}"></i>
        <span class="qty">${c.owned}×</span>
        <span class="name">${esc(c.name)}</span>
        <span class="type" title="${esc(c.type_line || '')}">${esc(front(c.type_line) || (c.enriched ? '—' : 'looking up…'))}</span>
        <span class="chips">${over}${chips}</span>
        <span class="cost mono" title="${esc(c.mana_cost || '')}">${esc(front(c.mana_cost))}</span>
      </div>`;
    }).join('');

    if (reset) host.innerHTML = `<div class="card-list">${rows}</div>`;
    else host.querySelector('.card-list').insertAdjacentHTML('beforeend', rows);

    document.getElementById('collSub').textContent =
      `${data.totals.printings || 0} unique printings · ${data.totals.copies || 0} total copies`;
    document.getElementById('collMore').classList.toggle('hidden', data.cards.length < 200);
  },

  loadMore() {
    state.collOffset += 200;
    this.loadCollection(false);
  },

  async showCard(scryfallId) {
    const c = await api(`/api/card/${scryfallId}`);
    const decks = c.decks.length
      ? c.decks.map((d) => `<span class="chip">${esc(d.name)}${d.is_commander ? ' ★' : ''}</span>`).join(' ')
      : '<span class="faint small">Not in any deck</span>';
    state.cardOpen = scryfallId;
    state.cardCopies = c.copies;
    const copies = c.copies.map((p, i) => `<div class="copy-row">
      <span class="grow">${esc(p.binder_name || 'Collection')} · ${esc(p.foil)}${
        p.price ? ` · ${money(p.price)}` : ''}</span>
      <button class="btn small" title="One fewer" onclick="ui.editCopies(${i}, -1)">−</button>
      <span class="mono">${p.quantity}</span>
      <button class="btn small" title="One more" onclick="ui.editCopies(${i}, 1)">+</button>
    </div>`).join('');
    const isLand = front(c.type_line).includes('Land');

    this.modal(`
      <div class="card-detail">
        <div>${c.image_normal
          ? `<img src="${c.image_normal}" alt="${esc(c.name)}">`
          : '<div class="empty small">No image cached</div>'}</div>
        <div>
          <h3>${esc(c.name)}</h3>
          <div class="faint small mb">${esc(c.type_line || '')} · ${esc(c.set_code || '')} ·
            ${esc(c.rarity || '')} ${c.price ? `· ${money(c.price)}` : ''}</div>
          <div>${pips(c.color_identity)} <span class="mono small">${esc(c.mana_cost || '')}</span></div>
          ${c.oracle_text ? `<div class="oracle">${esc(c.oracle_text)}</div>` : ''}
          <div class="eyebrow mt">In decks</div>
          <div class="chips">${decks}</div>
          <div class="eyebrow mt">Copies</div>
          ${copies || '<span class="faint small">None</span>'}
          <div class="row mt" style="flex-wrap:wrap">
            <button class="btn small" onclick="ui.addCopy('normal')">Add a copy</button>
            <button class="btn small" onclick="ui.addCopy('foil')">Add a foil</button>
            <button class="btn small" onclick="ui.wishCard(${arg(c.name)}, '${c.scryfall_id}')">Add to wishlist</button>
          </div>
          ${isLand ? '' : `<div class="eyebrow mt">Role</div>
          <div class="row small" id="cardRoles" style="flex-wrap:wrap">
            ${Object.entries(ROLE_NAMES).map(([k, label]) => `<label class="row small">
              <input type="checkbox" style="width:auto" value="${k}" ${c.roles.includes(k) ? 'checked' : ''}
                     onchange="ui.saveRoles(${arg(c.name)})"> ${label}</label>`).join('')}
            ${c.roles_saved ? `<button class="btn small ghost"
              onclick="ui.saveRoles(${arg(c.name)}, true)">Use the estimate</button>` : ''}
          </div>`}
          ${c.scryfall_uri ? `<a class="btn small mt" style="display:inline-block;text-decoration:none"
            href="${c.scryfall_uri}" target="_blank" rel="noopener">View on Scryfall</a>` : ''}
        </div>
      </div>`);
  },

  // The card window sits over a view whose numbers it can change.
  refreshBehind() {
    if (state.view === 'deck') {
      return api(`/api/decks/${state.deck.id}`).then((d) => {
        state.deck = d;
        this.renderDeckCards();
        this.renderRoles(d);
        this.loadReport(d.id);
      });
    }
    if (state.view === 'collection') this.loadCollection(true);
    if (state.view === 'wishlist') this.loadWishlist();
    this.loadFootStats();
    return null;
  },

  async editCopies(i, delta) {
    const { price, ...copy } = state.cardCopies[i];
    try {
      await api('/api/collection/cards', {
        method: 'PATCH',
        body: JSON.stringify({
          ...copy, scryfall_id: state.cardOpen, quantity: copy.quantity + delta,
          condition: copy.condition || '', language: copy.language || '',
          binder_name: copy.binder_name || '',
        }),
      });
      this.showCard(state.cardOpen);
      this.refreshBehind();
    } catch (e) { toast(e.message, true); }
  },

  async addCopy(foil, scryfallId) {
    try {
      const r = await api('/api/collection/cards', {
        method: 'POST',
        body: JSON.stringify({ scryfall_id: scryfallId || state.cardOpen, foil }),
      });
      toast(`${r.name}: ${r.quantity} added here`);
      if (!scryfallId) this.showCard(state.cardOpen);
      this.refreshBehind();
    } catch (e) { toast(e.message, true); }
  },

  // Name first, then the exact printing. The window stays open so a stack of
  // new cards can be entered one after another.
  addToCollection() {
    this.modal(`<h3>Add cards you own</h3>
      <input type="text" id="ownSearch" autocomplete="off" placeholder="Card name">
      <div id="ownResults" class="mt"></div>`);
    const box = document.getElementById('ownSearch');
    box.addEventListener('input', debounce(async () => {
      const q = box.value.trim();
      if (q.length < 2) return;
      let names;
      try { names = await api(`/api/cardnames?q=${encodeURIComponent(q)}`); }
      catch (e) { return toast(e.message, true); }
      if (q !== box.value.trim()) return;   // a later keystroke got there first
      document.getElementById('ownResults').innerHTML = names.slice(0, 12).map((n) =>
        `<div class="rank-row" style="cursor:pointer" onclick="ui.pickPrinting(${arg(n)})">
           <span class="nm">${esc(n)}</span></div>`).join('')
        || '<div class="faint small">No card by that name.</div>';
    }, 220));
    box.focus();
  },

  async pickPrinting(name) {
    const host = document.getElementById('ownResults');
    host.innerHTML = '<div class="faint small">Finding printings…</div>';
    let list;
    try { list = await api(`/api/printings?name=${encodeURIComponent(name)}`); }
    catch (e) { host.innerHTML = ''; return toast(e.message, true); }
    host.innerHTML = `<div class="eyebrow">${esc(name)}: which printing?</div>` + (list.map((p) => `
      <div class="copy-row"><span class="grow">${esc(p.set_name)}
          <span class="faint mono">${esc(p.set_code)} ${esc(p.collector_number)}</span></span>
        ${Object.entries(p.finishes).map(([finish, price]) => `<button class="btn small"
          onclick="ui.addCopy('${finish}', '${p.scryfall_id}')">+ ${finish}${
            price ? ` ${money(price)}` : ''}</button>`).join('')}
      </div>`).join('') || '<div class="faint small">No paper printings found.</div>');
  },

  // ------------------------------------------------------------ wishlist

  async loadWishlist() {
    const host = document.getElementById('wishBody');
    let r;
    try {
      r = await api(`/api/wishlist?include_basics=${document.getElementById('wishBasics').checked}`
        + `&include_maybe=${document.getElementById('wishMaybe').checked}`);
    } catch (e) { return toast(e.message, true); }
    state.wish = r.cards;

    document.getElementById('wishSub').textContent = r.cards.length
      ? `${r.copies} card(s) to buy, about ${money(r.est_price)} at cached prices`
        + (r.unpriced ? ` · ${r.unpriced} without a price` : '')
        + (r.skipped_basics ? ` · ${r.skipped_basics} basic land(s) hidden` : '')
      : 'What all your decks are short of, plus anything you add.';

    if (!r.cards.length) {
      host.innerHTML = `<div class="empty"><h3>Nothing to buy</h3>
        <p>Your collection covers every deck. Add a card above to keep an eye on it.</p></div>`;
      return;
    }
    host.innerHTML = `
      <div class="row mb">
        <a class="btn primary" style="text-decoration:none" target="_blank" rel="noopener"
           href="${esc(r.tcg_url)}">Open TCGplayer Mass Entry</a>
        <button class="btn" onclick="ui.copyCart()">Copy list</button>
      </div>
      ${r.cards.map((c, i) => `<div class="rank-row">
        <span class="n">${c.need}×</span>
        <span class="nm">${esc(front(c.name))}
          ${c.decks.map((d) => `<span class="chip">${esc(d)}</span>`).join(' ')}
          ${c.extra ? '<span class="chip free">added by you</span>' : ''}
          ${c.owned ? `<span class="faint small">own ${c.owned}</span>` : ''}</span>
        <span class="amt">${c.price ? money(c.price * c.need) : '—'}</span>
        <button class="btn small" title="Add to your collection" onclick="ui.gotIt(${i})">Got it</button>
        ${c.extra ? `<button class="btn small ghost" title="Take off the wishlist"
          onclick="ui.unwish(${i})">×</button>` : ''}
      </div>`).join('')}
      <textarea id="cartText" rows="5" class="mt" readonly>${esc(r.cart_text)}</textarea>`;
  },

  async wishCard(name, scryfallId) {
    try {
      const r = await api('/api/wishlist', {
        method: 'POST', body: JSON.stringify({ name, scryfall_id: scryfallId || null }),
      });
      toast(`${r.name} is on the wishlist`);
      if (state.view === 'wishlist') this.loadWishlist();
      return true;
    } catch (e) { toast(e.message, true); return false; }
  },

  async addWish() {
    const box = document.getElementById('wishName');
    const name = box.value.trim();
    if (name && await this.wishCard(name)) box.value = '';
  },

  async unwish(i) {
    await api(`/api/wishlist?name=${encodeURIComponent(state.wish[i].name)}`, { method: 'DELETE' });
    this.loadWishlist();
  },

  async gotIt(i) {
    const c = state.wish[i];
    try {
      await api('/api/wishlist/got', {
        method: 'POST', body: JSON.stringify({ scryfall_id: c.scryfall_id, quantity: c.need }),
      });
      toast(`Added ${c.need}× ${front(c.name)} to your collection`);
      this.loadWishlist();
      this.loadFootStats();
    } catch (e) { toast(e.message, true); }
  },

  // ------------------------------------------------------------- deck lab

  async loadLab() {
    const decks = await api('/api/decks');
    const sel = document.getElementById('labDeck');
    const current = sel.value;
    sel.innerHTML = decks.map((d) =>
      `<option value="${d.id}">${esc(d.name)} — ${d.card_count} cards</option>`).join('');
    if (current) sel.value = current;
    this.labDeckChanged();

    const settings = await api('/api/settings');

    const claudeBtn = document.getElementById('labClaudeBtn');
    claudeBtn.disabled = !settings.claude_api_key_set;
    claudeBtn.title = settings.claude_api_key_set
      ? `Send this prompt to ${settings.claude_model || 'claude-opus-5'} and read the reply back in`
      : 'Add a Claude API key in Settings to ask directly';

    const geminiBtn = document.getElementById('labGeminiBtn');
    geminiBtn.disabled = !settings.gemini_api_key_set;
    geminiBtn.title = settings.gemini_api_key_set
      ? `Send this prompt to ${settings.gemini_model || 'gemini-helium'} and read the reply back in`
      : 'Add a Gemini API key in Settings to ask directly';

    const localBtn = document.getElementById('labLocalBtn');
    localBtn.disabled = !settings.local_endpoint;
    localBtn.title = settings.local_endpoint
      ? `Send this prompt to ${settings.local_endpoint}`
      : 'Set a model endpoint in Settings to ask directly';

    // Coming back to this page mid-call must not unlock the buttons.
    if (state.labCall) this.lockLab(true);
  },

  async labDeckChanged() {
    const deckId = document.getElementById('labDeck').value;
    if (!deckId) return;
    const notes = await api(`/api/lab/notes?deck_id=${deckId}`);
    document.getElementById('labNotes').innerHTML = notes.length
      ? `<div class="section-head"><h4>Saved sessions</h4><span class="n">${notes.length}</span></div>
         ${notes.map((n) => `<div class="change-row">
           <span class="nm">${esc(n.title)} <span class="faint small">${esc(n.created_at)}</span></span>
           <button class="btn small" onclick="ui.loadNote(${n.id})">Open</button>
           <button class="btn small danger" onclick="ui.deleteNote(${n.id})">Delete</button>
         </div>`).join('')}`
      : '';
  },

  labPreset(text) {
    document.getElementById('labQuestion').value = text;
    this.buildPrompt();
  },

  async buildPrompt() {
    const deckId = +document.getElementById('labDeck').value;
    if (!deckId) return toast('Pick a deck first', true);
    const r = await api('/api/lab/prompt', {
      method: 'POST',
      body: JSON.stringify({
        deck_id: deckId,
        question: document.getElementById('labQuestion').value,
        include_collection: document.getElementById('labIncludeColl').checked,
        include_offcolor: document.getElementById('labIncludeOff').checked,
      }),
    });
    document.getElementById('labPrompt').value = r.prompt;
    document.getElementById('promptSize').textContent =
      `${r.chars.toLocaleString()} characters`;
  },

  async copyPrompt() {
    const text = document.getElementById('labPrompt').value;
    if (!text) { await this.buildPrompt(); }
    try {
      await navigator.clipboard.writeText(document.getElementById('labPrompt').value);
      toast('Prompt copied — paste it into Claude');
    } catch (_) {
      document.getElementById('labPrompt').select();
      toast('Press Ctrl+C to copy');
    }
  },

  // Every direct-model button does the same dance: lock the buttons so a slow
  // answer can't be asked for twice, write the reply into step 2 as it arrives,
  // and read the suggestions straight out of it. The status line stays put
  // afterwards, so a failure can still be read after its toast has gone.
  async askModel(path) {
    if (state.labCall) return;
    const deckId = +document.getElementById('labDeck').value;
    if (!deckId) return toast('Pick a deck first', true);

    const now = Date.now();
    const call = {
      abort: new AbortController(), phase: 'building', model: '',
      chars: 0, sent: 0, started: now, heard: now,
    };
    state.labCall = call;
    this.lockLab(true);
    this.drawLabCall();
    const timer = setInterval(() => this.drawLabCall(), 1000);
    const took = () => this.elapsed(Date.now() - call.started);

    const box = document.getElementById('labResponse');
    let reply = '';
    try {
      const res = await fetch(path, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: call.abort.signal,
        body: JSON.stringify({
          deck_id: deckId,
          question: document.getElementById('labQuestion').value,
          include_collection: document.getElementById('labIncludeColl').checked,
          include_offcolor: document.getElementById('labIncludeOff').checked,
        }),
      });
      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.detail || `Request failed (${res.status})`);
      }

      await this.readLines(res, (msg) => {
        call.heard = Date.now();
        if (msg.type === 'error') throw new Error(msg.detail);
        if (msg.type === 'start') {
          call.phase = 'waiting';
          call.model = msg.model;
          call.sent = msg.prompt.length;
          document.getElementById('labPrompt').value = msg.prompt;
          document.getElementById('promptSize').textContent =
            `${call.sent.toLocaleString()} characters`;
        } else if (msg.type === 'thinking') {
          call.phase = 'thinking';
        } else if (msg.type === 'text') {
          // Suggestions left from an earlier reply don't belong under this one.
          const first = !reply;
          if (first) { document.getElementById('labChanges').innerHTML = ''; this.hidePeek(); }
          call.phase = 'writing';
          reply += msg.text;
          call.chars = reply.length;
          // Follow the text down, unless they've scrolled up to read.
          const follow = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
          box.value = reply;
          if (follow) box.scrollTop = box.scrollHeight;
          if (first) this.showReply(true);
          else this.queueReply();
        } else if (msg.type === 'done') {
          call.phase = 'done';
        }
        this.drawLabCall();
      });
      if (call.phase !== 'done') throw new Error('Deck Manager stopped before the reply finished.');

      const time = took();
      await this.parseResponse();
      const n = state.labChanges.length;
      this.labStatus('good', `${call.model} answered in ${time}. The reply is in step 2, with ${
        n ? `${n} suggested change${n === 1 ? '' : 's'} below it` : 'no swaps to apply'}.`);
      toast(`${call.model} answered`);
    } catch (e) {
      const partial = reply ? ' What arrived so far is in step 2.' : '';
      if (call.abort.signal.aborted) {
        this.labStatus('', `Stopped after ${took()}.${partial}`);
      } else {
        const why = e instanceof TypeError ? 'Lost contact with Deck Manager. Is it still running?' : e.message;
        this.labStatus('bad', `Failed after ${took()}: ${why}${partial}`);
        toast(why, true);
      }
    } finally {
      clearInterval(timer);
      if (reply) this.drawReply();
      state.labCall = null;
      this.lockLab(false);
      this.loadLab();
    }
  },

  // One JSON object per line; a network chunk can end in the middle of one.
  async readLines(res, onLine) {
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop();
      for (const line of lines) if (line) onLine(JSON.parse(line));
    }
  },

  // The deck is locked too: suggestions are checked against whichever deck is
  // picked when the reply lands.
  lockLab(on) {
    for (const id of ['labDeck', 'labClaudeBtn', 'labGeminiBtn', 'labLocalBtn']) {
      document.getElementById(id).disabled = on;
    }
    document.getElementById('labStop').classList.toggle('hidden', !on);
  },

  elapsed(ms) {
    const s = Math.floor(ms / 1000);
    return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m ${s % 60}s`;
  },

  drawLabCall() {
    const c = state.labCall;
    if (!c || c.phase === 'done') return;
    const quiet = Date.now() - c.heard;
    let text = {
      building: 'Building the prompt…',
      waiting: `Sent ${c.sent.toLocaleString()} characters to ${c.model}. Waiting for its first words, which will appear in step 2.`,
      thinking: `${c.model} is thinking. The reply will appear in step 2.`,
      writing: `${c.model} is writing in step 2: ${c.chars.toLocaleString()} characters so far.`,
    }[c.phase];
    if (c.phase === 'waiting' && quiet > 30000) {
      text += ' Still connected; big prompts can take a few minutes.';
    } else if (c.phase !== 'waiting' && quiet > 15000) {
      text += ` Nothing new for ${this.elapsed(quiet)}.`;
    }
    this.labStatus('busy', text, this.elapsed(Date.now() - c.started));
  },

  labStatus(kind, text, time = '') {
    document.getElementById('labStatus').className = `lab-status mb ${kind}`;
    // Only touched when it changes, so a screen reader isn't interrupted every second.
    const msg = document.getElementById('labStatusText');
    if (msg.textContent !== text) msg.textContent = text;
    document.getElementById('labStatusTime').textContent = time;
  },

  // The textarea always holds the raw reply, which is what gets parsed and
  // saved. The formatted view is drawn from it and shown in its place.
  showReply(formatted) {
    const box = document.getElementById('labResponse');
    const view = document.getElementById('labReply');
    const on = formatted && !!box.value.trim();
    box.classList.toggle('hidden', on);
    view.classList.toggle('hidden', !on);
    this.drawReplyToggle();
    if (on) {
      this.drawReply();
      view.scrollTop = 0;
    }
  },

  drawReplyToggle() {
    const box = document.getElementById('labResponse');
    const btn = document.getElementById('labReplyToggle');
    btn.textContent = box.classList.contains('hidden') ? 'Edit or paste' : 'Show formatted';
    btn.classList.toggle('hidden', !box.value.trim());
  },

  toggleReply() {
    const box = document.getElementById('labResponse');
    this.showReply(!box.classList.contains('hidden'));
    // Selected, so pasting a new reply replaces the old one.
    if (!box.classList.contains('hidden')) { box.focus(); box.select(); }
  },

  drawReply() {
    const view = document.getElementById('labReply');
    if (view.classList.contains('hidden')) return;
    // Follow the text down, unless they've scrolled up to read.
    const follow = view.scrollHeight - view.scrollTop - view.clientHeight < 40;
    view.innerHTML = markdown(document.getElementById('labResponse').value);
    if (follow && state.labCall) view.scrollTop = view.scrollHeight;
  },

  // Text can arrive many times a second; once per frame is enough to redraw.
  queueReply() {
    if (state.replyFrame) return;
    state.replyFrame = requestAnimationFrame(() => {
      state.replyFrame = null;
      this.drawReply();
    });
  },

  // A whole reply pasted in is shown formatted; a snippet pasted while editing
  // leaves the editor open.
  replyPasted() {
    const box = document.getElementById('labResponse');
    const whole = box.selectionStart === 0 && box.selectionEnd === box.value.length;
    if (whole) setTimeout(() => this.showReply(true));
  },

  labStop() { state.labCall?.abort.abort(); },

  labClaude() { return this.askModel('/api/lab/claude'); },
  labGemini() { return this.askModel('/api/lab/gemini'); },
  labLocal() { return this.askModel('/api/lab/local'); },

  async parseResponse() {
    const deckId = +document.getElementById('labDeck').value;
    const text = document.getElementById('labResponse').value;
    if (!text.trim()) return toast('Paste a reply first', true);

    const r = await api('/api/lab/parse', {
      method: 'POST', body: JSON.stringify({ deck_id: deckId, text }),
    });
    state.labChanges = r.changes;
    const host = document.getElementById('labChanges');

    if (!r.changes.length) {
      host.innerHTML = `<div class="empty small">
        <p>No swaps found. Ask for changes in a <code>swaps</code> block.</p></div>`;
      return;
    }

    host.innerHTML = `
      <div class="section-head"><h4>Suggested changes</h4><span class="n">${r.changes.length}</span></div>
      ${r.changes.map((c, i) => `<div class="change-row ${c.action}"
          onmouseenter="ui.peekChange(${i}, this)" onmouseleave="ui.hidePeek()">
        <input type="checkbox" checked data-i="${i}" style="width:auto" class="chg">
        <span class="op">${c.action === 'add' ? '+' : '−'}</span>
        <span class="nm" tabindex="0" onfocus="ui.peekChange(${i}, this.parentElement)"
          onblur="ui.hidePeek()">${esc(c.name)}</span>
        ${c.warning ? `<span class="warn">${esc(c.warning)}</span>` : ''}
      </div>`).join('')}
      <button class="btn primary mt" onclick="ui.applyChanges()">Apply selected</button>`;
  },

  // Shows the card beside a suggestion. One the app has never looked up, which
  // is usual for cards you don't own, has its picture fetched by name instead.
  peekChange(i, row) {
    this.hidePeek();
    const c = state.labChanges[i];
    const el = document.createElement('div');
    el.id = 'cardPeek';
    el.className = 'card-peek';
    el.textContent = 'Loading card…';
    const img = new Image();
    img.alt = c.name;
    img.onload = () => el.replaceChildren(img);
    img.onerror = () => { el.textContent = `No picture found for ${c.name}`; };
    img.src = c.image || 'https://api.scryfall.com/cards/named?format=image&version=normal&exact='
      + encodeURIComponent(c.name);
    document.body.appendChild(el);

    // Left of the list, where there's room; over it on a narrow window.
    const r = row.getBoundingClientRect();
    const { offsetWidth: w, offsetHeight: h } = el;
    el.style.left = `${r.left >= w + 20 ? r.left - w - 12 : innerWidth - w - 12}px`;
    el.style.top = `${Math.max(12, Math.min(r.top + r.height / 2 - h / 2, innerHeight - h - 12))}px`;
  },

  hidePeek() { document.getElementById('cardPeek')?.remove(); },

  async applyChanges() {
    const picked = [...document.querySelectorAll('.chg:checked')]
      .map((el) => state.labChanges[+el.dataset.i]);
    if (!picked.length) return toast('Nothing selected', true);

    const deckId = +document.getElementById('labDeck').value;
    const r = await api('/api/lab/apply', {
      method: 'POST', body: JSON.stringify({ deck_id: deckId, changes: picked }),
    });
    toast(`${r.applied.length} applied${r.skipped.length ? `, ${r.skipped.length} skipped` : ''}`);
    if (r.skipped.length) console.warn('Skipped:', r.skipped);
    document.getElementById('labChanges').innerHTML = '';
  },

  async saveNote() {
    const deckId = +document.getElementById('labDeck').value;
    const title = prompt('Name this session', new Date().toLocaleDateString());
    if (!title) return;
    await api('/api/lab/save', {
      method: 'POST',
      body: JSON.stringify({
        deck_id: deckId, title,
        prompt: document.getElementById('labPrompt').value,
        response: document.getElementById('labResponse').value,
      }),
    });
    toast('Session saved');
    this.labDeckChanged();
  },

  async loadNote(id) {
    const notes = await api('/api/lab/notes');
    const n = notes.find((x) => x.id === id);
    if (!n) return;
    document.getElementById('labPrompt').value = n.prompt || '';
    document.getElementById('labResponse').value = n.response || '';
    this.showReply(true);
    this.parseResponse();
  },

  async deleteNote(id) {
    await api(`/api/lab/notes/${id}`, { method: 'DELETE' });
    this.labDeckChanged();
  },

  // --------------------------------------------------------------- import

  pasteCards() {
    this.modal(`<h3>Paste a card list</h3>
      <p class="small muted mb">One card per line, like <span class="mono">2 Sol Ring</span> or
        <span class="mono">1 Sol Ring (C21) 263 *F*</span>.</p>
      <textarea id="pasteText" rows="12"></textarea>
      <button class="btn primary mt" onclick="ui.usePasted()">Continue</button>`);
    document.getElementById('pasteText').focus();
  },

  usePasted() {
    const text = document.getElementById('pasteText').value;
    if (!text.trim()) return toast('Paste a list first', true);
    this.closeModal();
    this.uploadCSV(new File([text], 'Pasted list.txt', { type: 'text/plain' }));
  },

  // Only a ManaBox export is certain to be a whole collection. Replacing
  // everything with what turns out to be a decklist is worth one question.
  askImport(file, r) {
    state.importFile = file;
    this.modal(`<h3>What is this file?</h3>
      <p class="small muted mb">${esc(file.name)}: ${r.copies.toLocaleString()} cards on
        ${r.rows.toLocaleString()} lines (${esc(r.format)}).</p>
      <div class="row" style="flex-wrap:wrap">
        <button class="btn primary" onclick="ui.importAs('add')">Add to my collection</button>
        <button class="btn" onclick="ui.importAs('deck')">Make it a deck</button>
        <button class="btn danger" onclick="ui.importAs('replace')">Replace my collection</button>
      </div>
      <p class="faint small mt">Adding the same file twice counts its cards twice.</p>`);
  },

  importAs(mode) {
    this.closeModal();
    this.uploadCSV(state.importFile, mode);
  },

  async uploadCSV(file, mode = '') {
    // Told apart by content: a backup is a SQLite file whatever it's called.
    if (await file.slice(0, 15).text() === 'SQLite format 3') return this.askRestore(file);
    if (await file.slice(0, 4).text() === 'DM1:') return this.openCode(await file.text());
    const fd = new FormData();
    fd.append('file', file);
    toast(`Reading ${file.name}…`);
    try {
      const r = await api(`/api/import?mode=${mode}`, { method: 'POST', body: fd });
      if (r.needs_choice) return this.askImport(file, r);
      if (r.deck_id) {
        toast(`Made "${r.deck_name}" with ${r.cards} cards`);
        await this.openDeck(r.deck_id);
        if (r.skipped.length) this.modal(`<h3>Skipped</h3>${r.skipped.map((s) =>
          `<div class="change-row"><span class="nm small">${esc(s)}</span></div>`).join('')}`);
        return;
      }
      document.getElementById('importLog').innerHTML = `<div class="panel" style="max-width:640px">
        <div class="eyebrow">Import complete</div>
        <div class="breakdown">
          <div class="r"><span>Rows read</span><span>${r.rows}</span></div>
          <div class="r"><span>Deck binders found</span><span>${r.decks.length}</span></div>
          <div class="r"><span>Cards needing lookup</span><span>${r.needs_lookup}</span></div>
          ${r.edits_kept ? `<div class="r"><span>Your changes kept</span><span>${r.edits_kept}</span></div>` : ''}
        </div>
        ${r.edits_dropped.length ? `<p class="small muted mt">The file has newer counts for these, so
          it replaced the changes you made here: ${r.edits_dropped.map(esc).join(', ')}.</p>` : ''}
        ${r.unmatched.length ? `<p class="small warn mt">Not recognised, so not imported:
          ${r.unmatched.map(esc).join(', ')}.</p>` : ''}
        <div class="chips mt">${r.decks.map((d) => `<span class="chip">${esc(d)}</span>`).join('')}</div>
      </div>`;
      toast(`Imported ${r.rows} rows across ${r.decks.length} decks`);
      this.pollEnrich();
      this.loadFootStats();
    } catch (e) { toast(e.message, true); }
  },

  async enrich(force) {
    await api(`/api/enrich/run?force=${force}`, { method: 'POST' });
    this.pollEnrich();
  },

  async pollEnrich() {
    const s = await api('/api/enrich/status');
    const pct = s.total ? Math.round((s.done / s.total) * 100) : (s.pending ? 0 : 100);
    document.getElementById('enrichBar').style.width = `${pct}%`;
    document.getElementById('enrichMsg').textContent =
      s.pending ? `${s.message} · ${s.pending} still to fetch` : s.message;
    if (s.running) setTimeout(() => this.pollEnrich(), 900);
    else if (state.view === 'collection') this.loadCollection(true);
  },

  async refreshPrices() {
    if (!confirm('Re-check every cached card against Scryfall for a current price?'
      + '\n\nFor a few thousand cards this takes a minute or two.')) return;
    try { await api('/api/prices/refresh', { method: 'POST' }); }
    catch (e) { return toast(e.message, true); }
    toast('Refreshing prices…');
    this.pollPrices();
  },

  // Prices share the enrichment worker, so they share its status endpoint.
  async pollPrices() {
    let s;
    try { s = await api('/api/enrich/status'); } catch (_) { return; }
    const note = document.getElementById('priceNote');
    if (note) note.textContent = s.message;
    if (s.running) { setTimeout(() => this.pollPrices(), 900); return; }
    toast(s.message);
    if (state.view === 'stats') this.loadStats();
  },

  // ------------------------------------------------------- backup/export

  // Both responses carry Content-Disposition: attachment, so pointing the
  // window at them downloads the file and leaves the page where it is.
  backupDb() {
    toast('Preparing a database snapshot…');
    window.location.href = '/api/backup';
  },

  async sendBackup(file, confirmed) {
    const fd = new FormData();
    fd.append('file', file);
    return api(`/api/backup/restore?confirm=${confirmed}`, { method: 'POST', body: fd });
  },

  async askRestore(file) {
    let r;
    try { r = await this.sendBackup(file, false); }
    catch (e) { return toast(e.message, true); }
    state.restoreFile = file;
    const line = (label, x) => `<div class="r"><span>${label}</span>
      <span>${x.decks} decks, ${x.copies.toLocaleString()} cards</span></div>`;
    this.modal(`<h3>Restore this backup?</h3>
      <p class="small muted">${esc(file.name)} will replace everything in the app: collection,
        decks, games, notes and settings.</p>
      <div class="breakdown mb">${line('In the backup', r.backup)}${line('In the app now', r.current)}</div>
      <p class="faint small mb">What you have now is saved first, in your data folder. API keys
        saved on this computer are kept.</p>
      <button class="btn primary" id="restoreGo" onclick="ui.restoreBackup()">Replace and restore</button>`);
  },

  async restoreBackup() {
    const btn = document.getElementById('restoreGo');
    btn.disabled = true;
    btn.textContent = 'Restoring…';
    try {
      const r = await this.sendBackup(state.restoreFile, true);
      this.modal(`<h3>Backup restored</h3>
        <p class="small muted">${r.decks} decks and ${r.copies.toLocaleString()} cards are back.</p>
        <p class="faint small mt">Your previous data is in <code>${esc(r.safety_copy)}</code>.
          To undo this, restore that file.</p>
        <button class="btn primary mt" onclick="location.reload()">Continue</button>`);
    } catch (e) {
      this.closeModal();
      toast(e.message, true);
    }
  },

  exportCollection() {
    window.location.href = '/api/collection/export';
  },

  // --------------------------------------------------------------- theme

  renderThemes() {
    const now = document.documentElement.dataset.theme || 'slate';
    document.getElementById('themes').innerHTML = THEMES.map(([id, name, note]) => `
      <button class="theme-opt" data-theme="${id}" aria-pressed="${id === now}"
              onclick="ui.setTheme('${id}')">
        <span class="swatch"><i></i><i></i><i></i></span>
        <b>${name}</b><span class="faint">${note}</span>
      </button>`).join('');
  },

  async setTheme(id) {
    document.documentElement.dataset.theme = id;
    this.renderThemes();
    try { await api('/api/settings', { method: 'POST', body: JSON.stringify({ theme: id }) }); }
    catch (_) { toast("Couldn't save the theme, so it will reset next time", true); }
  },

  // ------------------------------------------------------------- settings

  async setOpenIn(box) {
    const open_in = box.checked ? 'tab' : 'window';
    try {
      await api('/api/settings', { method: 'POST', body: JSON.stringify({ open_in }) });
      toast(`Next time, the app opens in ${box.checked ? 'a browser tab' : 'its own window'}`);
    } catch (e) {
      box.checked = !box.checked;
      toast(e.message, true);
    }
  },

  async loadSettings() {
    this.renderThemes();
    const s = await api('/api/settings');
    document.getElementById('setOpenTab').checked = s.open_in === 'tab';
    document.getElementById('setClaudeModel').value = s.claude_model || '';
    document.getElementById('setGeminiModel').value = s.gemini_model || '';
    document.getElementById('setEndpoint').value = s.local_endpoint || '';
    document.getElementById('setModel').value = s.local_model || '';
    this.showKey('setClaudeKey', 'claudeKeyState', 'claudeKeyClear', s.claude_api_key_set);
    this.showKey('setGeminiKey', 'geminiKeyState', 'geminiKeyClear', s.gemini_api_key_set);
    this.showKey('setLocalKey', 'localKeyState', 'localKeyClear', s.local_api_key_set);
    this.loadStorage();
  },

  // A saved key never comes back from the server, so the box always starts
  // empty and the placeholder carries the state instead.
  showKey(inputId, stateId, clearId, stored) {
    const input = document.getElementById(inputId);
    input.value = '';
    input.placeholder = stored ? 'A key is saved — type a new one to replace it' : '';
    document.getElementById(stateId).textContent =
      stored ? 'Key saved.' : 'No key saved yet.';
    document.getElementById(clearId).disabled = !stored;
  },

  async removeKey(key) {
    if (!confirm('Remove the saved key?')) return;
    await api('/api/settings', {
      method: 'POST', body: JSON.stringify({ [key]: '' }),
    });
    toast('Key removed');
    this.loadSettings();
  },

  // ---------------------------------------------------------- data folder

  async loadStorage() {
    let s;
    try { s = await api('/api/storage'); } catch (_) { return; }
    state.storage = s;

    document.getElementById('dataPath').textContent = s.path;
    document.getElementById('dataSize').textContent = `${fmtSize(s.db_bytes)} database`;

    const input = document.getElementById('setDataDir');
    if (document.activeElement !== input) input.value = s.path;
    input.disabled = s.locked;

    const note = document.getElementById('dataNote');
    note.textContent = s.note
      || (s.locked ? 'DECKMANAGER_DATA is set, so this folder is fixed until you clear it.' : '');
    note.classList.toggle('hidden', !note.textContent);

    document.getElementById('dataMoveBtn').disabled = s.locked;
    const def = document.getElementById('dataDefaultBtn');
    def.disabled = s.locked || s.is_default;
    def.title = s.is_default ? 'Already the default folder' : `Move back to ${s.default_path}`;
  },

  async openDataFolder() {
    try { await api('/api/storage/open', { method: 'POST' }); }
    catch (e) { toast(e.message, true); }
  },

  useDefaultData() {
    if (state.storage) this.moveData(state.storage.default_path);
  },

  async moveData(where) {
    const target = String(where || document.getElementById('setDataDir').value).trim();
    if (!target) { toast('Type a folder first', true); return; }
    if (state.storage && target === state.storage.path) { toast('Already there'); return; }
    if (!confirm(`Move your collection database to ${target}?`)) return;

    try {
      const r = await api('/api/storage', {
        method: 'POST',
        body: JSON.stringify({ path: target }),
      });
      state.storage = r;
      this.loadStorage();
      if (r.adopted) {
        // A different database is in play now, so every list on screen is
        // stale. Simplest honest answer: start the page over.
        toast('Using the database already in that folder — reloading');
        setTimeout(() => location.reload(), 900);
      } else {
        toast(r.moved ? 'Data moved' : 'Data folder set');
        this.loadFootStats();
      }
    } catch (e) { toast(e.message, true); }
  },

  async saveSettings() {
    const payload = {
      claude_model: document.getElementById('setClaudeModel').value.trim(),
      gemini_model: document.getElementById('setGeminiModel').value.trim(),
      local_endpoint: document.getElementById('setEndpoint').value.trim(),
      local_model: document.getElementById('setModel').value.trim(),
    };
    // An empty key box means "leave the saved key alone", not "erase it" --
    // Remove key is the only thing that clears one.
    for (const [field, setting] of [['setClaudeKey', 'claude_api_key'],
                                    ['setGeminiKey', 'gemini_api_key'],
                                    ['setLocalKey', 'local_api_key']]) {
      const typed = document.getElementById(field).value.trim();
      if (typed) payload[setting] = typed;
    }

    await api('/api/settings', { method: 'POST', body: JSON.stringify(payload) });
    toast('Settings saved');
    this.loadSettings();
  },

  async resetAll() {
    if (!confirm('Erase every deck, card, and note?')) return;
    if (!confirm('Really erase everything? There is no undo.')) return;
    try {
      await api('/api/reset', { method: 'POST' });
      toast('Everything erased. Import a CSV to start again.');
      this.loadFootStats();
    } catch (e) { toast(e.message, true); }
  },

  // -------------------------------------------------------------- updates

  showVersion(v) {
    const el = document.getElementById('versionLine');
    el.textContent = `v${v.current || ''}`;
    el.classList.toggle('has-update', !!v.update_available);
    el.title = v.update_available
      ? `Version ${v.latest} is available`
      : 'Check for a newer build';
  },

  async checkUpdate(force) {
    let v;
    try { v = await api(`/api/version?force=${force ? 'true' : 'false'}`); }
    catch (_) { if (force) toast("Couldn't reach GitHub", true); return; }

    state.version = v;
    this.showVersion(v);
    const el = document.getElementById('updateBanner');
    if (!v.update_available) {
      el.classList.add('hidden');
      if (force) toast(v.error || `You're on the latest build (v${v.current})`);
      return;
    }

    el.innerHTML = `
      <span class="grow">Version <b>${esc(v.latest)}</b> is available —
        you're on ${esc(v.current)}.</span>
      <a class="btn primary small" style="text-decoration:none"
         href="${esc(v.download_url || '#')}" target="_blank" rel="noopener">Download</a>
      <button class="btn small ghost" onclick="ui.dismissUpdate()">Later</button>
      ${v.notes ? `<div class="notes">${esc(v.notes)}</div>` : ''}`;
    el.classList.remove('hidden');
  },

  dismissUpdate() {
    document.getElementById('updateBanner').classList.add('hidden');
  },

  // ---------------------------------------------------------------- modal

  modal(html, cls = '') {
    const host = document.getElementById('modalHost');
    host.innerHTML = `<div class="modal-bg" onclick="if(event.target===this)ui.closeModal()">
      <div class="modal ${cls}">${html}
        <div class="foot"><button class="btn" onclick="ui.closeModal()">Close</button></div>
      </div></div>`;
  },

  closeModal() { document.getElementById('modalHost').innerHTML = ''; },
};

// ------------------------------------------------------------------- wiring

document.getElementById('nav').addEventListener('click', (e) => {
  const btn = e.target.closest('button');
  if (btn) ui.go(btn.dataset.view);
});

document.getElementById('colorFilter').innerHTML = COLORS
  .map((c) => `<button data-c="${c}" title="${c}"><i class="pip pip-${c}"></i></button>`).join('');

document.getElementById('colorFilter').addEventListener('click', (e) => {
  const btn = e.target.closest('button');
  if (!btn) return;
  const c = btn.dataset.c;
  state.collColors.has(c) ? state.collColors.delete(c) : state.collColors.add(c);
  btn.classList.toggle('on');
  ui.loadCollection(true);
});

['collType', 'collDeck', 'collSort', 'collUnassigned'].forEach((id) =>
  document.getElementById(id).addEventListener('change', () => ui.loadCollection(true)));

document.getElementById('collSearch')
  .addEventListener('input', debounce(() => ui.loadCollection(true), 280));

const drop = document.getElementById('drop');
const fileInput = document.getElementById('csvFile');

document.getElementById('backupFile').addEventListener('change', (e) => {
  if (e.target.files[0]) ui.askRestore(e.target.files[0]);
  e.target.value = '';
});

fileInput.addEventListener('change', (e) => {
  if (e.target.files[0]) ui.uploadCSV(e.target.files[0]);
  e.target.value = '';   // so picking the same file again still counts
});

['dragenter', 'dragover'].forEach((ev) =>
  drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add('over'); }));
['dragleave', 'drop'].forEach((ev) =>
  drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove('over'); }));

drop.addEventListener('drop', (e) => {
  const file = e.dataTransfer.files[0];
  if (file) ui.uploadCSV(file);
});

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') ui.closeModal();
});

document.addEventListener('click', (e) => {
  if (!e.target.closest('.combo')) ui.closeCombo();
});

// Populate the deck filter on the collection view.
api('/api/decks').then((decks) => {
  document.getElementById('collDeck').innerHTML =
    '<option value="">Any deck</option>' +
    decks.map((d) => `<option value="${d.id}">${esc(d.name)}</option>`).join('');
}).catch(() => { /* no decks yet */ });

// The exe is a local server and the browser is only a client, so nothing would
// otherwise tell it the tab closed. This stream lives exactly as long as the
// page does, and the server shuts down a few seconds after the last one drops.
// A stream rather than a polling timer on purpose: background tabs throttle
// timers to a crawl, but an open connection stays open.
function stayConnected() {
  try { state.alive = new EventSource('/api/alive'); }
  catch (_) { /* no EventSource: the server falls back to its own idle timeout */ }
}
stayConnected();

// Leaving for another site in the same tab can freeze this page for the Back
// button rather than close it, stream and all, and the server would run on for
// a page nobody can see. So hang up on the way out, and reconnect on return.
window.addEventListener('pagehide', () => { if (state.alive) state.alive.close(); });
window.addEventListener('pageshow', (e) => { if (e.persisted) stayConnected(); });

// start.js opens the first page.