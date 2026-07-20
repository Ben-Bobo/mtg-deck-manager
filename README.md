# Deck Manager

[![build](https://github.com/Ben-Bobo/mtg-deck-manager/actions/workflows/build.yml/badge.svg)](https://github.com/Ben-Bobo/mtg-deck-manager/actions/workflows/build.yml)
[![release](https://img.shields.io/github/v/release/Ben-Bobo/mtg-deck-manager?display_name=tag)](https://github.com/Ben-Bobo/mtg-deck-manager/releases/latest)
[![downloads](https://img.shields.io/github/downloads/Ben-Bobo/mtg-deck-manager/total)](https://github.com/Ben-Bobo/mtg-deck-manager/releases)

A local web app for a Magic: The Gathering collection. Import ManaBox CSV
exports, keep editable decklists, see which cards are committed where, and work
through deck ideas with Claude.

Everything runs on your own machine. The only outbound calls are to Scryfall for
card details and to GitHub to check for updates.

## For anyone who just wants to use it

Download `DeckManager.exe` from
[the latest release](https://github.com/Ben-Bobo/mtg-deck-manager/releases/latest)
and double-click it. A browser window opens. There's nothing to install.

Windows will likely show **"Windows protected your PC"** the first time. That's
SmartScreen reacting to an unsigned program, not a virus warning. Click
**More info**, then **Run anyway**. It only asks once.

Your collection is saved in `%LOCALAPPDATA%\DeckManager`, which is separate from
the program itself, so replacing the exe with a newer one never touches your data.

## Running from source

Needs Python 3.10 or newer.

```bash
pip install -r requirements.txt
python run.py
```

Then open <http://localhost:8000>.

## First run

1. Go to **Import** and drop in a ManaBox CSV.
2. Card details are fetched from Scryfall in the background. About 30 seconds
   for 1,400 cards; the progress bar tracks it.
3. **Decks**, **Collection**, and **Stats** fill in as the lookup completes.

## What it does

**Import** — Re-import as often as you like. ManaBox exports the whole
collection each time, so each import replaces the previous snapshot rather than
stacking duplicates. Binders marked as decks become decks. Decks you build in
the app are never touched by an import.

**Decks** — Cards grouped by type, with mana curve, colour breakdown, and total
value. Hovering a row exposes controls to set the commander or change counts.
Flags warn when a card sits in another decklist too, or when you have committed
more copies than you own. **Paste a list** loads a whole decklist at once.

**Collection** — Every card with its deck assignments. Filter by colour, type,
deck, or "not in a deck" to find what is idle.

**Stats** — Totals and value, colour and type distribution, mana curve, rarity,
top sets, most valuable cards, deepest duplicates, and how much value is sitting
in no deck at all.

**Deck Lab** — Builds a prompt containing a deck plus the relevant parts of the
collection, split into cards legal in the commander's colours and cards that
are not. Paste it into Claude, paste the reply back, and suggested swaps become
changes you can apply. Every suggestion is checked against what you own first.

If you run Ollama or LM Studio, put the endpoint in **Settings** and the same
prompt can be sent directly with no copy-paste.

## Building the executable

Pushing a tag builds and publishes automatically. To build locally on Windows:

```bash
pip install -r requirements.txt pyinstaller
pyinstaller DeckManager.spec
```

The exe lands in `dist/`. PyInstaller cannot cross-compile, so a Windows exe has
to be built on Windows.

## Releasing a new version

1. Bump `VERSION` in `paths.py`.
2. Commit and push.
3. Tag it and push the tag:

```bash
git tag v1.3.0
git push origin v1.3.0
```

GitHub Actions builds the exe on a Windows runner and publishes a release with
the file attached. Anyone running an older copy sees an update banner the next
time they open the app.

Pushes without a tag still build and run the checks, and the result is
downloadable from the Actions tab for 30 days, but no public release is created.

## How the update check works

On startup the app requests
`https://api.github.com/repos/Ben-Bobo/mtg-deck-manager/releases/latest`,
compares the returned tag against its own `VERSION`, and shows a banner if the
release is newer. It is cached for an hour and fails silently when offline.

If you rename the repository, update `GITHUB_REPO` in `updates.py` and the badge
URLs at the top of this file.

## Files

| File | Purpose |
| --- | --- |
| `main.py` | Entry point for the bundled exe |
| `run.py` | Entry point when running from source |
| `app.py` | HTTP routes |
| `db.py` | SQLite schema and queries |
| `paths.py` | Version, and where files live when frozen |
| `updates.py` | GitHub release check |
| `importer.py` | ManaBox CSV parsing |
| `scryfall.py` | Card data fetching and caching |
| `lab.py` | Deck Lab prompts and suggestion parsing |
| `static/` | The web interface |
| `DeckManager.spec` | PyInstaller build config |
| `.github/workflows/build.yml` | CI build and release |

## Backing up

Everything is in one SQLite file. From source it is `data/collection.db`; from
the exe it is `%LOCALAPPDATA%\DeckManager\collection.db`. Copy it to back up,
delete it to start over.

Set `DECKMANAGER_DATA` to keep the database somewhere else.

## Troubleshooting

**Port already in use** — the bundled app tries 8000, 8001, 8080, 8765, and 8899
before asking the OS for a free one. From source, use `python run.py --port 8001`.

**Cards stuck without details** — click **Look up missing** on the Import screen.

**A card shows as not found** — usually a promo whose ID has changed. Re-export
from ManaBox and import again.
