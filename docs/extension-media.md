# Extension media and markers

An operator can authorize an extension to read a file revision and contribute intro and credits markers for any source. See [the extension API](extension-api.md) for the private network and token requirements.

Each response is JSON. A refusal is `{"error": "<reason>"}`.

## `GET /rex/extensions/media/{ratingKey}/{partId}`

Needs the grant's `media` permission.

```json
{"ratingKey": "10", "part": "11", "revision": "3f0c…", "durationMs": 1320000, "section": "1"}
```

- `revision` is opaque. It changes when the file behind the Part changes: its Media
  or Part id, its source, its path, its size, its hash or its duration. Source
  credentials and timestamps are not part of it, so a rotated source password does
  not change it, and neither does a re-push that only restamps the file.
- `sourceRef` is an opaque reference derived from the source and item IDs. Local items use the rating key and Part. `matchRevision` tracks changes to the matched IDs and episode numbering separately. File revisions depend on the information the source provides. A replacement with identical fields and no updated content hash is indistinguishable.
- `durationMs` is the Part's duration. It is `0` when rex has none, and then the Part
  takes no markers.

## `PUT /rex/extensions/media/{ratingKey}/{partId}/markers`

Needs the grant's `markers` permission.

```json
{"revision": "3f0c…", "markers": [
  {"type": "intro", "startMs": 0, "endMs": 3000},
  {"type": "credits", "startMs": 9000, "endMs": 12000}
]}
```

The body replaces the whole set this grant holds for the Part. `"markers": []` withdraws
it. Other grants' sets, the markers a person set and the markers rex generates itself are
never changed. A success answers `200` with the media fields above and the stored markers;
after a withdrawal the `markers` field is absent.

Each set is validated:

- The body has only `revision` and `markers`, and each marker has only `type`,
  `startMs` and `endMs`. Any unknown field is a `400`, not something rex ignores.
- `type` is `intro` or `credits`. A set holds at most one of each.
- `startMs` and `endMs` are integers with `0 <= startMs < endMs <= durationMs`.
- No two markers overlap.

## Which Parts take markers

Plex shows a row's markers on one timeline: the first Part of its first Media. Only
that Part takes markers, on a film or an episode whose first Media has exactly one Part.

| Request | Answer |
|---|---|
| Unknown or deleted row, or unknown Part | 404 |
| Row in a section the grant does not list | 404, the same answer as an unknown row |
| Missing `media` (GET) or `markers` (PUT) permission | 403 |
| Not a film or episode, a Part of a second version, one Part of several, a Part id held twice | 422 |
| PUT with markers on a Part with no known duration | 422 |
| Malformed body or marker | 400 |
| `revision` differs from the current one | 409; read the media again |
| Other methods | 405 with `Allow` |

## Storage and what clients see

Each set is kept on the row in the state file, one per grant id, stamped with the Part
and the revision it was written against. Sets survive restarts. A person's own `Marker`
rows are stored separately and are never rewritten.

A set is shown in `Marker` on the detail and play-queue answers, under `includeMarkers`,
in the shape rex's generated markers use (`type`, `startTimeOffset`, `endTimeOffset`).
It is shown only while all of the following hold. When one stops holding, the set is
hidden at once and nothing rewrites the row:

- the same grant and token still authorize `markers` in the row's section,
- the row's primary Part is still the one the set was written for;
- that Part's revision is unchanged.

When markers of the same type compete:

- a person's marker of a type wins over every set;
- a set's marker replaces the marker rex generated for that type;
- between grants, the set of the grant whose id sorts first wins.

A stale set stays stored until its grant writes again, which needs the new revision.
