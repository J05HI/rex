#!/usr/bin/env python3
"""An episode is placed by any id its source knows for it, and a row that is not that episode moves there.

On fun's rex (2026-12-17) Animaniacs S1E44-E47 each held the files zurg placed on the next row's TMDB
episode: S1E45 "Wakko's America" (Plex's tmdb://1906437) held Four Score and Seven Migraines Ago,
placed on TMDB episode 1906438, Plex's S1E44. A repair had locked each row's index by an API edit, and
a person's locked field keeps its value through every push, as a real PMS keeps it through a refresh.
With the locks gone, every push of the same placement still changed nothing: the placement equalled
the one the row stored, and a row of several releases is never re-identified by one of them.

Plex's agent lists no TMDB id for these episodes at all, only IMDb and TVDB ids, and numbers them
otherwise than TMDB: DMM's S1E45, TMDB's Four Score and Seven Migraines Ago, is Plex's S1E44. Placed
by its TMDB id alone, a file falls back on its TMDB numbers, Plex's other episode. A source may place
an episode by its TVDB and IMDb ids too (`tvdb_episode`, `imdb_episode`), and rex takes Plex's episode
listing any of them. A row whose versions are all placed on ids none of which its own Guids (Plex's,
for the episode it sits on) list is identified again on its key by them, with its watch state. A row
whose index a person locked stays where they put it.

`fixtures/feed/locked_index_placed_1217.json` holds fun's six rows, zurg's items for them, and the Plex
agent's answers rex asked for, recorded once.

    python3 tests/test_feed_episode_placed_guid.py
"""
import json
import os
import shutil
import sys
import tempfile

from test_feed import LEGACY, MOUNT, Bytes, Server, check, results, serve

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = json.load(open(os.path.join(HERE, "fixtures", "feed", "locked_index_placed_1217.json")))
ITEMS = FIXTURE["items"]
# Plex's Season 1 numbers for each TMDB episode id the items name.
PLEX_INDEX = {1906438: 44, 1906437: 45, 1906435: 46, 1004884: 47}


def rows(locked=True):
    out = []
    for row in FIXTURE["rows"].values():
        row = json.loads(json.dumps(row))
        if not locked:
            row.pop("Field", None)
        for holder in [row] + list(row.get("Media") or []):
            if holder.get("_source"):
                holder["_source"] = "zurg"
        for media in row.get("Media") or []:
            for part in media.get("Part") or []:
                part["file"] = "%s/%s" % (MOUNT, media.get("_sid") or row.get("_sid"))
                if part.get("_source"):
                    part["_source"] = "zurg"
        out.append(row)
    return out


def pushed(item, tvdb=False):
    out = {key: value for key, value in dict(item, file="%s/%s" % (MOUNT, item["path"])).items() if key != "row"}
    if tvdb:
        out["tvdb_episode"] = FIXTURE["tvdb"][str(item["tmdb_episode"])]
    return out


def start(bytes_port, locked, keys=None):
    work = tempfile.mkdtemp(prefix="rex-placedguid-")
    json.dump({"machineIdentifier": "00000000000000000000000000000000000000e8", "friendlyName": "rex-placedguid",
               "sections": LEGACY["sections"], "items": rows(locked)}, open(os.path.join(work, "catalog.json"), "w"))
    json.dump(FIXTURE["plex"], open(os.path.join(work, "plex_cache.json"), "w"))
    return work, Server(work, bytes_port, keys=keys)


def guids(server, key):
    return [guid.get("id") for guid in server.row(key).get("Guid") or []]


Server.guids = guids


def where(server, item):
    """The row holding the item's file: its key, index and the TMDB episode its Guids name."""
    key = server.keys().get(item["id"])
    row = server.row(key)
    tmdb = [guid["id"][7:] for guid in row.get("Guid") or [] if guid.get("id", "").startswith("tmdb://")]
    return key, row.get("index"), tmdb


def main(keys=None):
    source = Bytes()
    for row in rows():
        for media in row.get("Media") or []:
            source.files.add("/dav/" + (media.get("_sid") or row.get("_sid")))
    bytes_port = serve(source.handler())
    four_score = next(item for item in ITEMS if item["tmdb_episode"] == 1906438)

    # -- the rows as fun held them: locked by a person -----------------------------------------------
    work, server = start(bytes_port, locked=True, keys=keys)
    try:
        before = where(server, four_score)
        check("fun's Four Score file sits on S1E45, Plex's tmdb 1906437, its index locked",
              before[1] == 45 and before[2] == ["1906437"], before)
        status, body = server.feed("POST", "items", {"items": [pushed(item) for item in ITEMS]})
        check("pushed as zurg places them, by digest: taken", status == 200 and not body.get("rejected") and not body.get("wants"), body)
        check("a person's locked index keeps each row where they put it",
              all(where(server, item)[1] == FIXTURE["rows"][item["row"]]["index"] for item in ITEMS),
              [where(server, item) for item in ITEMS])
    finally:
        server.stop()
        shutil.rmtree(work, ignore_errors=True)

    # -- the same rows with the locks gone ----------------------------------------------------------
    work, server = start(bytes_port, locked=False, keys=keys)
    try:
        server.request("/:/scrobble?key=118271&identifier=com.plexapp.plugins.library")
        status, body = server.feed("POST", "items", {"items": [pushed(item) for item in ITEMS]})
        check("unlocked, pushed as zurg pushes today, by TMDB episode alone: taken", status == 200 and not body.get("rejected"), body)
        stayed = [where(server, item)[0] == item["row"] for item in ITEMS]
        check("Plex lists no TMDB id for these episodes: each file stays on its key", all(stayed), [where(server, item) for item in ITEMS])
        status, body = server.feed("POST", "items", {"items": [pushed(item, tvdb=True) for item in ITEMS]})
        check("placed by their TVDB ids as well, by digest: taken", status == 200 and not body.get("rejected") and not body.get("wants"), body)
        placed = {item["id"].rsplit("/", 1)[-1][:40]: (item, where(server, item)) for item in ITEMS}
        wrong = {name: got for name, (item, got) in placed.items()
                 if got[1] != PLEX_INDEX[item["tmdb_episode"]] or "tvdb://%d" % FIXTURE["tvdb"][str(item["tmdb_episode"])] not in server.guids(got[0])}
        check("each file is on Plex's episode for the TVDB id its source placed it on", not wrong, wrong)
        kept = [name for name, (item, got) in placed.items() if got[0] != item["row"]]
        check("each row is re-identified on its own key", not kept, kept)
        check("the watch state on Four Score's row went with it", server.row("118271").get("viewCount") == 1,
              server.row("118271").get("viewCount"))
        status, body = server.feed("POST", "items", {"items": [pushed(item, tvdb=True) for item in ITEMS]})
        check("pushed again, nothing changes", status == 200 and body.get("unchanged") == len(ITEMS) and not body.get("updated"), body)
    finally:
        server.stop()
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
