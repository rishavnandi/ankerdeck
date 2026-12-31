# AnkerDeck

An unofficial dashboard for AnkerGames' top and trending game charts, with each title matched to its CrossOver rating in the CodeWeavers compatibility database. The web server renders saved chart snapshots from SQLite or PostgreSQL and does not scrape during page requests.

## Run locally

Requires Go 1.27 or newer.

```sh
go run .
```

Open <http://localhost:8080>. Configuration is optional:

| Variable | Default | Description |
| --- | --- | --- |
| `ADDR` | `:8080` | HTTP listen address |
| `DB_PATH` | `ankerdeck.db` | SQLite database path |
| `DATABASE_URL` | unset | PostgreSQL connection URL; when set, it replaces SQLite |

`GET /healthz` returns `ok`. The home page shows the first five entries from each chart and rating coverage. `/top-games` shows up to 500 top games, and `/trending` shows the 20 trending titles. Search (title or genre), rating filters, and sorting run in the browser and sync with the URL.

## Refresh a weekly snapshot

1. Fetch fresh AnkerGames charts (500 top + 20 trending) via `httpcloak` and resolve real CodeWeavers slugs against CodeWeavers' public compatibility sitemap (`sitemap-c4p`) and `data/crossover-aliases.json`:

```sh
uv run scripts/refresh-snapshot.py
```

This carries forward verified ratings from `data/weekly-snapshot.json`, replaces unmatched 404 links with CodeWeavers search links, and writes only newly matched unrated slugs to `data/crossover-slugs.json`.

2. If `data/crossover-slugs.json` is non-empty, open `https://www.codeweavers.com/` in Chrome, paste `scripts/crossover-check.js` into DevTools, run `copy(await crossoverCheck(<slugs>))`, save the JSON to `data/crossover-ratings.json`, and map the ratings through `ratings.go`:

```sh
go run . -apply-ratings data/crossover-ratings.json
```

3. Seed local SQLite or production Neon PostgreSQL:

```sh
go run . -seed data/weekly-snapshot.json
```

```sh
export DATABASE_URL='<Neon pooled connection URL>'
./scripts/seed-weekly.sh data/weekly-snapshot.json
```

Keep `DATABASE_URL` in your shell or a secret manager. Never commit credentials to Git.

## Data and compatibility ratings

The snapshot stores both charts, their update times, game metadata, and CrossOver badge details. `ratings.go` is the single source of truth that maps CodeWeavers Mac rating labels to star counts and badge statuses. Ratings are for CrossOver on Mac; select a badge to open its report or CodeWeavers search.

The `testdata/` HTML files are captured source pages retained as reference fixtures.

## Vercel

The app uses Vercel's Go framework preset and listens on `PORT`. Set `DATABASE_URL` to the production Neon pooled PostgreSQL connection URL. Vercel reloads the saved snapshot from the database for each page request. There is no cron job or refresh endpoint.

Deploy by pushing to `main` (linked to Vercel) or running `vercel --prod`.
