#!/usr/bin/env python3
"""Every release of one episode is one row, whatever other files share its number.

On fun's rex (2026-12-18) Animaniacs' Season 1 index 66 held four rows: You Risk Your Life three times,
one row per release (EDGE2020, the SD DVD pack, the EDGE2020 Repack), and a local 'Episode 66' holding
the three releases' Jockey for Position files, placed on ids Plex's agent lists for no episode and so on
their numbers. rex folds the rows of one season and index into one, each release a version, and keeps a
release's other file on that number apart (docs/feed-api.md, "Versions"). The local row survived the
fold, every You Risk Your Life row was another file of one of its releases, and the three were never
folded into one another: rows the survivor cannot take now fold among themselves.

`fixtures/feed/fold_rounds_1218.json` holds fun's six rows.

    python3 tests/test_feed_fold_rounds.py
"""
import json
import os
import shutil
import sys
import tempfile

from test_feed import LEGACY, MOUNT, Bytes, Server, check, results, serve

HERE = os.path.dirname(os.path.abspath(__file__))
FIXTURE = json.load(open(os.path.join(HERE, "fixtures", "feed", "fold_rounds_1218.json")))
YOU_RISK = ("226969", "227032", "227150")
JOCKEY = "118287"
GUID = "plex://episode/65dd8de4f97685e8c5508308"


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


def files(row):
    return sorted(media.get("Part", [{}])[0].get("file", "").rsplit("/", 1)[-1] for media in row.get("Media") or [])


def main():
    source = Bytes()
    for row in rows():
        for media in row.get("Media") or []:
            source.files.add("/dav/" + (media.get("_sid") or row.get("_sid")))
    bytes_port = serve(source.handler())
    risk_files = sorted(FIXTURE["rows"][key]["_sid"].rsplit("/", 1)[-1] for key in YOU_RISK)
    jockey_files = files(FIXTURE["rows"][JOCKEY])

    work = tempfile.mkdtemp(prefix="rex-foldrounds-")
    try:
        json.dump({"machineIdentifier": "00000000000000000000000000000000000000e9", "friendlyName": "rex-foldrounds",
                   "sections": LEGACY["sections"], "items": rows()}, open(os.path.join(work, "catalog.json"), "w"))
        server = Server(work, bytes_port)
        try:
            season = server.rows("/library/metadata/118318/children")
            on_66 = [row for row in season if row.get("index") == 66]
            risk = [row for row in on_66 if row.get("guid") == GUID]
            check("You Risk Your Life is one row on S1E66 holding its three releases' files",
                  len(risk) == 1 and files(server.row(risk[0]["ratingKey"])) == risk_files,
                  [(row.get("ratingKey"), files(server.row(row["ratingKey"]))) for row in risk])
            check("on the oldest of its keys", len(risk) == 1 and risk[0]["ratingKey"] == YOU_RISK[0],
                  [row.get("ratingKey") for row in risk])
            jockey = server.row(JOCKEY)
            check("the local Jockey for Position row keeps its three files apart, on its key",
                  files(jockey) == jockey_files and jockey.get("guid") == "local://" + JOCKEY, (files(jockey), jockey.get("guid")))
            check("S1E66 is those two rows, nothing else", sorted(row.get("ratingKey") for row in on_66) == sorted([JOCKEY, YOU_RISK[0]]),
                  [(row.get("ratingKey"), row.get("title")) for row in on_66])
        finally:
            server.stop()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
