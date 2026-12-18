#!/usr/bin/env python3
"""The library read (`GET /rex/feed/{source}/library`) reads only the rows of the page it answers.

The Channels addon reads the whole library every hour, a page at a time. The first build of the
read chose each page by reading every row of the library from the state file (`rows_by`): for
4,000 films each page cost what reading all 4,000 did, and a full read 8 times that, all under
the runtime lock that every Plex request waits on. Each page is now chosen by the fields every
row keeps at hand (`HotRow`: type, deletion, key) and only its own 500 rows are read.

The library is pushed through the feed with a state file and the server restarted with a 1 MB row
cache, so its rows are on disk (as `test_perf_sort_media.py`'s, whose films these are). The
yardstick is a page of Plex Web's grid sorted by `addedAt`, a hot field, of 500 films: a page of
the library read must cost no more than 3 of it, and a full read must list every film once.

    python3 tests/test_perf_library_read.py      # REX_PERF_SORT_MOVIES=40000 for the VPS's size
"""
import json
import os
import random
import shutil
import sys
import tempfile
import time

from test_perf_sort_media import HEADERS, MOVIES, call, check, grid, item, keys, results, start, stop


def page(port, after=None):
    path = "/rex/feed/test/library?section=1" + ("&after=%s" % after if after else "")
    status, body, took = call(port, "GET", path)
    assert status == 200, (status, body[:200])
    return json.loads(body), took


def main():
    directory = tempfile.mkdtemp(prefix="rex-perf-library-")
    catalog, state = os.path.join(directory, "catalog.json"), os.path.join(directory, "rex.db")
    rng = random.Random(916)
    try:
        process, port = start(catalog, state)
        try:
            check("the source registers", call(port, "PUT", "/rex/sources/test", {"url": "http://127.0.0.1:9"})[0] == 200)
            for first in range(0, MOVIES, 500):
                call(port, "POST", "/rex/feed/test/items", {"items": [item(rng, n) for n in range(first, min(first + 500, MOVIES))]})
        finally:
            stop(process)
        process, port = start(catalog, state)
        try:
            unit = sorted(keys(port, grid("addedAt:desc", 0, 500))[1] for _ in range(3))[1]
            print("unit (a 500-film grid page sorted by addedAt): %.3fs" % unit, flush=True)
            seen, after, pages, slowest, began = [], None, 0, 0.0, time.time()
            while True:
                answer, took = page(port, after)
                pages += 1
                slowest = max(slowest, took)
                seen += [entry["ratingKey"] for entry in answer["items"]]
                after = answer.get("next")
                if not after:
                    break
            total = time.time() - began
            print("%d pages in %.2fs, the slowest %.3fs" % (pages, total, slowest), flush=True)
            check("a full read lists every film once, in key order (%d)" % len(seen),
                  len(seen) == MOVIES and len(set(seen)) == MOVIES and seen == sorted(seen, key=int), len(seen))
            check("its slowest page costs at most 3 grid pages (%.3fs, the grid %.3fs)" % (slowest, unit),
                  slowest <= max(3 * unit, 0.05), "%.3f > 3 x %.3f" % (slowest, unit))
        finally:
            stop(process)
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    failed = results.count(False)
    print("\n%d/%d passed" % (len(results) - failed, len(results)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
