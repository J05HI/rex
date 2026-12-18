#!/usr/bin/env python3
"""A version of an episode its source now places under another show leaves the row for that show.

On fun's rex (2026-12-17) Netflix's Monster S2E1 (the Menendez season), grabbed for Digimon S2E1 by a
wanted list and placed as Digimon's, was one of six versions of Digimon: Digital Monsters S2E1. zurg
then placed it as Monster's (TMDB 225634, IMDb tt13207736, TVDB 389492) S2E1 and pushed it again by
its probe digest; rex answered `unchanged`: the numbers were the same, so nothing said the version
left, and a row of several is never re-identified by one of its releases.

A version placed by ids none of which the row's title is known by -- the Guids Plex's agent lists
for the episode's show, and the ids the row and its show were identified by -- leaves the row, by
digest (asked for whole) or whole, for the show those ids name in Plex's agent: asked by its TMDB id
first, TMDB 225634 is Plex's own show for the Menendez story, its episode 4407525 that show's S1E1.
Placed by the anthology's ids (TMDB 113988), the file is Monster (2022)'s S2E1. Ids in common keep a
version where it is, so a title known by several TMDB entries is not left and joined again on every
push. A person's match keeps the row.

`fixtures/feed/episode_other_show_1217.json` holds fun's three rows, zurg's item and entry for the
file, and the Plex agent's answers rex asked for, recorded once.

    python3 tests/test_feed_episode_other_show.py
"""
import json
import os
import shutil
import tempfile
import urllib.parse

from test_feed import LEGACY, MOUNT, Bytes, Server, check, matches, results, serve

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = json.load(open(os.path.join(HERE, "fixtures", "feed", "episode_other_show_1217.json")))
ITEM = FIXTURE["item"]
EPISODE, SEASON, SHOW = "148956", "144119", "106118"
MONSTER = "plex://show/606ef58bff5b43002ce0589a"      # Monster (2022): TMDB 113988, the anthology
MENENDEZ = "plex://show/6b10aa3e61f3b0c10bd890b4"     # Plex's own show for TMDB 225634, the Menendez season
DIGIMON = "plex://show/5d9c08216c3e37001ecd4e69"


def rows():
    """fun's rows, every Media served by this test's one source under its mount."""
    out = []
    for key in (SHOW, SEASON, EPISODE):
        row = json.loads(json.dumps(FIXTURE["rows"][key]))
        if row.get("_source"):
            row["_source"] = "zurg"
        for media in row.get("Media") or []:
            if media.get("_source"):
                media["_source"] = "zurg"
            for part in media.get("Part") or []:
                sid = media.get("_sid") or row.get("_sid")
                part["file"] = "%s/%s" % (MOUNT, sid)
        out.append(row)
    return out


def item(whole=False, **ids):
    pushed = dict(ITEM, file="%s/%s" % (MOUNT, ITEM["path"]))
    if ids:
        pushed["ids"] = ids
    if whole:
        pushed["media_info"] = FIXTURE["entry"]["entry"]["media_info"]
    return pushed


def push(server, **ids):
    """As zurg pushes a file rex holds the probe of: by its digest, whole when rex asks for it."""
    status, body = server.feed("POST", "items", {"items": [item(**ids)]})
    asked = (body or {}).get("wants") or []
    if ITEM["id"] in asked:
        status, body = server.feed("POST", "items", {"items": [item(whole=True, **ids)]})
    return status, body, asked


def start(bytes_port, keys=None):
    work = tempfile.mkdtemp(prefix="rex-othershow-")
    json.dump({"machineIdentifier": "00000000000000000000000000000000000000e6", "friendlyName": "rex-othershow",
               "sections": LEGACY["sections"], "items": rows()}, open(os.path.join(work, "catalog.json"), "w"))
    json.dump(FIXTURE["plex"], open(os.path.join(work, "plex_cache.json"), "w"))
    return work, Server(work, bytes_port, keys=keys)


def versions(row):
    return [media.get("Part", [{}])[0].get("file", "").rsplit("/", 1)[-1] for media in row.get("Media") or []]


def show_of(server, row):
    return server.row(row.get("grandparentRatingKey")).get("guid") if row.get("grandparentRatingKey") else None


def main(keys=None):
    source = Bytes()
    for row in rows():
        for media in row.get("Media") or []:
            source.files.add("/dav/" + (media.get("_sid") or row.get("_sid")))
    bytes_port = serve(source.handler())
    name = ITEM["path"].rsplit("/", 1)[-1]

    work, server = start(bytes_port, keys)
    try:
        before = server.row(EPISODE)
        check("fun's S2E1 of Digimon holds six versions, Monster's first",
              show_of(server, before) == DIGIMON and len(before.get("Media") or []) == 6 and versions(before)[0] == name,
              (show_of(server, before), versions(before)))
        status, body, asked = push(server)
        check("placed under Monster by its digest, rex asks for it whole", ITEM["id"] in asked, body)
        check("the whole item is taken", status == 200 and not (body or {}).get("rejected"), body)
        keys_now = server.keys()
        moved = server.row(keys_now.get(ITEM["id"]))
        # rex asks Plex's agent by the TMDB id first: Plex holds TMDB 225634 as a show of its own,
        # and TMDB's episode 4407525 is its S1E1.
        check("it left Digimon's S2E1 for the show its ids name, Plex's Menendez story, on its own row",
              keys_now.get(ITEM["id"]) != EPISODE and show_of(server, moved) == MENENDEZ
              and (moved.get("parentIndex"), moved.get("index")) == (1, 1) and versions(moved) == [name],
              (keys_now.get(ITEM["id"]), show_of(server, moved), moved.get("parentIndex"), moved.get("index"), versions(moved)))
        left = server.row(EPISODE)
        check("Digimon's S2E1 keeps its key and its five Digimon versions",
              show_of(server, left) == DIGIMON and len(left.get("Media") or []) == 5 and name not in versions(left),
              (show_of(server, left), versions(left)))
        status, body, asked = push(server)
        check("pushed again by digest, nothing is asked for and nothing changes",
              status == 200 and not asked and body.get("unchanged") == 1 and not body.get("updated"), body)
        status, body, asked = push(server, imdb="tt13207736", tmdb=113988, tvdb=389492)
        again = server.keys()
        row = server.row(again.get(ITEM["id"]))
        check("placed by the anthology's ids instead, it is Monster (2022)'s S2E1, on the same key",
              status == 200 and not asked and again.get(ITEM["id"]) == keys_now.get(ITEM["id"]) and show_of(server, row) == MONSTER
              and (row.get("parentIndex"), row.get("index")) == (2, 1), (body, again.get(ITEM["id"]), show_of(server, row), row.get("parentIndex"), row.get("index")))
    finally:
        server.stop()
        if keys:
            for suffix in ("", "-wal", "-shm"):
                if os.path.exists(os.path.join(work, "plex_cache.db" + suffix)):
                    shutil.copy(os.path.join(work, "plex_cache.db" + suffix), keys["RECORD_TO"] + suffix)
        shutil.rmtree(work, ignore_errors=True)

    if keys:
        return 0
    # -- a person's match is theirs ---------------------------------------------------------------
    work, server = start(bytes_port)
    try:
        show = server.row(SHOW)
        status, _ = server.request("/library/metadata/%s/match?guid=%s&name=%s" % (
            SHOW, urllib.parse.quote(DIGIMON, safe=""), urllib.parse.quote("Digimon: Digital Monsters")), "PUT")
        listed = matches(server) or {}
        check("matched: a person Fix Matches Digimon to itself; its source lists the match",
              status == 200 and ITEM["release"] in listed, (status, sorted(listed)[:3]))
        status, body, asked = push(server)
        row = server.row(EPISODE)
        check("matched: placed under Monster, the version stays on the matched show's S2E1",
              not asked and versions(row)[:1] == [name] and len(row.get("Media") or []) == 6, (body, versions(row)))
    finally:
        server.stop()
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
