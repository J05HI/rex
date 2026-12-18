#!/usr/bin/env python3
"""The extension API's library read (`library`, docs/extension-api.md), black-box on
`catalog_ui.json`: the grant's libraries, a film library paged by ratingKey, a show library's
shows with their episodes in order, and what a grant may not read -- another library (404, as
one that does not exist), the read without the permission (403), any method but GET (405).

    python3 tests/test_extension_library.py
"""
import json
import os
import sys
import tempfile

from test_extensions import call, grant, write_grants, serve
from test_unclaimed_gate import CATALOG, check, results, stop

TOKEN = "library-token-STUB"


def put(port, path, document):
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("PUT", path, body=json.dumps(document), headers={"Content-Type": "application/json"})
        response = conn.getresponse()
        response.read()
        return response.status
    finally:
        conn.close()


def main():
    catalog = json.load(open(CATALOG))
    items = catalog["items"]
    films = sorted(int(item["ratingKey"]) for item in items if item.get("type") == "movie" and str(item.get("librarySectionID")) == "1"
                   and not item.get("deletedAt"))
    folder = tempfile.mkdtemp(prefix="rex-ext-library-")
    grants_path = os.path.join(folder, "grants.json")
    write_grants(grants_path, {"channels": grant(TOKEN, sections=("1", "2"), permissions=("library",)),
                               "films": grant("films-token", sections=("1",), permissions=("library",)),
                               "events": grant("events-token", sections=("1", "2"), permissions=("events",))})
    port, proc = serve(grants_path, None)
    bearer = "Bearer " + TOKEN
    try:
        status, body = call(port, "GET", "/rex/extensions/library", bearer)
        titles = {section["id"]: section["type"] for section in body.get("sections", [])} if status == 200 else {}
        check("the grant's libraries, with their kinds", status == 200 and titles.get("1") == "movie" and titles.get("2") == "show", (status, body))

        status, body = call(port, "GET", "/rex/extensions/library?section=1", bearer)
        listed = [int(item["ratingKey"]) for item in body.get("items", [])] if status == 200 else []
        check("a film library's films, by ratingKey (%d)" % len(listed), listed == films[:200] and len(listed) > 0, (status, listed[:5], films[:5]))
        first = body.get("items", [{}])[0] if status == 200 else {}
        check("a film reads as rex shows it: title, type, length", first.get("title") and first.get("type") == "movie"
              and "file" not in json.dumps(first) and "Part" not in first, first)
        if len(films) > 1:
            status, body = call(port, "GET", "/rex/extensions/library?section=1&after=%d" % films[0], bearer)
            check("after= goes on past that ratingKey", status == 200 and [int(item["ratingKey"]) for item in body["items"]][:1] == films[1:2], body)

        status, body = call(port, "GET", "/rex/extensions/library?section=2", bearer)
        shows = body.get("items", []) if status == 200 else []
        episodes = [episode for show in shows for episode in show.get("episodes", [])]
        orders = [[(episode["season"], episode["episode"]) for episode in show.get("episodes", [])] for show in shows]
        check("a show library's shows with their episodes (%d shows, %d episodes)" % (len(shows), len(episodes)),
              status == 200 and shows and episodes and all(show["type"] == "show" for show in shows)
              and all(episode["type"] == "episode" for episode in episodes), body if status != 200 else shows[:1])
        check("each show's episodes in season and episode order", all(order == sorted(order) for order in orders), orders[:2])

        check("a library the grant does not name is a 404",
              call(port, "GET", "/rex/extensions/library?section=2", "Bearer films-token")[0] == 404)
        check("a library that does not exist is a 404", call(port, "GET", "/rex/extensions/library?section=999", bearer)[0] == 404)
        check("a grant without library is a 403", call(port, "GET", "/rex/extensions/library", "Bearer events-token")[0] == 403)
        check("no token is a 401", call(port, "GET", "/rex/extensions/library")[0] == 401)
        check("a bad cursor is a 400", call(port, "GET", "/rex/extensions/library?section=1&after=x", bearer)[0] == 400)
        check("anything but GET is a 405", call(port, "POST", "/rex/extensions/library", bearer)[0] == 405)

        # A registered source reads the same, over every library, under the feed's gate.
        check("a source registers", put(port, "/rex/sources/channels", {"url": "http://127.0.0.1:9"}) == 200)
        status, body = call(port, "GET", "/rex/feed/channels/library")
        check("a source reads every library", status == 200 and {s["id"] for s in body.get("sections", [])} >= {"1", "2"}, (status, body))
        status, body = call(port, "GET", "/rex/feed/channels/library?section=1")
        check("a source pages a library as a grant does", status == 200 and [int(i["ratingKey"]) for i in body.get("items", [])] == films[:200], (status, body))
        check("an unregistered source reads nothing", call(port, "GET", "/rex/feed/nobody/library")[0] == 404)
    finally:
        stop(proc)
    failed = len([ok for ok in results if not ok])
    print("\n%d/%d passed" % (len(results) - failed, len(results)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
