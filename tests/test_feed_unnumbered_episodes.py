#!/usr/bin/env python3
"""A file its source pushes as an episode of a show but numbers nothing for is no episode of that show.

On fun's rex (2026-12-17) DMM placed three releases as shows and left some of their files without
numbers: the TSiNT DVD season packs of The Animals of Farthing Wood (`VTS_02_0.VOB.mpg` and the
rest), the 1939 Buck Rogers serial inside the 1979 show's pack, Futurama's Polish season 6. zurg
pushed each as an episode with the show's ids and no `season` or `episode`, and rex numbered them in
their release's file order under that show: every one became a version of a real episode (Farthing
Wood S1E4 held two DVD streams beside its three episode releases) or an "Episode N" row beside them.

Such a file is taken as `kind: "unplaced"` is: a version it is of an episode row leaves the row,
asked for whole when it came by its digest, and the file is shown unmatched in a show titled with
its release's name, numbered in that release's file order. A person's match keeps its row.

`fixtures/feed/unnumbered_episodes_1217.json` holds fun's rows, zurg's items and entries.

    python3 tests/test_feed_unnumbered_episodes.py
"""
import json
import os
import shutil
import tempfile
import urllib.parse

from test_feed import LEGACY, MOUNT, Bytes, Server, check, results, serve

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = json.load(open(os.path.join(HERE, "fixtures", "feed", "unnumbered_episodes_1217.json")))
VOB, POLISH = FIXTURE["items"]
EPISODE, SPECIAL = "133145", "226407"
FARTHING = "plex://show/5d9c0801ba6eb9001fb992d4"
FUTURAMA = "plex://show/5d9c0819cb3ffa001f1b207c"


def rows():
    out = []
    for row in FIXTURE["rows"].values():
        row = json.loads(json.dumps(row))
        if row.get("_source"):
            row["_source"] = "zurg"
        for media in row.get("Media") or []:
            if media.get("_source"):
                media["_source"] = "zurg"
            for part in media.get("Part") or []:
                part["file"] = "%s/%s" % (MOUNT, media.get("_sid") or row.get("_sid"))
                if part.get("_source"):
                    part["_source"] = "zurg"
        out.append(row)
    return out


def item(pushed, whole=False):
    out = dict(pushed, file="%s/%s" % (MOUNT, pushed["path"]))
    if whole:
        out["media_info"] = FIXTURE["entries"][pushed["id"]]["media_info"]
    return out


def push(server, pushed):
    """As zurg pushes a file rex holds the probe of: by its digest, whole when rex asks for it."""
    status, body = server.feed("POST", "items", {"items": [item(pushed)]})
    asked = (body or {}).get("wants") or []
    if pushed["id"] in asked:
        status, body = server.feed("POST", "items", {"items": [item(pushed, whole=True)]})
    return status, body, asked


def start(bytes_port):
    work = tempfile.mkdtemp(prefix="rex-unnumbered-")
    json.dump({"machineIdentifier": "00000000000000000000000000000000000000e7", "friendlyName": "rex-unnumbered",
               "sections": LEGACY["sections"], "items": rows()}, open(os.path.join(work, "catalog.json"), "w"))
    json.dump(FIXTURE["plex"], open(os.path.join(work, "plex_cache.json"), "w"))
    return work, Server(work, bytes_port)


def files(row):
    return [media.get("Part", [{}])[0].get("file", "").rsplit("/", 1)[-1] for media in row.get("Media") or []]


def show_of(server, row):
    show = server.row(row.get("grandparentRatingKey")) if row.get("grandparentRatingKey") else {}
    return show.get("guid"), show.get("title")


def main():
    source = Bytes()
    for row in rows():
        for media in row.get("Media") or []:
            source.files.add("/dav/" + (media.get("_sid") or row.get("_sid")))
    bytes_port = serve(source.handler())
    vob, polish = VOB["path"].rsplit("/", 1)[-1], POLISH["path"].rsplit("/", 1)[-1]

    work, server = start(bytes_port)
    try:
        before = server.row(EPISODE)
        check("fun's Farthing Wood S1E4 holds a TSiNT DVD stream among its versions", vob in files(before) and len(files(before)) == 5,
              files(before))
        status, body, asked = push(server, VOB)
        check("the DVD stream, pushed unnumbered by its digest, is asked for whole", VOB["id"] in asked, body)
        check("and taken whole", status == 200 and not (body or {}).get("rejected"), body)
        keys = server.keys()
        moved, left = server.row(keys.get(VOB["id"])), server.row(EPISODE)
        check("Farthing Wood's S1E4 keeps its key and its four other versions, the DVD stream gone",
              vob not in files(left) and len(files(left)) == 4 and show_of(server, left)[0] == FARTHING, files(left))
        check("the DVD stream is unmatched, apart: no Farthing Wood episode, under a show titled with its release",
              keys.get(VOB["id"]) != EPISODE and show_of(server, moved)[0] != FARTHING
              and str(show_of(server, moved)[0]).startswith("local://") and show_of(server, moved)[1] == VOB["name"]
              and str(moved.get("guid")).startswith("local://") and files(moved) == [vob],
              (keys.get(VOB["id"]), show_of(server, moved), moved.get("guid"), files(moved)))
        status, body, asked = push(server, VOB)
        check("pushed again by digest, nothing is asked for and nothing changes",
              status == 200 and not asked and body.get("unchanged") == 1, body)

        special = server.row(SPECIAL)
        check("fun's Futurama 'Episode 1' special holds the unnumbered Polish S06E04",
              files(special) == [polish] and show_of(server, special)[0] == FUTURAMA, (files(special), show_of(server, special)))
        status, body, asked = push(server, POLISH)
        keys = server.keys()
        moved = server.row(keys.get(POLISH["id"]))
        check("the Polish file leaves Futurama for an unmatched show titled with its release",
              show_of(server, moved)[0] != FUTURAMA and show_of(server, moved)[1] == POLISH["name"]
              and str(moved.get("guid")).startswith("local://") and files(moved) == [polish],
              (status, body, keys.get(POLISH["id"]), show_of(server, moved), files(moved)))
        futurama = [row for row in server.rows("/library/sections/2/all?includeGuids=1") if row.get("guid") == FUTURAMA]
        # fun's Futurama held more; here the special was its only episode, so the show goes once empty.
        check("no unnumbered file is left among Futurama's episodes",
              not futurama or not any(polish in files(episode) for episode in server.rows("/library/metadata/%s/allLeaves" % futurama[0]["ratingKey"])),
              [row.get("ratingKey") for row in futurama])
    finally:
        server.stop()
        shutil.rmtree(work, ignore_errors=True)

    # -- a person's match is theirs ---------------------------------------------------------------
    work, server = start(bytes_port)
    try:
        status, _ = server.request("/library/metadata/%s/match?guid=%s&name=%s" % (
            "119134", urllib.parse.quote(FARTHING, safe=""), urllib.parse.quote("The Animals of Farthing Wood")), "PUT")
        status, body, asked = push(server, VOB)
        row = server.row(EPISODE)
        check("matched: a person Fix Matched the show; the DVD stream stays where they matched it",
              not asked and vob in files(row), (body, files(row)))
    finally:
        server.stop()
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
