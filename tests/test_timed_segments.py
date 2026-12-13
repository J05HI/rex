"""Playback edits on exact Parts and audio streams, through the real account gate."""

import concurrent.futures
import http.server
import json
import tempfile
import threading
from pathlib import Path

import test_accounts as a
import test_feed_versions as versions


def replacement():
    """Re-push both recorded releases and change only one content hash."""
    with tempfile.TemporaryDirectory() as work:
        versions.catalog(work)
        server = versions.Server(work, versions.serve(versions.Bytes().handler()))
        try:
            releases = [versions.item(i) for i in range(2)]
            assert server.feed("POST", "items", {"items": releases})[0] == 200
            key = server.keys()[releases[0]["id"]]
            media = server.row(key)["Media"]
            assert len(media) == 2
            paths = {}
            for version in media:
                part = version["Part"][0]
                audio = next(s for s in part["Stream"] if s["streamType"] == 2)
                path = "/rex/segments/{}/{}/{}".format(key, part["id"], audio["id"])
                status, before = server.request(path)
                assert status == 200, (status, before)
                body = {
                    "revision": before["revision"],
                    "ranges": [{"startMs": 1000, "endMs": 1800, "category": "language"}],
                }
                status, after = server.request(
                    path, "PUT", body, {"Content-Type": "application/json"}
                )
                assert status == 200, (status, after)
                paths[part["file"]] = (path, after)
            assert server.feed("POST", "items", {"items": releases})[0] == 200
            for path, saved in paths.values():
                assert server.request(path) == (200, saved)
            changed, other = (paths[r["file"]] for r in releases)
            releases[0]["hash"] = "b" * 40
            assert server.feed("POST", "items", {"items": releases})[0] == 200
            status, new = server.request(changed[0])
            assert (
                status == 200
                and new["ranges"] == []
                and new["contentId"] != changed[1]["contentId"]
            )
            assert server.request(other[0]) == (200, other[1])
            assert (
                server.request(
                    changed[0],
                    "PUT",
                    {"revision": changed[1]["revision"], "ranges": []},
                    {"Content-Type": "application/json"},
                )[0]
                == 409
            )
            print(
                "recorded duplicate releases: re-push stable, changed hash invalidates only its version"
            )
        finally:
            server.stop()


def main():
    with (
        tempfile.TemporaryDirectory() as work,
        http.server.ThreadingHTTPServer(("127.0.0.1", a.free_port()), a.PlexTv) as stub,
    ):
        a.PlexTv.tokens = a.LIST
        threading.Thread(target=stub.serve_forever, daemon=True).start()
        fixture = json.loads((Path(a.FIXTURES) / a.VARIANTS[0][1]).read_text())["exchanges"]
        catalog = a.catalog(fixture)
        first = catalog["items"][0]["Media"]
        first.extend(a.media("91"))
        first[1]["Part"][0]["Stream"].append(
            dict(first[1]["Part"][0]["Stream"][1], id=9103, index=2, selected=False)
        )
        (Path(work) / "catalog.json").write_text(json.dumps(catalog))
        (Path(work) / "claim_state.json").write_text(
            json.dumps(
                {
                    "machine": a.MACHINE,
                    "token": a.SERVER_TOKEN,
                    "owner": "owner",
                    "email": "owner@example.com",
                    "feature_uuids": [],
                    "account_id": 316687974,
                    "view_state_cursor": None,
                    "access_tokens": [],
                }
            )
        )
        server = a.Server(work, stub.server_port)
        path = "/rex/segments/1/910/9102"

        def request(target=path, token=a.OWNER, body=None, expect=200, method=None):
            code, headers, raw = a.raw(
                server,
                method or ("GET" if body is None else "PUT"),
                target,
                headers={"X-Plex-Token": token, "Content-Type": "application/json"},
                body=None if body is None else json.dumps(body).encode(),
            )
            assert code == expect, (target, code, expect, raw[:200])
            if code == 200 and method != "HEAD":
                assert "no-store" in headers["Cache-Control"]
                return json.loads(raw)

        try:
            original = request()
            assert original["ranges"] == [] and original["durationMs"] == 10031
            assert (
                original["audioIndex"] == 1
                and original["audioOrdinal"] == 0
                and original["partId"] == "910"
            )
            request(method="HEAD")
            request(method="POST", expect=405)
            request(token="invalid", expect=401)
            request("/rex/segments/4/40/402", token=a.SHARED, expect=404)
            for bad in ("1/10/9102", "1/910/9101", "3/910/9102", "1/910/0"):
                request("/rex/segments/" + bad, expect=404)
            cue = {"startMs": 800, "endMs": 1300, "category": "language"}
            payload = {"revision": original["revision"], "ranges": [cue]}
            request(token=a.SHARED, body=payload, expect=403)
            for bad in [
                None,
                {},
                [dict(cue, startMs=-1)],
                [dict(cue, startMs=True)],
                [dict(cue, endMs=10032)],
                [dict(cue, endMs=800)],
                [dict(cue, startMs=0.1)],
                [dict(cue, text="ignored")],
                [dict(cue, category="unknown")],
                [cue] * 2049,
            ]:
                request(body=dict(payload, ranges=bad), expect=400)
            request(body=dict(payload, other=1), expect=400)
            request(body=dict(payload, revision="x" * 262144), expect=413)
            assert request() == original

            # A stale editor must not overwrite another viewer's published cues.
            def race(i):
                return a.raw(
                    server,
                    "PUT",
                    path,
                    headers={"X-Plex-Token": a.OWNER, "Content-Type": "application/json"},
                    body=json.dumps(dict(payload, ranges=[dict(cue, startMs=i)])).encode(),
                )[0]

            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                assert sorted(pool.map(race, range(4))) == [200, 409, 409, 409]
            ranges = [cue, dict(cue, category="scare", endMs=10031)]
            saved = request(body={"revision": request()["revision"], "ranges": ranges})
            assert saved["ranges"] == ranges and saved["revision"] != original["revision"]
            request(body=payload, expect=409)
            assert request(token=a.SHARED) == saved
            assert request("/rex/segments/1/10/102")["ranges"] == []
            assert request("/rex/segments/1/910/9103")["ranges"] == []
            for accept in ("application/json", "application/xml"):
                status, _, text = a.raw(
                    server,
                    "GET",
                    "/library/metadata/1",
                    headers={"X-Plex-Token": a.OWNER, "Accept": accept},
                )
                assert status == 200 and "_timed" not in text and "scare" not in text
            server.stop()
            server = a.Server(work, stub.server_port)
            assert request() == saved
            assert (
                request(body=dict(payload, revision=saved["revision"], ranges=[]))["ranges"] == []
            )
            print(
                "timed segments: accounts, versions, tracks, validation, races, restart, removal passed"
            )
        finally:
            server.stop()
            stub.shutdown()


if __name__ == "__main__":
    main()
    replacement()
