/* Play: the live table tracker, the game log and standings. Extends `ui`. */

state.play = null;
state.live = null;      // the game being tracked, saved as it changes
state.liveUndo = [];
state.liveTokens = {};  // seat -> what its deck can make, looked up on demand

const COUNTERS = [['poison', 'Poison'], ['energy', 'Energy'], ['experience', 'Experience'], ['rad', 'Rad']];
const COMMON_TOKENS = [['Treasure', ''], ['Clue', ''], ['Food', ''], ['Blood', ''], ['Map', ''],
  ['Soldier', '1/1'], ['Goblin', '1/1'], ['Zombie', '2/2'], ['Spirit', '1/1'], ['Saproling', '1/1'],
  ['Elf Warrior', '1/1'], ['Dragon', '5/5'], ['Beast', '3/3'], ['Angel', '4/4']];

Object.assign(ui, {

  async loadPlay() {
    let r;
    try { r = await api('/api/play'); } catch (e) { return toast(e.message, true); }
    state.play = r;
    // What's on screen is at least as new as what the server has.
    if (!state.live) state.live = r.live;
    this.renderPlay();
  },

  renderPlay() {
    const live = !!state.live;
    document.getElementById('playLive').classList.toggle('hidden', !live);
    document.getElementById('playHome').classList.toggle('hidden', live);
    document.getElementById('playHead').classList.toggle('hidden', live);
    if (live) return this.renderLive();

    if (!document.querySelector('.seat')) this.drawSeats(4);
    const r = state.play;
    document.getElementById('playStandings').innerHTML = r.players.length ? `
      <table class="table"><tr><th>Player</th><th>Games</th><th>Wins</th><th>Rate</th>
        <th title="Wins an evenly matched table would have given">Even share</th></tr>
      ${r.players.map((p) => `<tr><td>${esc(p.name)}${p.you ? ' <span class="faint">you</span>' : ''}</td>
        <td>${p.games}</td><td>${p.wins}</td><td>${p.rate}%</td><td>${p.expected}</td></tr>`).join('')}</table>
      ${r.versus.length ? `<div class="eyebrow mt">Your decks against</div>
        <table class="table"><tr><th>Deck</th><th>Player</th><th>You won</th><th>They won</th><th>Games</th></tr>
        ${r.versus.map((v) => `<tr><td>${esc(v.deck)}</td><td>${esc(v.against)}</td>
          <td>${v.won}</td><td>${v.lost}</td><td>${v.games}</td></tr>`).join('')}</table>` : ''}`
      : '<div class="faint small">Standings appear after your first logged game.</div>';

    document.getElementById('playMatches').innerHTML = r.matches.map((m) => {
      const won = m.players.find((p) => p.won);
      return `<div class="version-row"><span class="nm">${won ? `${esc(won.name)} won${
        won.deck ? ` with ${esc(won.deck)}` : ''}` : 'Draw'}
          <span class="faint">${esc(m.played_on)} · ${m.players.map((p) => esc(p.name)).join(', ')}${
            m.turns ? ` · ${m.turns} turns` : ''}${m.minutes ? ` · ${m.minutes} min` : ''}${
            m.notes ? ` · ${esc(m.notes)}` : ''}</span></span>
        <button class="btn small" title="Make a code so friends can log it too" onclick="ui.shareMatch(${m.id})">Share</button>
        <button class="btn small ghost" title="Delete this game" onclick="ui.deleteMatch(${m.id})">×</button></div>`;
    }).join('') || '<div class="faint small">No games yet.</div>';
  },

  // --------------------------------------------------------------- setup

  drawSeats(n) {
    const old = this.readSeats();
    const you = state.play.seats[0];
    const ids = Array.from({ length: n }, (_, i) => i);
    document.getElementById('seats').innerHTML = ids.map((i) => {
      const s = old[i] || { name: i === 0 ? you.name || 'Me' : '', deck: '' };
      return `<div class="seat"><span class="num">${i + 1}</span>
        <input type="text" class="seat-name" list="seatNames" value="${esc(s.name)}"
               placeholder="Player ${i + 1}" oninput="ui.seatChanged(${i})">
        <input type="text" class="seat-deck" list="seatDecks${i}" value="${esc(s.deck)}"
               placeholder="Deck or commander" oninput="ui.checkTable()">
        <datalist id="seatDecks${i}"></datalist></div>`;
    }).join('');
    document.getElementById('seatNames').innerHTML = state.play.seats
      .filter((p) => p.name).map((p) => `<option value="${esc(p.name)}">`).join('');
    ids.forEach((i) => this.seatChanged(i));
  },

  setSeats(delta) {
    this.drawSeats(Math.max(2, Math.min(6, document.querySelectorAll('.seat').length + delta)));
  },

  person(name) {
    const seats = state.play.seats, key = name.trim().toLowerCase();
    // An unnamed owner still sits down as "Me".
    return seats.find((p) => (p.name || (p.you ? 'Me' : '')).toLowerCase() === key);
  },

  seatChanged(i) {
    const who = this.person(document.querySelectorAll('.seat-name')[i].value);
    document.getElementById(`seatDecks${i}`).innerHTML = (who ? who.decks : [])
      .map((d) => `<option value="${esc(d.name)}">`).join('');
    this.checkTable();
  },

  readSeats() {
    return [...document.querySelectorAll('.seat')].map((el) => {
      const name = el.querySelector('.seat-name').value.trim();
      const deck = el.querySelector('.seat-deck').value.trim();
      const who = this.person(name);
      const same = (d) => d.name.toLowerCase() === deck.toLowerCase();
      // Someone may be playing a deck they borrowed from another person here.
      const owner = deck && [who, ...state.play.seats].find((p) => p && p.decks.some(same));
      const known = owner && owner.decks.find(same);
      return {
        name, deck, pid: who ? who.pid : '',
        owner: known ? owner.pid : '', friend: known ? owner.friend : null, ref: known ? known.ref : 0,
        commanders: known ? known.commanders : [], identity: known ? known.identity : [],
        bracket: known ? known.bracket : null, floor: known ? known.floor : 1,
      };
    });
  },

  // A set bracket counts as is. An estimate is only a minimum, so it counts
  // once it says something: 3 or more.
  checkTable() {
    const seats = this.readSeats().filter((s) => s.deck);
    const known = seats.map((s) => ({ ...s, b: s.bracket || (s.floor >= 3 ? s.floor : 0) })).filter((s) => s.b);
    const host = document.getElementById('tableCheck');
    if (known.length < 2) {
      host.innerHTML = seats.length > 1
        ? '<span class="faint">Set a bracket on your decks to compare the table here.</span>' : '';
      return;
    }
    const low = known.reduce((a, b) => (b.b < a.b ? b : a)), high = known.reduce((a, b) => (b.b > a.b ? b : a));
    const list = known.map((s) => `${esc(s.deck)} ${s.b}${s.bracket || s.b === 5 ? '' : '+'}`).join(' · ');
    host.innerHTML = high.b - low.b >= 2
      ? `<span class="warn">Uneven table: ${esc(high.deck)} is bracket ${high.b} and ${esc(low.deck)} is
          bracket ${low.b}. Worth a word before you start.</span>`
      : `<span class="faint">Brackets look close: ${list}</span>`;
  },

  seatsReady() {
    const seats = this.readSeats().filter((s) => s.name);
    if (seats.length < 2) { toast('Name at least two players', true); return null; }
    if (new Set(seats.map((s) => s.name.toLowerCase())).size < seats.length) {
      toast('Two players have the same name', true); return null;
    }
    return seats;
  },

  startLive() {
    const seats = this.seatsReady();
    if (!seats) return;
    const life = Math.max(1, Math.min(999, +document.getElementById('startLife').value || 40));
    const first = Math.floor(Math.random() * seats.length);
    state.live = {
      started: Date.now(), turn: 1, active: first, first, day: '', monarch: -1, initiative: -1,
      players: seats.map((s) => ({
        ...s, commanders: s.commanders.length ? s.commanders : [s.deck || 'Commander'],
        life, out: false, dmg: {}, casts: [0, 0], counters: {}, tokens: [],
      })),
    };
    state.liveUndo = [];
    state.liveTokens = {};
    this.saveLive();
    this.renderPlay();
    toast(`${seats[first].name} goes first`);
  },

  logOnly() {
    const seats = this.seatsReady();
    if (!seats) return;
    state.logSeats = seats;
    this.finishDialog(seats, false);
  },

  // ---------------------------------------------------------------- live

  saveLive: debounce(() => {
    if (!state.live) return;
    api('/api/play/live', { method: 'PUT', body: JSON.stringify(state.live) })
      .catch(() => toast("Couldn't save the game. Is the app still running?", true));
  }, 300),

  // Every change goes through here, so every change can be undone.
  change(fn) {
    state.liveUndo.push(JSON.stringify(state.live));
    if (state.liveUndo.length > 200) state.liveUndo.shift();
    fn(state.live);
    this.saveLive();
    this.renderLive();
  },

  undoLive() {
    if (!state.liveUndo.length) return toast('Nothing to undo');
    state.live = JSON.parse(state.liveUndo.pop());
    this.saveLive();
    this.renderLive();
  },

  life(i, n) { this.change((g) => { g.players[i].life += n; }); },
  cast(i, c, n) { this.change((g) => { g.players[i].casts[c] = Math.max(0, g.players[i].casts[c] + n); }); },
  counter(i, k, n) {
    this.change((g) => { const c = g.players[i].counters; c[k] = Math.max(0, (c[k] || 0) + n); });
  },
  crown(what, i) { this.change((g) => { g[what] = g[what] === i ? -1 : i; }); },
  toggleOut(i) { this.change((g) => { g.players[i].out = !g.players[i].out; }); },
  dayNight() { this.change((g) => { g.day = g.day === 'Day' ? 'Night' : 'Day'; }); },

  // Commander damage is also ordinary damage, so life moves with it.
  hit(i, from, n) {
    if (n < 0 && !(state.live.players[i].dmg[from] > 0)) return;
    this.change((g) => {
      g.players[i].dmg[from] = (g.players[i].dmg[from] || 0) + n;
      g.players[i].life -= n;
    });
    this.damageDialog(i);
  },

  nextTurn() {
    if (state.live.players.every((p) => p.out)) return;
    this.change((g) => {
      const n = g.players.length;
      do {
        g.active = (g.active + 1) % n;
        if (g.active === g.first) g.turn += 1;
      } while (g.players[g.active].out);
      g.players[g.active].tokens.forEach((t) => { t.tapped = 0; });
    });
  },

  danger(p) {
    if (p.life <= 0) return 'No life left';
    if ((p.counters.poison || 0) >= 10) return '10 poison';
    if (Object.values(p.dmg).some((n) => n >= 21)) return '21 commander damage';
    return '';
  },

  clock() {
    const m = Math.floor((Date.now() - state.live.started) / 60000);
    return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
  },

  renderLive() {
    const g = state.live, now = g.players[g.active];
    this.stayAwake();
    document.getElementById('playLive').innerHTML = `
      <div class="live-bar">
        <div class="grow"><b>Turn ${g.turn}</b> · ${esc(now.name)}
          <span class="faint small" id="liveClock">${this.clock()}</span></div>
        <button class="btn small" onclick="ui.undoLive()" ${state.liveUndo.length ? '' : 'disabled'}>Undo</button>
        <button class="btn small" onclick="ui.dayNight()">${g.day || 'Day / night'}</button>
        <button class="btn small" onclick="ui.roll()">Roll d20</button>
        <button class="btn small" onclick="ui.flip()">Flip coin</button>
        <button class="btn small" onclick="ui.endLive()">End game</button>
        <button class="btn primary" onclick="ui.nextTurn()">Next turn</button>
      </div>
      <div class="table-grid n${g.players.length}">${g.players.map((p, i) => this.seatHtml(p, i)).join('')}</div>`;
  },

  seatHtml(p, i) {
    const g = state.live, danger = this.danger(p);
    const worst = Math.max(0, ...Object.values(p.dmg));
    const step = (label, note, minus, plus, value) => `<div class="tick"><span>${label}
        <span class="faint">${note}</span></span>
      <button aria-label="${label} down" onclick="${minus}">−</button><b>${value}</b>
      <button aria-label="${label} up" onclick="${plus}">+</button></div>`;
    return `<div class="player ${i === g.active ? 'active' : ''} ${p.out ? 'out' : ''}">
      <div class="color-bar">${(p.identity.length ? p.identity : ['C']).map((c) =>
        `<i style="flex:1;background:${MANA_HEX[c]}"></i>`).join('')}</div>
      <div class="spread"><div class="who"><b>${esc(p.name)}</b>
          <span class="faint small">${esc(p.deck)}</span></div>
        <button class="btn small ghost" onclick="ui.toggleOut(${i})">${p.out ? 'Back in' : 'Out'}</button></div>
      ${danger && !p.out ? `<div class="lethal">${danger}</div>` : ''}
      <div class="life">
        <button aria-label="Lose 5" onclick="ui.life(${i}, -5)">−5</button>
        <button aria-label="Lose 1" onclick="ui.life(${i}, -1)">−1</button>
        <strong>${p.life}</strong>
        <button aria-label="Gain 1" onclick="ui.life(${i}, 1)">+1</button>
        <button aria-label="Gain 5" onclick="ui.life(${i}, 5)">+5</button>
      </div>
      <div class="row wrap">
        <button class="btn small" onclick="ui.damageDialog(${i})">Commander damage${worst ? `: ${worst}` : ''}</button>
        <button class="btn small" onclick="ui.tokenDialog(${i})">Add token</button>
        <button class="btn small" onclick="ui.counterDialog(${i})">Counters</button>
        <button class="btn small ${g.monarch === i ? 'primary' : 'ghost'}" onclick="ui.crown('monarch', ${i})">Monarch</button>
        <button class="btn small ${g.initiative === i ? 'primary' : 'ghost'}" onclick="ui.crown('initiative', ${i})">Initiative</button>
      </div>
      ${p.commanders.map((c, n) => step(esc(front(c)), `cast, tax ${p.casts[n] * 2}`,
        `ui.cast(${i}, ${n}, -1)`, `ui.cast(${i}, ${n}, 1)`, p.casts[n])).join('')}
      ${Object.entries(p.counters).filter(([, n]) => n).map(([k, n]) =>
        step(esc((COUNTERS.find(([id]) => id === k) || [k, k])[1]), '',
          `ui.counter(${i}, ${arg(k)}, -1)`, `ui.counter(${i}, ${arg(k)}, 1)`, n)).join('')}
      ${p.tokens.map((t, n) => `<div class="tick token"><span>${esc(t.name)}
          <span class="faint">${esc(t.pt)}${t.tapped ? ` · ${t.tapped} tapped` : ''}</span></span>
        <button title="Tap one" onclick="ui.token(${i}, ${n}, 'tap')">⟳</button>
        <button aria-label="One fewer" onclick="ui.token(${i}, ${n}, 'less')">−</button><b>${t.n}</b>
        <button aria-label="One more" onclick="ui.token(${i}, ${n}, 'more')">+</button></div>`).join('')}
    </div>`;
  },

  token(i, n, what) {
    this.change((g) => {
      const list = g.players[i].tokens, t = list[n];
      if (what === 'more') t.n += 1;
      if (what === 'less') t.n -= 1;
      // Past the last one, tapping starts over with all of them untapped.
      if (what === 'tap') t.tapped = t.tapped >= t.n ? 0 : t.tapped + 1;
      t.tapped = Math.min(t.tapped, t.n);
      if (t.n <= 0) list.splice(n, 1);
    });
  },

  damageDialog(i) {
    const g = state.live, p = g.players[i];
    this.modal(`<h3>Commander damage to ${esc(p.name)}</h3>
      <p class="small muted mb">21 from one commander is lethal. Life goes down with it.</p>
      ${g.players.map((o, s) => (s === i ? '' : o.commanders.map((c, n) => {
        const from = `${s}:${n}`;
        return `<div class="tick"><span>${esc(front(c))} <span class="faint">${esc(o.name)}</span></span>
          <button aria-label="One less" onclick="ui.hit(${i}, '${from}', -1)">−</button><b>${p.dmg[from] || 0}</b>
          <button aria-label="One more" onclick="ui.hit(${i}, '${from}', 1)">+</button>
          <button aria-label="Five more" onclick="ui.hit(${i}, '${from}', 5)">+5</button></div>`;
      }).join(''))).join('')}`);
  },

  counterDialog(i) {
    this.modal(`<h3>Counters for ${esc(state.live.players[i].name)}</h3>
      <div class="row wrap mb">${COUNTERS.map(([k, label]) => `<button class="btn"
        onclick="ui.closeModal();ui.counter(${i}, '${k}', 1)">${label}</button>`).join('')}</div>
      <div class="row"><input type="text" id="counterName" maxlength="30" placeholder="Something else, like Storm"
          onkeydown="if (event.key === 'Enter') ui.customCounter(${i})">
        <button class="btn" onclick="ui.customCounter(${i})">Add</button></div>`);
  },

  customCounter(i) {
    const name = document.getElementById('counterName').value.trim();
    if (!name) return;
    this.closeModal();
    this.counter(i, name, 1);
  },

  // -------------------------------------------------------------- tokens

  async tokenDialog(i) {
    const p = state.live.players[i];
    const pick = (name, pt) => `<button class="chip" onclick="ui.addToken(${i}, ${arg(name)}, ${arg(pt)})">${
      esc(name)} <span class="faint">${esc(pt)}</span></button>`;
    this.modal(`<h3>Token for ${esc(p.name)}</h3>
      ${p.ref ? `<div class="eyebrow mt">From ${esc(p.deck)}</div>
        <div class="chips" id="deckTokens"><span class="faint small">Looking them up…</span></div>` : ''}
      <div class="eyebrow mt">Common</div>
      <div class="chips">${COMMON_TOKENS.map(([n, pt]) => pick(n, pt)).join('')}</div>
      <div class="eyebrow mt">Other</div>
      <div class="row"><input type="text" id="tokenName" maxlength="60" placeholder="Name">
        <input type="text" id="tokenPt" maxlength="9" placeholder="2/2" class="qty-input">
        <button class="btn" onclick="ui.addToken(${i}, document.getElementById('tokenName').value,
          document.getElementById('tokenPt').value)">Add</button></div>`);
    if (!p.ref) return;
    const host = document.getElementById('deckTokens');
    try {
      state.liveTokens[i] = state.liveTokens[i] || await api(p.friend
        ? `/api/friends/${p.friend}/decks/${p.ref}/tokens` : `/api/decks/${p.ref}/tokens`);
      host.innerHTML = state.liveTokens[i].map((t) => pick(t.name, t.pt)).join('')
        || '<span class="faint small">This deck doesn\'t make any.</span>';
    } catch (e) { host.innerHTML = `<span class="faint small">${esc(e.message)}</span>`; }
  },

  addToken(i, name, pt) {
    name = name.trim();
    if (!name) return;
    this.closeModal();
    this.change((g) => {
      const list = g.players[i].tokens;
      const same = list.find((t) => t.name === name && t.pt === pt.trim());
      if (same) same.n += 1;
      else list.push({ name, pt: pt.trim(), n: 1, tapped: 0 });
    });
  },

  // The deck page's version: what to bring, with pictures.
  async deckTokens() {
    const deck = state.deck;
    this.modal('<h3>Tokens</h3><p class="small muted">Looking them up…</p>', 'wide');
    let list;
    try { list = await api(`/api/decks/${deck.id}/tokens`); }
    catch (e) { this.closeModal(); return toast(e.message, true); }
    this.modal(`<h3>Tokens for ${esc(deck.name)}</h3>
      <p class="small muted mb">${list.length ? 'Tokens and emblems the cards in this deck can make.'
        : "The cards in this deck don't make any tokens."}</p>
      <div class="hand">${list.map((t) => `<figure class="hand-card" title="${esc(t.text)}">
        ${t.image ? `<img src="${esc(t.image)}" alt="" loading="lazy">` : `<span class="no-img">${esc(t.name)}</span>`}
        <figcaption>${esc(t.name)} ${esc(t.pt)}</figcaption></figure>`).join('')}</div>`, 'wide');
  },

  // -------------------------------------------------------------- extras

  roll() { toast(`d20: ${1 + Math.floor(Math.random() * 20)}`); },
  flip() { toast(Math.random() < 0.5 ? 'Heads' : 'Tails'); },

  async stayAwake() {
    if (state.awake || !navigator.wakeLock || document.hidden) return;
    state.awake = true;
    try {
      const lock = await navigator.wakeLock.request('screen');
      lock.addEventListener('release', () => { state.awake = false; });
      state.wakeLock = lock;
    } catch (_) { state.awake = false; }
  },

  // -------------------------------------------------------------- ending

  endLive() { this.finishDialog(state.live.players, true); },

  finishDialog(players, live) {
    const left = players.filter((p) => !p.out);
    const guess = live && left.length === 1 ? players.indexOf(left[0]) : -1;
    const d = new Date();
    const today = [d.getFullYear(), d.getMonth() + 1, d.getDate()].map((n) => String(n).padStart(2, '0')).join('-');
    this.modal(`<h3>Who won?</h3>
      <div class="row wrap mb">${players.map((p, i) => `<button class="btn ${i === guess ? 'primary' : ''}"
          onclick="ui.finish(${i}, ${live})">${esc(p.name)}</button>`).join('')}
        <button class="btn ghost" onclick="ui.finish(-1, ${live})">Draw</button></div>
      ${live ? '' : `<label class="field"><span>Date</span>
        <input type="date" id="finishDate" value="${today}" max="${today}"></label>`}
      <label class="field"><span>Notes (optional)</span><input type="text" id="finishNotes" maxlength="500"></label>
      ${live ? '<button class="btn small ghost danger" onclick="ui.dropLive()">Stop without logging</button>' : ''}`);
  },

  async finish(winner, live) {
    const g = state.live, players = live ? g.players : state.logSeats;
    const d = new Date();
    const today = [d.getFullYear(), d.getMonth() + 1, d.getDate()].map((n) => String(n).padStart(2, '0')).join('-');
    const date = document.getElementById('finishDate');
    let r;
    try {
      r = await api('/api/play/matches', { method: 'POST', body: JSON.stringify({
        played_on: date ? date.value : today, notes: document.getElementById('finishNotes').value,
        turns: live ? g.turn : 0, minutes: live ? Math.round((Date.now() - g.started) / 60000) : 0,
        players: players.map((p, i) => ({
          name: p.name, pid: p.pid, deck: p.deck, owner: p.owner, ref: p.ref, bracket: p.bracket,
          commander: p.ref ? p.commanders.join(' & ') : '', life: live ? p.life : 0, won: i === winner })),
      }) });
      if (live) await this.clearLive();
    } catch (e) { return toast(e.message, true); }
    this.modal(`<h3>Game logged</h3>
      <p class="small muted">${winner < 0 ? 'A draw.' : `${esc(players[winner].name)} won.`}
        Decks of yours that played have it in their record.</p>
      <button class="btn primary mt" onclick="ui.shareMatch(${r.id})">Share it with the others</button>`);
    this.loadPlay();
  },

  async clearLive() {
    state.live = null;
    state.liveUndo = [];
    if (state.wakeLock) { state.wakeLock.release().catch(() => {}); state.wakeLock = null; }
    await api('/api/play/live', { method: 'DELETE' });
  },

  async dropLive() {
    if (!confirm('Stop this game without logging it?')) return;
    this.closeModal();
    try { await this.clearLive(); } catch (e) { toast(e.message, true); }
    this.loadPlay();
  },

  async shareMatch(id) {
    try {
      if (!await this.needName()) return;
      const r = await api(`/api/play/matches/${id}/share`);
      this.showCode(r.code, 'Share this game',
        "Friends who open it get the game in their own log and on their deck's record.", 'Game');
    } catch (e) { toast(e.message, true); }
  },

  async deleteMatch(id) {
    if (!confirm('Delete this game? It also comes off your deck records.')) return;
    try { await api(`/api/play/matches/${id}`, { method: 'DELETE' }); }
    catch (e) { return toast(e.message, true); }
    this.loadPlay();
  },
});

setInterval(() => {
  const el = document.getElementById('liveClock');
  if (el && state.live) el.textContent = ui.clock();
}, 20000);

// The browser drops the wake lock whenever the tab is hidden.
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && state.live && state.view === 'play') ui.stayAwake();
});
