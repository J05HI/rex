#!/usr/bin/env python3
"""A film its source now places as another title moves there, as an episode does.

On fun's rex (2026-12-17) zurg corrected two film releases' ids by hand and pushed them again;
rex answered `updated` and moved neither:

* the Baws End of Evangelion release, a film of one version DMM's stale hash ids had placed as
  The Dark Horse, now placed as The End of Evangelion, which the library already held (the ARC
  release's row): its row stayed The Dark Horse. Pushed placed as a title another row already is,
  a film is that row's version, as a first push of it would have made it.
* Peter Pan.mkv, one of two versions of the 1953 film, now placed as the 2003 film: a row of
  several was never re-identified by one of its releases, so it stayed a version of the 1953
  film. A version its source places as another film leaves the row for a row of its own, as an
  episode's version placed on other numbers does (`test_feed_kind_change.py`).

zurg pushes a hand-set id at once, as the IMDb id alone, and DMM's placement of it (IMDb and
TMDB) minutes later, both by the file's probe digest alone, since rex holds its probe. A digest
push is applied as it is: its ids were kept, nothing was identified, and the next push, compared by
its IMDb id, matched them: the film was never asked about again.

The feed's late ids (docs/feed-api.md) already held for a film of one version whose new title
the library lacked (You've Got Mail, the same day). A person's Fix Match still wins: a row they
matched keeps every version a later placement names otherwise.

`fixtures/feed/late_film_ids_1217.json` holds the four releases' zurg entries and the Plex agent's
answers for their ids, as fun held them that day.

    python3 tests/test_feed_late_film_ids.py
"""
import hashlib
import json
import os
import shutil
import tempfile
import urllib.parse

from test_feed import LEGACY, MOVIE_GUID, MOUNT, Bytes, Server, check, matches, results, serve

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = json.load(open(os.path.join(HERE, "fixtures", "feed", "late_film_ids_1217.json")))
ENTRIES = {entry["path"]: entry["entry"] for entry in FIXTURE["entries"]}
ARC, BAWS, PAN, PAN53 = (entry["path"] for entry in FIXTURE["entries"])
EVA = "plex://movie/5d9f352a4441b1001fa0e33a"
DARK_HORSE = "plex://movie/5d776aee23d5a3001f50aac1"
PAN_1953 = "plex://movie/5d78b9b65a0af8001e39b31e"
PAN_2003 = "plex://movie/5d776835e6d55c002040d2a1"


def item(path, leg, hand=False, whole=True):
    """zurg's item for `path` as its feed code pushes a film: kind and the ids DMM placed it by. With
    `hand`, the push zurg sends the moment an id is set by hand, before DMM placed it again: the IMDb
    id alone. Not `whole`, by its probe digest alone, as zurg pushes a file rex already probed."""
    entry = ENTRIES[path]
    ids = FIXTURE[leg].get(path) or FIXTURE["before"][path]
    pushed = {"kind": "movie", "probe": hashlib.sha1(json.dumps(entry["media_info"], sort_keys=True).encode()).hexdigest()}
    if hand:
        ids = {"imdb": ids["imdb"]}
    return {"id": path, "path": path, "file": "%s/%s" % (MOUNT, path), "name": entry["name"],
            "release": path.rsplit("/", 1)[0], "size": entry["size"], "hash": entry["hash"],
            "media_info": entry["media_info"] if whole else None, "ids": dict(ids), **pushed}


def fun_row():
    """fun's row 162532 as its rex.db held it, its file under this source's mount."""
    row = json.loads(json.dumps(FIXTURE["rows"]["162532"]))
    row["_source"] = "zurg"
    for media in row["Media"]:
        for part in media["Part"]:
            part["file"] = "%s/%s" % (MOUNT, row["_sid"])
    return row


def start(bytes_port, rows=()):
    work = tempfile.mkdtemp(prefix="rex-latefilm-")
    json.dump({"machineIdentifier": "00000000000000000000000000000000000000e5", "friendlyName": "rex-latefilm",
               "sections": LEGACY["sections"], "items": list(rows)}, open(os.path.join(work, "catalog.json"), "w"))
    json.dump(FIXTURE["plex"], open(os.path.join(work, "plex_cache.json"), "w"))
    server = Server(work, bytes_port)
    # As zurg pushed them before the correction: a release at a time.
    for path in (ARC, PAN53, PAN) if rows else (ARC, BAWS, PAN53, PAN):
        server.feed("POST", "items", {"items": [item(path, "before")]})
    return work, server


def files(row):
    return sorted(part.get("file", "").rsplit("/", 1)[-1] for media in row.get("Media") or [] for part in media.get("Part") or [])


def name(path):
    return path.rsplit("/", 1)[-1]


def before(server, label):
    keys = server.keys()
    eva, horse, pan = server.row(keys.get(ARC)), server.row(keys.get(BAWS)), server.row(keys.get(PAN))
    check("%s: as placed before, the ARC release is The End of Evangelion, the Baws one The Dark Horse" % label,
          eva.get("guid") == EVA and horse.get("guid") == DARK_HORSE and keys.get(ARC) != keys.get(BAWS),
          (eva.get("guid"), horse.get("guid")))
    check("%s: both Peter Pans are one 1953 film of two versions" % label,
          keys.get(PAN) == keys.get(PAN53) and pan.get("guid") == PAN_1953 and len(pan.get("Media") or []) == 2,
          (keys.get(PAN), keys.get(PAN53), pan.get("guid"), files(pan)))
    return keys


def main():
    source = Bytes()
    for path in ENTRIES:
        source.files.add("/dav/" + path)
    bytes_port = serve(source.handler())

    # -- the source's correction, pushed whole ----------------------------------------------------
    work, server = start(bytes_port)
    try:
        old = before(server, "whole")
        # As zurg sent them: the hand-set id first, then DMM's placement of it.
        # rex holds both files' probes, so zurg sends each by its digest alone.
        hand = [item(BAWS, "after", hand=True, whole=False), item(PAN, "after", hand=True, whole=False)]
        status, body = server.feed("POST", "items", {"items": hand})
        if body.get("wants"):
            server.feed("POST", "items", {"items": [dict(entry, media_info=ENTRIES[entry["id"]]["media_info"])
                                                   for entry in hand if entry["id"] in body["wants"]]})
        placed = [item(BAWS, "after", whole=False), item(PAN, "after", whole=False)]
        status, body = server.feed("POST", "items", {"items": placed})
        if body.get("wants"):
            status, body = server.feed("POST", "items", {"items": [dict(entry, media_info=ENTRIES[entry["id"]]["media_info"])
                                                                  for entry in placed if entry["id"] in body["wants"]]})
        check("whole: the corrected placements are taken", status == 200 and not body.get("rejected"), body)
        keys = server.keys()
        eva = server.row(keys.get(BAWS))
        check("whole: the Baws release is a version of The End of Evangelion's row, the ARC release's key",
              keys.get(BAWS) == keys.get(ARC) == old.get(ARC) and eva.get("guid") == EVA
              and files(eva) == sorted([name(ARC), name(BAWS)]),
              (keys.get(BAWS), keys.get(ARC), old.get(ARC), eva.get("guid"), files(eva)))
        horses = [row for row in server.rows("/library/sections/1/all?includeGuids=1") if row.get("guid") == DARK_HORSE]
        check("whole: no Dark Horse is left in Movies", horses == [], [(row.get("ratingKey"), files(row)) for row in horses])
        pan, pan53 = server.row(keys.get(PAN)), server.row(keys.get(PAN53))
        check("whole: Peter Pan.mkv left the 1953 film for a 2003 film of its own",
              keys.get(PAN) != keys.get(PAN53) and pan.get("guid") == PAN_2003 and files(pan) == [name(PAN)],
              (keys.get(PAN), keys.get(PAN53), pan.get("guid"), files(pan)))
        check("whole: the 1953 film keeps its key and its other version",
              keys.get(PAN53) == old.get(PAN53) and pan53.get("guid") == PAN_1953 and files(pan53) == [name(PAN53)],
              (keys.get(PAN53), old.get(PAN53), pan53.get("guid"), files(pan53)))
        status, body = server.feed("POST", "items", {"items": [item(BAWS, "after", whole=False), item(PAN, "after", whole=False)]})
        check("whole: pushed again by digest, nothing changes and nothing is asked for", status == 200 and body.get("unchanged") == 2
              and not body.get("updated") and not body.get("created") and not body.get("wants"), body)
        check("whole: nor does it move anything", server.keys() == keys, server.keys())
    finally:
        server.stop()
        shutil.rmtree(work, ignore_errors=True)

    # -- fun's own row, where the hand-set id had already reached it ---------------------------------
    work, server = start(bytes_port, [fun_row()])
    try:
        keys = server.keys()
        check("fun's row: the Baws release is row 162532, The Dark Horse",
              keys.get(BAWS) == "162532" and server.row("162532").get("guid") == DARK_HORSE, (keys.get(BAWS), server.row("162532").get("guid")))
        placed = [item(BAWS, "after", whole=False)]
        status, body = server.feed("POST", "items", {"items": placed})
        if body.get("wants"):
            status, body = server.feed("POST", "items", {"items": [item(BAWS, "after")]})
        keys = server.keys()
        eva = server.row(keys.get(BAWS))
        check("fun's row: DMM's placement makes it a version of The End of Evangelion's row",
              keys.get(BAWS) == keys.get(ARC) and eva.get("guid") == EVA and files(eva) == sorted([name(ARC), name(BAWS)]),
              (keys.get(BAWS), keys.get(ARC), eva.get("guid"), files(eva), body))
    finally:
        server.stop()
        shutil.rmtree(work, ignore_errors=True)

    # -- a person's match is theirs ---------------------------------------------------------------
    work, server = start(bytes_port)
    try:
        old = before(server, "matched")
        key = old.get(PAN)
        status, _ = server.request("/library/metadata/%s/match?guid=%s&name=%s&year=1992"
                                   % (key, urllib.parse.quote(MOVIE_GUID, safe=""), urllib.parse.quote("Blame It on the Bellboy")), "PUT")
        listed = matches(server) or {}
        check("matched: a person Fix Matches the Peter Pan of two; its source lists the match",
              status == 200 and PAN.rsplit("/", 1)[0] in listed, (status, listed))
        server.feed("POST", "items", {"items": [item(PAN, "after")]})
        keys = server.keys()
        row = server.row(key)
        check("matched: placed as the 2003 film, the row of two stays as the person matched it",
              keys.get(PAN) == keys.get(PAN53) == key and row.get("guid") == MOVIE_GUID and len(row.get("Media") or []) == 2,
              (keys.get(PAN), keys.get(PAN53), key, row.get("guid"), files(row)))
    finally:
        server.stop()
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
