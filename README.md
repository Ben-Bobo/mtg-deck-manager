# Deck Manager

[![build](https://github.com/Ben-Bobo/mtg-deck-manager/actions/workflows/build.yml/badge.svg)](https://github.com/Ben-Bobo/mtg-deck-manager/actions/workflows/build.yml)
[![release](https://img.shields.io/github/v/release/Ben-Bobo/mtg-deck-manager?display_name=tag)](https://github.com/Ben-Bobo/mtg-deck-manager/releases/latest)
[![downloads](https://img.shields.io/github/downloads/Ben-Bobo/mtg-deck-manager/total)](https://github.com/Ben-Bobo/mtg-deck-manager/releases)

A local web app for a Magic: The Gathering collection. Import ManaBox, Moxfield
or Archidekt exports, keep editable decklists, see which cards are committed where, and work
through deck ideas with Claude.

Everything runs on your own machine. The only outbound calls are to Scryfall for
card details and the Game Changers list, to GitHub to check for updates, to Commander Spellbook when you ask
a deck for its combos (card names only), and — if you add an API key — to
whichever model you point the Deck Lab at.

## For anyone who just wants to use it

Download `DeckManager-Setup.exe` from
[the latest release](https://github.com/Ben-Bobo/mtg-deck-manager/releases/latest)
and run it. It installs for your user account only, so it doesn't need admin
rights, and adds Deck Manager to the Start menu. The app opens in your browser.

Windows will likely show **"Windows protected your PC"** the first time. That's
SmartScreen reacting to an unsigned program, not a virus warning. Click
**More info**, then **Run anyway**. It only asks once.

Your collection is saved in `%LOCALAPPDATA%\DeckManager`, which is separate from
the program itself, so installing a newer version over the old one, or uninstalling, never touches
your data.

## Running from source

Needs Python 3.10 or newer.

```bash
pip install -r requirements.txt
python run.py
```

It opens in its own window, at <http://deckmanager.localhost:8000>. To use a tab in
your default browser instead, change **App window** in Settings.

## First run

1. Go to **Import** and drop in a ManaBox CSV.
2. Card details are fetched from Scryfall in the background. About 30 seconds
   for 1,400 cards; the progress bar tracks it.
3. **Decks**, **Collection**, and **Stats** fill in as the lookup completes.

## What it does

**Import** — Re-import as often as you like. ManaBox exports the whole
collection each time, so each import replaces the previous snapshot rather than
stacking duplicates. Binders marked as decks become decks, and keep the
commanders and maybeboard you set. Decks you build in the app are never touched
by an import.

Moxfield and Archidekt CSVs and plain card lists work too. Those might be a
collection or a decklist, so the app asks whether to add the cards, replace the
collection, or make a deck.

Counts you change in the app survive a re-import, as long as the new file still
has the count it had before. If the file has moved on, the file wins, and the
import says which cards that applied to.

**Decks** — Each deck tile carries its commander's illustration behind the
title. Search and sort the grid by name, size, or when a deck last changed.
Inside, cards are grouped by type, with mana curve, colour breakdown, and
total value. Hovering a row exposes controls to set the commander or change counts.
Flags warn when a card sits in another decklist too, or when you have committed
more copies than you own. **Paste a list** loads a whole decklist at once.

**Legality** checks deck size, banned cards, copy limits, colour identity, and
whether two commanders can be paired: partners, Backgrounds, Doctor's companions
and the rest. Star a second legal partner and it joins the first.

**Roles** counts lands, ramp, draw, removal and board wipes against rough
targets. It reads card text by pattern, so it will misjudge some cards; open a
card to correct it, and the correction applies in every deck.

**Report card** sums up how the deck runs. Consistency comes from 3,000 simulated
openings, and Balance from the role counts; both get a letter. Speed, bracket and
results are shown as facts rather than grades. There is no overall score, because
nothing here can tell whether the cards work together. Click a line for the detail.

**Bracket** is part of the report card: the lowest
[Commander Bracket](https://magic.wizards.com/en/formats/commander) the list fits,
and the cards that decide it. It counts Game Changers, fast mana, extra turns, mass
land denial and, once you press **Check combos**, two-card combos. Intent matters
too, so you can set the bracket yourself, and Deck Lab will keep to it.

**Tokens** shows the tokens and emblems the deck can make, so you know what to bring.

**Record** logs wins and losses per deck. **Combos** asks
[Commander Spellbook](https://commanderspellbook.com) which combos the deck has
and which are one card away, listing cards you already own first.

**Sample hand** shuffles the deck and deals seven, with mulligans and extra
draws. The commander stays in the command zone rather than being shuffled in.

**Versions** records the decklist before anything rewrites it in bulk — a pasted
list, or a batch of Deck Lab changes — so one click puts it back. Restoring is
itself recorded first, so picking the wrong snapshot is not a dead end. Twelve
are kept per deck, and **Save now** adds one by hand. Single-card edits aren't
recorded; they're already one click to reverse.

**Maybeboard** holds cards you're considering. They sit under the decklist and
keep their printing and count, but they're excluded from the deck's size, curve,
legality check, export, buy list, and from the copies you've committed — so a
maybeboard card still reads as free in the Collection.

**Collection** — Every card with its deck assignments. Filter by colour, type,
deck, or "not in a deck" to find what is idle. **Add cards** picks an exact
printing and finish, and opening a card lets you change how many you own.

**Wishlist** — What all your decks together are short of, plus any cards you add,
with a total and a TCGplayer link. **Got it** moves a card into the collection.

**Friends** — Trade with, and get advice from, people who also use the app. There is
no server: one app makes a code (or a `.dmshare` file for long ones), you send it
however you like, and the other app opens it.

- **Share mine** covers the decks you pick, the cards you want and the ones you could
  trade. Prices paid, notes and maybeboards are never included. It is a snapshot, so
  send a new one when things change.
- Each friend shows what they have that you want and what you have spare that they want.
- A friend's deck opens next to your own collection, with what you'd need to buy.
  Suggest cuts and additions, send the code back, and they accept or reject each one.
- **Lent and borrowed** keeps track of cards. Lent cards don't count as spare.

**Play** — Track a game for two to six players: life, commander damage and tax,
poison and other counters, tokens, monarch, initiative, day and night, and turns.
Token suggestions come from the cards in each deck. Every change can be undone, and
the game survives a refresh. Everyone shares the one screen the app is open on.

Finishing a game logs it, adds it to your decks' records, and updates the standings.
Share the game's code and friends get it in their logs too.

**Stats** — Totals and value, colour and type distribution, mana curve, rarity,
top sets, most valuable cards, deepest duplicates, and how much value is sitting
in no deck at all. Foil and etched copies are valued at their own prices. The
collection's value is recorded each day you open Stats, along with the biggest
price moves of the last 90 days.

Prices are cached when a card is first looked up, so the totals say when they
were last pulled. **Refresh prices** re-asks Scryfall for every cached card and
updates only the price and ban-list status — a full re-enrich would rewrite oracle text, images, and
legalities for thousands of cards to get the same numbers.

**Deck Lab** — Builds a prompt containing a deck plus the relevant parts of the
collection, split into cards legal in the commander's colours and cards that
are not. Paste it into Claude, paste the reply back, and suggested swaps become
changes you can apply. Every suggestion is checked against what you own first, and
hovering over one shows the card.

The copy-paste step is optional. Put a key in **Settings** and the app makes
the call itself, filling in the reply and the suggested changes:

- **Claude API key** — a key from
  [console.anthropic.com](https://console.anthropic.com/settings/keys) enables
  **Ask Claude** in the Deck Lab toolbar. It defaults to `claude-opus-5`; the
  model box overrides that. Calls are billed to your own Anthropic account.
- **Gemini API key** — a key from
  [aistudio.google.com](https://aistudio.google.com/apikey) enables **Ask
  Gemini**. It defaults to `gemini-helium`, which Google includes in its free
  tier (rate-limited, and Google may use free-tier prompts to improve its
  products). Not every Gemini model has a free tier, so check before changing
  the model box.
- **Local or OpenAI-compatible endpoint** — Ollama, LM Studio, or llama.cpp on
  your own machine need no key. A hosted OpenAI-compatible service works through
  the same fields with a key added.

While a call runs, a status line under the toolbar shows how long it has been
going and whether the model is waiting, thinking or writing. The reply appears in
step 2 as it is written. **Stop** cancels the call, and any error stays on screen.

Keys are stored in your own database alongside everything else, and are never
sent back to the browser — the Settings form reports only whether one is saved,
and replaces it when you type a new one.

## Themes

**Settings → Theme** has six: Slate, Plains (light), Island, Swamp, Mountain and
Forest. To add one, copy a `[data-theme]` block in `deckmanager/static/css/style.css` and list it in
`THEMES` in `deckmanager/static/js/app.js`.

## Building the installer

Pushing a tag builds and publishes automatically. To build locally on Windows,
install [Inno Setup 6](https://jrsoftware.org/isdl.php) and run:

```bash
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

That writes `dist/DeckManager-Setup.exe`. Python isn't needed: the script
downloads the one it ships.

The installed app is the plain source, run by python.org's own Python, whose exe
is signed by the Python Software Foundation. Up to v1.7.1 it was a PyInstaller
exe, unsigned and different in every release, and Windows Defender twice
quarantined it as `Trojan:Win32/Wacatac.B!ml`, a machine-learning verdict rather
than a signature match. The build fails if an unsigned exe ends up in the app.
The installer itself is still unsigned, which is why SmartScreen asks about it.

The libraries are pinned by hash in `requirements.lock`, so a release contains
only the changes made on purpose. After changing `requirements.txt`, or to pick
up library updates, regenerate it with the same Python version as `packaging/build.ps1`,
on Windows:

```bash
pip install pip-tools
pip-compile --generate-hashes --upgrade --output-file requirements.lock requirements.txt
```

## Releasing a new version

1. Bump `VERSION` in `deckmanager/paths.py`.
2. Commit and push.
3. Tag it and push the tag:

```bash
git tag v1.3.0
git push origin v1.3.0
```

GitHub Actions builds the installer on a Windows runner and publishes a release with
the file attached. Anyone running an older copy sees an update banner the next
time they open the app.

Pushes without a tag still build and run the checks, and the result is
downloadable from the Actions tab for 30 days, but no public release is created.

## How the update check works

On startup the app requests
`https://api.github.com/repos/Ben-Bobo/mtg-deck-manager/releases/latest`,
compares the returned tag against its own `VERSION`, and shows a banner if the
release is newer. It is cached for an hour and fails silently when offline.

If you rename the repository, update `GITHUB_REPO` in `deckmanager/updates.py` and the badge
URLs at the top of this file.

## Files

| Path | Purpose |
| --- | --- |
| `run.py` | Starts the app from source |
| `deckmanager/app.py` | Puts the web app together |
| `deckmanager/main.py` | Entry point for the installed app |
| `deckmanager/window.py` | The app's address, and opening its window or tab |
| `deckmanager/db.py` | SQLite schema, migrations, backup and queries |
| `deckmanager/paths.py` | Version, and where files live |
| `deckmanager/updates.py` | GitHub release check |
| `deckmanager/routes/` | The HTTP API, one file per area |
| `deckmanager/cards/` | Scryfall lookups, importing, roles, tokens |
| `deckmanager/decks/` | Legality, brackets, combos, report card, Deck Lab |
| `deckmanager/social/` | Share codes, playgroup games and standings |
| `deckmanager/static/` | The web interface |
| `packaging/` | Builds the installer |
| `tests/` | Automated tests; they never go online or open your collection |
| `requirements.lock` | Exact library versions the build ships |
| `data/` | Your collection when running from source; not in git |

## Tests

```bash
python -m unittest discover -s tests -t .
```

GitHub runs these on every push, before building the installer.

## Backing up

Everything is in one SQLite file. From source it is `data/collection.db`; from
the installed app it is `%LOCALAPPDATA%\DeckManager\collection.db`.

**Settings → Backup and export** has two downloads:

- **Database backup** — a snapshot taken through SQLite's own backup API. Use
  this rather than copying the file by hand while the app is open: with WAL
  journalling the newest committed pages can still be sitting in
  `collection.db-wal`, so a plain copy can arrive missing the last changes.
- **Collection CSV** — every physical copy, in the columns ManaBox exports, so
  it can be imported straight back here or taken elsewhere. Binder Type is
  reconstructed from the decks that came from binders, so deck binders survive
  the round trip.

To bring a database backup back, use **Restore from backup** in Settings, or drop
the `.db` file on the Import screen. It shows what is in the file and asks before
replacing anything. What you had is saved first as `before-restore-….db` in the data
folder; the last three are kept.

Downloaded backups leave out your API keys. The `before-restore` copies do contain
them, so don't share those.

Set `DECKMANAGER_DATA` to keep the database somewhere else.

## Troubleshooting

**Port already in use** — the bundled app tries 80, 8000, 8001, 8080, 8765, and 8899
before asking the OS for a free one. From source, use `python run.py --port 8001`.

**Cards stuck without details** — click **Look up missing** on the Import screen.

**A card shows as not found** — usually a promo whose ID has changed. Re-export
from ManaBox and import again.
