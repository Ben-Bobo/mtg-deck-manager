/* Friends: share codes, trades, loans and deck suggestions. Extends `ui`. */

state.friends = null;
state.friendDeck = null;
state.suggest = [];
state.code = null;

Object.assign(ui, {

  async loadFriends() {
    let r;
    try { r = await api('/api/friends'); } catch (e) { return toast(e.message, true); }
    state.friends = r;
    const input = document.getElementById('myName');
    if (document.activeElement !== input) input.value = r.me.name;

    document.getElementById('friendFeedback').innerHTML = r.feedback.length
      ? `<div class="panel mb"><div class="eyebrow">Suggestions for your decks</div>
          ${r.feedback.map((f) => this.feedbackHtml(f, true)).join('')}</div>` : '';

    const trade = (title, list) => `<div>
      <div class="eyebrow">${title} <span class="faint">${list.length}</span></div>
      <div class="trade-list">${list.map((c) => `<button class="rank-row" onclick="ui.showCard('${esc(c.scryfall_id)}')">
        <span class="n">${c.n}×</span><span class="nm">${esc(front(c.name))}</span>
        <span class="amt">${c.price == null ? '' : money(c.price)}</span></button>`).join('')
        || '<div class="faint small">Nothing right now.</div>'}</div></div>`;

    document.getElementById('friendList').innerHTML = r.friends.map((f) => `
      <div class="panel mb">
        <div class="spread mb"><div><h3 class="serif">${esc(f.name)}</h3>
            <div class="faint small">Shared ${esc(f.shared_at)}</div></div>
          <div class="row">
            <button class="btn small ghost" onclick="ui.renameFriend(${f.id})">Rename</button>
            <button class="btn small ghost danger" onclick="ui.removeFriend(${f.id})">Remove</button>
          </div></div>
        <div class="two-col">
          ${trade('They have, you want', f.get)}
          ${trade('You have spare, they want', f.give)}
        </div>
        <div class="eyebrow mt">Decks <span class="faint">${f.decks.length}</span></div>
        <div class="chips">${f.decks.map((d) => `<button class="chip deck-chip"
            onclick="ui.openFriendDeck(${f.id}, ${d.ref})">${pips(d.identity)} ${esc(d.name)}
            <span class="faint">${d.bracket ? `B${d.bracket}` : d.floor > 1 ? `B${d.floor}+` : ''}</span></button>`).join('')
          || '<span class="faint small">None shared.</span>'}</div>
      </div>`).join('') || `<div class="empty"><h3>No friends added yet</h3>
        <p>Send a friend your share code, and open the one they send back. You'll see which cards
          you could trade, and their decks next to your collection.</p></div>`;

    document.getElementById('friendNames').innerHTML = r.friends
      .map((f) => `<option value="${esc(f.name)}">`).join('');
    document.getElementById('loanList').innerHTML = r.loans.map((l) => `<div class="version-row">
        <span class="nm">${l.quantity}× ${esc(front(l.name))}
          <span class="faint">${l.direction === 'lent' ? 'lent to' : 'borrowed from'}
            ${esc(l.friend)} · ${esc((l.created_at || '').slice(0, 10))}</span></span>
        <button class="btn small" onclick="ui.returnLoan(${l.id})">Returned</button></div>`).join('')
      || '<div class="faint small">Nothing lent or borrowed.</div>';
  },

  async saveMyName() {
    const name = document.getElementById('myName').value.trim();
    if (!name || (state.friends && name === state.friends.me.name)) return;
    try {
      const me = await api('/api/friends/me', { method: 'POST', body: JSON.stringify({ name }) });
      if (state.friends) state.friends.me = me;
      toast('Name saved');
    } catch (e) { toast(e.message, true); }
  },

  // Sharing needs a name on it. Ask once, wherever sharing starts.
  async needName() {
    const me = state.friends ? state.friends.me : (await api('/api/friends')).me;
    if (me.name) return true;
    const name = (prompt('What name should your friends see?') || '').trim();
    if (!name) return false;
    const saved = await api('/api/friends/me', { method: 'POST', body: JSON.stringify({ name }) });
    if (state.friends) state.friends.me = saved;
    return true;
  },

  // ------------------------------------------------------- sending codes

  async copyText(text, said) {
    try { await navigator.clipboard.writeText(text); toast(said); return; } catch (_) { /* below */ }
    const box = document.getElementById('codeBox');
    if (box) { box.select(); toast('Press Ctrl+C to copy'); }
  },

  // Discord cuts messages at 2,000 characters, so long codes go as a file.
  showCode(code, title, note, filename) {
    state.code = { code, filename: `${filename.replace(/[^\w -]+/g, '').trim() || 'share'}.dmshare` };
    const long = code.length > 2000;
    this.modal(`<h3>${esc(title)}</h3>
      <p class="small muted mb">${esc(note)} ${long
        ? 'This one is long, so send it as a file.' : 'It fits in one chat message.'}</p>
      <textarea id="codeBox" rows="5" readonly class="mono">${esc(code)}</textarea>
      <div class="row mt">
        <button class="btn ${long ? '' : 'primary'}" onclick="ui.copyText(state.code.code, 'Code copied')">Copy code</button>
        <button class="btn ${long ? 'primary' : ''}" onclick="ui.saveCode()">Save as file</button>
      </div>`);
  },

  saveCode() {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([state.code.code], { type: 'text/plain' }));
    a.download = state.code.filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  },

  async shareMine() {
    let decks;
    try { if (!await this.needName()) return; decks = await api('/api/decks'); }
    catch (e) { return toast(e.message, true); }
    this.modal(`<h3>Share with friends</h3>
      <p class="small muted mb">Choose what goes in. Prices you paid, deck notes and maybeboards
        are never included.</p>
      <div class="eyebrow">Decks</div>
      <div class="mb share-decks">${decks.map((d) => `<label class="row small">
        <input type="checkbox" class="share-deck" value="${d.id}" checked> ${esc(d.name)}</label>`).join('')
        || '<span class="faint small">No decks yet.</span>'}</div>
      <label class="row small mb"><input type="checkbox" id="shareWants" checked> Cards I want</label>
      <label class="field"><span>Cards I could trade</span>
        <select id="shareSpares">
          <option value="free">Everything not in a deck</option>
          <option value="extras">Only extra copies, keeping one of each</option>
          <option value="none">Don't share any</option>
        </select></label>
      <button class="btn primary" onclick="ui.makeShare()">Make share code</button>`);
  },

  async makeShare() {
    const body = {
      decks: [...document.querySelectorAll('.share-deck:checked')].map((i) => +i.value),
      wants: document.getElementById('shareWants').checked,
      spares: document.getElementById('shareSpares').value,
    };
    try {
      const r = await api('/api/share', { method: 'POST', body: JSON.stringify(body) });
      this.showCode(r.code, 'Your share code',
        'Friends open it on their Friends page. It is a snapshot, so send a new one when things change.',
        'My cards');
    } catch (e) { toast(e.message, true); }
  },

  async shareDeck() {
    try {
      if (!await this.needName()) return;
      const r = await api(`/api/decks/${state.deck.id}/share`);
      this.showCode(r.code, `Share ${state.deck.name}`,
        'Friends open it on their Friends page and see it next to their own collection.',
        state.deck.name);
    } catch (e) { toast(e.message, true); }
  },

  // ------------------------------------------------------- opening codes

  openCodeDialog() {
    this.modal(`<h3>Open a code from a friend</h3>
      <p class="small muted mb">Works for shares, single decks, suggestions and game results.</p>
      <textarea id="codeIn" rows="5" class="mono" placeholder="DM1:…"></textarea>
      <div class="row mt">
        <button class="btn primary" onclick="ui.openCode(document.getElementById('codeIn').value)">Open</button>
        <button class="btn" onclick="document.getElementById('codeFile').click()">Choose a file</button>
      </div>`);
    document.getElementById('codeIn').focus();
  },

  async openCode(code) {
    let r;
    try { r = await api('/api/share/open', { method: 'POST', body: JSON.stringify({ code }) }); }
    catch (e) { return toast(e.message, true); }
    this.closeModal();
    toast(r.message);
    if (r.kind === 'match') return this.go('play');
    this.go('friends');
    if (r.kind === 'deck') this.openFriendDeck(r.friend_id, r.ref);
  },

  async renameFriend(id) {
    const f = state.friends.friends.find((x) => x.id === id);
    const name = prompt('Name to use for them', f.name);
    if (!name) return;
    try { await api(`/api/friends/${id}`, { method: 'PATCH', body: JSON.stringify({ name }) }); }
    catch (e) { return toast(e.message, true); }
    this.loadFriends();
  },

  async removeFriend(id) {
    const f = state.friends.friends.find((x) => x.id === id);
    if (!confirm(`Remove ${f.name} and what they shared? Loans and logged games are kept.`)) return;
    try { await api(`/api/friends/${id}`, { method: 'DELETE' }); }
    catch (e) { return toast(e.message, true); }
    this.loadFriends();
  },

  // ------------------------------------------------------ a friend's deck

  async openFriendDeck(id, ref) {
    this.modal('<h3>Loading deck…</h3><p class="small muted">Comparing it with your collection.</p>', 'wide');
    try { state.friendDeck = await api(`/api/friends/${id}/decks/${ref}`); }
    catch (e) { this.closeModal(); return toast(e.message, true); }
    state.suggest = [];
    this.renderFriendDeck();
  },

  renderFriendDeck() {
    const d = state.friendDeck;
    const groups = {};
    d.cards.forEach((c, i) => {
      const t = front(c.type_line);
      const key = c.is_commander ? 'Commander' : ['Creature', 'Instant', 'Sorcery', 'Artifact',
        'Enchantment', 'Planeswalker', 'Battle', 'Land'].find((k) => t.includes(k)) || 'Other';
      (groups[key] = groups[key] || []).push([c, i]);
    });
    const order = ['Commander', 'Creature', 'Instant', 'Sorcery', 'Artifact', 'Enchantment',
      'Planeswalker', 'Battle', 'Land', 'Other'];
    const cutting = new Set(state.suggest.filter((s) => s.action === 'remove').map((s) => s.name));

    this.modal(`<div class="spread"><h3>${esc(d.name)}</h3>
        <button class="btn small" onclick="ui.copyFriendDeck()">Copy to my decks</button></div>
      <p class="small muted">${esc(d.friend)}'s deck${d.commanders.length ? ` · ${d.commanders.map(esc).join(' &amp; ')}` : ''}
        · ${d.bracket ? `bracket ${d.bracket}` : `bracket ${d.floor}${d.floor < 5 ? '+' : ''}, estimated`}</p>
      <p class="small"><b>You own ${d.have} of ${d.total}.</b> ${d.have < d.total
        ? `The rest costs about ${money(d.cost)}${d.unpriced ? `, plus ${d.unpriced} without a price` : ''}.` : ''}
        ${d.offline ? "<span class=\"warn\">Couldn't reach Scryfall, so some details are missing.</span>" : ''}</p>
      <div class="friend-deck mt"><div>
        ${order.filter((g) => groups[g]).map((g) => `<div class="section-head"><h4>${g}</h4>
          <span class="n">${groups[g].reduce((n, [c]) => n + c.quantity, 0)}</span></div>
          ${groups[g].map(([c, i]) => `<div class="rank-row ${cutting.has(c.name) ? 'cutting' : ''}">
            <span class="n">${c.quantity}×</span><span class="nm">${esc(front(c.name))}</span>
            ${c.short ? `<span class="chip conflict">need ${c.short}</span>` : ''}
            <button class="btn small ghost" onclick="ui.suggestCut(${i})">${
              cutting.has(c.name) ? 'Keep' : 'Cut'}</button></div>`).join('')}`).join('')}
      </div><div class="suggest-box panel">
        <div class="eyebrow">Suggest changes</div>
        <p class="small faint mb">Press Cut on a card, or add one here. Then send
          ${esc(d.friend)} the code.</p>
        <div class="row mb"><input type="text" id="suggestAdd" placeholder="Card to add"
          onkeydown="if (event.key === 'Enter') ui.suggestAdd()">
          <button class="btn small" onclick="ui.suggestAdd()">Add</button></div>
        <div id="suggestList"></div>
        <textarea id="suggestNote" rows="3" class="mt" placeholder="Why? (optional)"></textarea>
        <button class="btn primary mt" onclick="ui.sendSuggestions()">Make code</button>
      </div></div>`, 'wide');
    this.drawSuggest();
  },

  drawSuggest() {
    document.getElementById('suggestList').innerHTML = state.suggest.map((s, i) => `
      <div class="change-row ${s.action}"><span class="op">${s.action === 'add' ? '+' : '−'}</span>
        <span class="nm">${esc(s.name)}</span>
        <button class="btn small ghost" title="Take this back" onclick="ui.unsuggest(${i})">×</button></div>`).join('');
  },

  // Redrawing the window must not lose the note or the reader's place.
  redrawFriendDeck() {
    const note = document.getElementById('suggestNote').value;
    const top = document.querySelector('.modal').scrollTop;
    this.renderFriendDeck();
    document.getElementById('suggestNote').value = note;
    document.querySelector('.modal').scrollTop = top;
  },

  suggestCut(i) {
    const { name } = state.friendDeck.cards[i];
    const at = state.suggest.findIndex((s) => s.action === 'remove' && s.name === name);
    if (at >= 0) state.suggest.splice(at, 1);
    else state.suggest.push({ action: 'remove', name });
    this.redrawFriendDeck();
  },

  async suggestAdd() {
    const input = document.getElementById('suggestAdd'), typed = input.value.trim();
    if (!typed) return;
    let name = typed;
    try {
      const names = await api(`/api/cardnames?q=${encodeURIComponent(typed)}`);
      const list = Array.isArray(names) ? names : names.names || [];
      name = list.find((n) => n.toLowerCase() === typed.toLowerCase()) || list[0] || typed;
    } catch (_) { /* offline: take it as typed */ }
    if (!state.suggest.some((s) => s.action === 'add' && s.name === name)) {
      state.suggest.push({ action: 'add', name });
    }
    if (input.isConnected) { input.value = ''; input.focus(); this.drawSuggest(); }
  },

  unsuggest(i) { state.suggest.splice(i, 1); this.redrawFriendDeck(); },

  async sendSuggestions() {
    const d = state.friendDeck;
    try {
      if (!await this.needName()) return;
      const r = await api(`/api/friends/${d.friend_id}/decks/${d.ref}/suggest`, {
        method: 'POST',
        body: JSON.stringify({ note: document.getElementById('suggestNote').value, changes: state.suggest }),
      });
      this.showCode(r.code, `Suggestions for ${d.name}`,
        `Send this to ${d.friend}. They can accept or reject each change.`, `Ideas for ${d.name}`);
    } catch (e) { toast(e.message, true); }
  },

  async copyFriendDeck() {
    const d = state.friendDeck;
    toast('Copying the deck…');
    try {
      const r = await api(`/api/friends/${d.friend_id}/decks/${d.ref}/copy`, { method: 'POST' });
      this.closeModal();
      await this.openDeck(r.deck_id);
      toast(r.skipped.length ? `Copied, but ${r.skipped.length} card(s) weren't found` : `Copied as ${r.name}`);
    } catch (e) { toast(e.message, true); }
  },

  // ---------------------------------------------- suggestions you received

  feedbackHtml(f, showDeck) {
    return `<div class="feedback mb">
      <div class="spread"><b>${esc(f.friend)}${showDeck ? ` on
          <button class="linkish" onclick="ui.openDeck(${f.deck_id})">${esc(f.deck)}</button>` : ''}</b>
        <button class="btn small ghost" onclick="ui.answerFeedback(${f.id}, null, false)">Dismiss all</button></div>
      ${f.note ? `<p class="small muted" style="white-space:pre-line">${esc(f.note)}</p>` : ''}
      ${f.changes.map((c, i) => `<div class="change-row ${c.action}">
        <span class="op">${c.action === 'add' ? '+' : '−'}</span><span class="nm">${esc(c.name)}</span>
        ${c.status === 'open' ? `<button class="btn small" onclick="ui.answerFeedback(${f.id}, ${i}, true)">Accept</button>
          <button class="btn small ghost" onclick="ui.answerFeedback(${f.id}, ${i}, false)">Reject</button>`
          : `<span class="faint small">${c.status}</span>`}</div>`).join('')}
    </div>`;
  },

  async loadFeedback(deckId) {
    let list;
    try { list = await api(`/api/decks/${deckId}/feedback`); } catch (_) { return; }
    if (state.deck.id !== deckId) return;
    document.getElementById('deckFeedback').innerHTML = list.length
      ? `<div class="panel mb"><div class="eyebrow">Suggestions from friends</div>
          ${list.map((f) => this.feedbackHtml(f, false)).join('')}</div>` : '';
  },

  async answerFeedback(id, index, accept) {
    try {
      const r = await api(`/api/feedback/${id}`, { method: 'POST', body: JSON.stringify({ index, accept }) });
      if (r.message) toast(r.message);
    } catch (e) { toast(e.message, true); }
    if (state.view === 'deck') this.openDeck(state.deck.id);
    else this.loadFriends();
  },

  // --------------------------------------------------------------- loans

  async addLoan() {
    const val = (id) => document.getElementById(id).value.trim();
    if (!val('loanFriend') || !val('loanCard')) return toast('Say who it is and which card', true);
    try {
      const r = await api('/api/loans', { method: 'POST', body: JSON.stringify({
        friend: val('loanFriend'), name: val('loanCard'), direction: val('loanWay'),
        quantity: +val('loanQty') || 1 }) });
      document.getElementById('loanCard').value = '';
      toast(`Noted: ${r.name}`);
    } catch (e) { return toast(e.message, true); }
    this.loadFriends();
  },

  async returnLoan(id) {
    try { await api(`/api/loans/${id}/returned`, { method: 'POST' }); }
    catch (e) { return toast(e.message, true); }
    this.loadFriends();
  },
});

document.getElementById('codeFile').addEventListener('change', async (e) => {
  const file = e.target.files[0];
  e.target.value = '';
  if (file) ui.openCode(await file.text());
});
