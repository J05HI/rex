# Timed playback observations

A player or companion can ask rex for moments in the exact movie or episode file and audio track it opened. The owner can publish reviewed ranges for any source. A viewer chooses an action locally. This API never changes playback bytes, Plex markers, watch progress or subtitle selection. Stock Plex clients do not act on it.

## Choose a target

Read `GET /library/metadata/{ratingKey}` with `Accept: application/json`. Select the actual Media version, Part and a Stream with `streamType` 2. Use their IDs, including the Stream ID even when two tracks have the same language. Reopen the sheet after a change of Part, track or release. A split movie has a separate time origin on each Part.

`GET /rex/segments/{ratingKey}/{partId}/{audioStreamId}` returns a JSON sheet. `HEAD` checks access without returning the body. Use the normal `X-Plex-Token` header on a claimed server. Anyone allowed to see the item can read its observations. Only the server owner can write. Treat unclaimed or token-free access as privileged and keep it isolated.

```json
{
  "ratingKey": "1",
  "partId": "10",
  "audioStreamId": "102",
  "audioOrdinal": 0,
  "audioIndex": 1,
  "durationMs": 90000,
  "contentId": "<opaque version fingerprint>",
  "revision": "<opaque current revision>",
  "ranges": []
}
```

`audioOrdinal` is the zero-based position among audio tracks. `audioIndex` is the source stream index when available, otherwise null. `contentId` binds the sheet to the known source, release, Part, duration and audio identity. It is a digest of catalog metadata. The source must signal byte changes with an updated hash or other identifying field. A silent byte swap with identical metadata is undetectable. A changed identity returns an empty list. A catalog rebuild can also drop edits, so keep local copies.

## Publish reviewed observations

Send `PUT` to the same path with `Content-Type: application/json`. Copy the revision from GET and replace the entire list. An empty array clears this track. A successful response contains the updated sheet.

```json
{
  "revision": "<revision from GET>",
  "ranges": [
    {"startMs": 850, "endMs": 1350, "category": "language"},
    {"startMs": 900, "endMs": 1800, "category": "loud"}
  ]
}
```

Use whole milliseconds from the start of this Part. Start is inclusive and end is exclusive. Ranges may overlap. Each requires exactly the three fields shown and must satisfy `0 <= startMs < endMs <= durationMs`. The maximum is 2,048 ranges and 256 KiB per update. No free text, transcript, viewer policy or action goes into this shared record.

Categories are `language`, `violence`, `nudity`, `scare`, `loud`, `intro`, `recap`, `credits`, `preview`, `commercial`, `intermission`, `highlight` and `custom`.

| Status | Next step |
| --- | --- |
| 400, 413 | Correct the shape, size or times. |
| 401, 403 | Check the account and ownership. |
| 404 | Check access, title type and the selected IDs. |
| 405 | Use GET, HEAD or PUT. |
| 409 | Fetch again and review both versions before reapplying edits. |
| 422 | Resolve ambiguous IDs or missing Part duration at the source. |

The companion in `rex-addons/timed-playback` can prepare and review a sheet, export sidecars or render a local copy. Every player path needs its own verification, particularly with passthrough audio.
