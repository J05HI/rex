# The extension API

Operators can let a tool read playback events, read what a library holds or contribute [intro and credits markers](extension-media.md) for a library. Each installation gets a separate token. The API is off by default.

## Grants

`REX_EXTENSION_GRANTS` names a JSON file the operator keeps, mode `0600` (a file anyone else
can read grants nothing). One entry per installation:

```json
{"scanner": {"tokenSha256": "<sha256 of the token, 64 lowercase hex>",
             "sections": ["1"], "viewers": ["1"],
             "permissions": ["events", "library", "media", "markers"]}}
```

- The installation sends its token as `Authorization: Bearer <token>`; rex compares its SHA-256
  with each grant's. Neither the owner's Plex token nor `REX_FEED_TOKEN` admits these routes.
- `sections` are library section ids, `viewers` account ids (the owner is `1`, a share its
  plex.tv id). An event must match both lists. A media scan is a shared library operation scoped to the listed sections.
- The file is read on each use. Replace it atomically to change or revoke a grant.
- A malformed grant (a hash that is not 64 lowercase hex, a list that is not strings) grants
  nothing and is logged. Reusing the same token across installations invalidates the file.
- `/rex/extensions/*` answers only peers on a private network (loopback, RFC 1918, 100.64/10,
  link-local, ULA), read off the socket. Any other peer gets the ordinary PMS answer.
- With no `REX_EXTENSION_GRANTS` the routes answer 404 and no journal is kept.

Answers: 401 without a token or with one no grant has, 403 when the grant lacks the route's
permission.

## Events (`events`)

`GET /rex/extensions/events?after=N`

```json
{"next": 42, "events": [{"id": "9f1c…", "cursor": 41, "viewer": "1", "section": "1",
  "ratingKey": "10", "session": "abc", "action": "stop", "positionMs": 301234,
  "durationMs": 734167, "file": "/mnt/rex/movies/Film/film.mkv"}]}
```

- No `after`: the tail. `next` is the newest cursor and `events` is empty; start from there.
- `after=0`: from the oldest event kept.
- `after=N`: events with a greater cursor, at most 500 per answer. `next` is the cursor to ask
  with next, past events this grant may not see. A cursor ahead of the journal (rex's state was
  replaced) or older than what is kept answers **410**: start again with `after=0`.
- `id` is stable and opaque; `cursor` rises by one per event across restarts on the same state.
  `session` is a viewer-scoped hash of the session identifier or client identifier.
  `origin` distinguishes a timeline report, an explicit action and a session expiry.
- `file` is a single-version item's sole Part's `file`, when it has one, for matching by path.

Actions, from accepted `/:/timeline` reports (a report rex refuses is no event) and explicit
`/:/scrobble` / `/:/unscrobble`:

| Action | When |
|---|---|
| `start` | the first `playing` report of a play |
| `pause` / `resume` | `paused` after playing; `playing` after paused |
| `seek` | inferred from a position change over 500 ms while paused or a jump of over 10 seconds plus 10% of elapsed playing time. The event includes `inferred` and `paused` |
| `progress` | a `playing` report, at most every 30 s per play |
| `stop` | a `stopped` report for an active session, at its position (the last one heard if it has none); a play silent for 210 s stops at its last position |
| `watched` / `unwatched` | Mark as Played / Unplayed, one per film, episode or track marked (`positionMs` the duration, or 0) |

`buffering` reports keep the position and say nothing. Each event is the account that made the
report. The journal keeps the last 10,000 events in `<state file>.extensions.jsonl` (0600)
beside rex's state, or in memory under `--no-state`.

## Library (`library`)

`GET /rex/extensions/library` lists the grant's film and show libraries:

```json
{"sections": [{"id": "1", "title": "Movies", "type": "movie"}, {"id": "2", "title": "TV Shows", "type": "show"}]}
```

`GET /rex/extensions/library?section=1&after=K` pages one of them by ratingKey, 500 films or 25 shows at a time:
a film library's films, or a show library's shows, each with all its episodes in season and
episode order. `next`, when there are more, is the `after` to ask with next.

```json
{"section": "2", "type": "show", "next": "100388", "items": [
  {"ratingKey": "100300", "type": "show", "title": "Firefly", "year": 2002, "contentRating": "TV-14",
   "genres": ["Drama", "Science Fiction"], "collections": ["Space"],
   "episodes": [{"ratingKey": "100302", "type": "episode", "title": "Serenity", "season": 1, "episode": 1,
                 "durationMs": 5280000, "contentRating": "TV-14"}]}]}
```

- An entry is what rex shows of the row: `ratingKey`, `type`, `title`, `year`, `contentRating`,
  `summary`, `originallyAvailableAt`, `addedAt`, `guid`, `durationMs` (its first version's),
  Plex's `genres` and its `collections`, each only when the row has it. Never a file's path, a
  source or a link to the bytes.
- Rows in the trash or deleted are left out, as a library listing leaves them out.
- A library the grant does not list answers 404, as one that does not exist. A cursor that is
  no number is a 400; any method but GET a 405.
- The grant's `viewers` do not narrow it: it reads the libraries as their owner does.

A registered source reads the same answer, over every library, at
[`GET /rex/feed/{source}/library`](feed-api.md#get-rexfeedsourcelibrary----what-the-library-holds).

## Media and markers (`media`, `markers`)

`GET /rex/extensions/media/{ratingKey}/{partId}` (`media`) and
`PUT /rex/extensions/media/{ratingKey}/{partId}/markers` (`markers`): the permission is checked
with the token (403 without it), then the request is served by
`runtime/extension_media.rs`.
