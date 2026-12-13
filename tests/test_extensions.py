#!/usr/bin/env python3
"""The extension API's grants and playback journal, black-box (docs/extension-api.md).

Who gets in (a grant's bearer token, read from the operator's 0600 file on every request, so a
removed grant is out at once), what each grant sees (its sections and viewers only), and the
journal itself: the actions a played film's reports become, the terminal position of its stop,
explicit watched/unwatched, cursors (tail, bootstrap, 410 ahead), and the same ids and a cursor
still rising after a restart on the same state.

    python3 tests/test_extensions.py
"""
import hashlib
import http.client
import json
import os
import socket
import sys
import tempfile
import time

from test_unclaimed_gate import CATALOG, check, results, start, stop
from test_ports import free_port

TOKEN = "extension-token-STUB"
MOVIE = "1007"  # Tears of Steel, section 1
MOVIE_FILE = "/rex/1/Tears of Steel.webm"


def episode_key():
    """A playable row of the show library (section 2), which the test grant does not name."""
    with open(CATALOG) as handle:
        catalog = json.load(handle)
    for item in catalog["items"]:
        if item.get("type") == "episode" and str(item.get("librarySectionID")) == "2":
            return str(item["ratingKey"])
    raise SystemExit("catalog_ui.json has no episode")


def call(port, method, path, authorization=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    sent = dict(headers or {})
    if authorization:
        sent["Authorization"] = authorization
    try:
        conn.request(method, path, headers=sent)
        response = conn.getresponse()
        body = response.read()
        try:
            return response.status, json.loads(body) if body else None
        except ValueError:
            return response.status, body.decode(errors="replace")
    finally:
        conn.close()


def write_grants(path, grants, mode=0o600):
    with open(path, "w") as handle:
        json.dump(grants, handle)
    os.chmod(path, mode)


def grant(token=TOKEN, sections=("1",), viewers=("1",), permissions=("events",)):
    return {"tokenSha256": hashlib.sha256(token.encode()).hexdigest(), "sections": list(sections),
            "viewers": list(viewers), "permissions": list(permissions)}


def client(session):
    return {"X-Plex-Client-Identifier": "ext-client", "X-Plex-Product": "Plex Web",
            "X-Plex-Platform": "Chrome", "X-Plex-Device-Name": "ext-client",
            "X-Plex-Session-Identifier": session, "Accept": "application/json"}


def beat(port, key, state, at, session="sess-1", duration=734167):
    return call(port, "GET", "/:/timeline?ratingKey=%s&key=%%2Flibrary%%2Fmetadata%%2F%s&state=%s&time=%d&duration=%d"
                % (key, key, state, at, duration), headers=client(session))[0]


def events(port, after=None, token=TOKEN):
    path = "/rex/extensions/events" + ("" if after is None else "?after=%s" % after)
    return call(port, "GET", path, "Bearer " + token)


def serve(grants_path, state, *extra):
    os.environ.pop("REX_EXTENSION_GRANTS", None)
    if grants_path:
        os.environ["REX_EXTENSION_GRANTS"] = grants_path
    port = free_port()
    args = ["--assert-claimed"] + (["--state", state] if state else []) + list(extra)
    proc, _ = start(port, *args)
    return port, proc


def main():
    folder = tempfile.mkdtemp(prefix="rex-ext-")
    grants_path = os.path.join(folder, "grants.json")
    state = os.path.join(folder, "rex.db")
    episode = episode_key()
    write_grants(grants_path, {"scanner": grant()})

    port, proc = serve(grants_path, state)
    try:
        for label, authorization in (("no token", None), ("a wrong one", "Bearer nope"),
                                     ("it as Basic", "Basic " + TOKEN), ("its hash", "Bearer " + grant()["tokenSha256"])):
            got = call(port, "GET", "/rex/extensions/events", authorization)[0]
            check("events with %s is a 401" % label, got == 401, got)
        check("the owner's own access is no grant (no Bearer, a Plex token)",
              call(port, "GET", "/rex/extensions/events?X-Plex-Token=owner")[0] == 401)
        with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
            sock.sendall(("HEAD /rex/extensions/events HTTP/1.1\r\nHost: localhost\r\n"
                          "Authorization: Bearer " + TOKEN + "\r\nConnection: close\r\n\r\n").encode())
            with sock.makefile("rb") as stream:
                head, _, extra = stream.read().partition(b"\r\n\r\n")
            check("HEAD never appends event JSON", head.startswith(b"HTTP/1.1 200") and not extra, extra)
        status, body = events(port)
        check("no cursor is the tail: nothing yet", status == 200 and body == {"next": 0, "events": []}, (status, body))
        check("after=0 on an empty journal is empty", events(port, 0) == (200, {"next": 0, "events": []}), events(port, 0))
        check("a cursor ahead of the journal is a 410", events(port, 5)[0] == 410, events(port, 5))
        check("a cursor that is no number is a 400", events(port, "x")[0] == 400)

        check("a rejected report (no state) is answered as before", beat(port, MOVIE, "", 0) == 400)
        check("buffering first says nothing", beat(port, MOVIE, "buffering", 0) == 200)
        check("start", beat(port, MOVIE, "playing", 0) == 200)
        check("pause", beat(port, MOVIE, "paused", 5000) == 200)
        check("paused again says nothing new", beat(port, MOVIE, "paused", 5000) == 200)
        check("resume", beat(port, MOVIE, "playing", 5000) == 200)
        check("seek", beat(port, MOVIE, "playing", 300000) == 200)
        check("stop", beat(port, MOVIE, "stopped", 301234) == 200)
        check("a duplicate stop has no second delivery", beat(port, MOVIE, "stopped", 301234) == 200)
        check("another library's play", beat(port, episode, "playing", 0, session="sess-2") == 200)
        check("watched", call(port, "PUT", "/:/scrobble?key=%s&identifier=com.plexapp.plugins.library" % MOVIE,
                              headers=client("sess-1"))[0] == 200)
        check("unwatched", call(port, "PUT", "/:/unscrobble?key=%s&identifier=com.plexapp.plugins.library" % MOVIE,
                                headers=client("sess-1"))[0] == 200)

        status, body = events(port, 0)
        got = body.get("events", []) if isinstance(body, dict) else []
        actions = [event["action"] for event in got]
        check("the film's reports become its actions, in order",
              actions == ["start", "pause", "resume", "seek", "stop", "watched", "unwatched"], (status, actions))
        cursors = [event["cursor"] for event in got]
        check("cursors rise and next is past every event scanned",
              bool(got) and cursors == sorted(set(cursors)) and body["next"] >= cursors[-1], body)
        check("the other library's start is not this grant's", all(event["ratingKey"] == MOVIE for event in got), got)
        stop_event = next((event for event in got if event["action"] == "stop"), {})
        check("the stop carries its own position", stop_event.get("positionMs") == 301234, stop_event)
        check("events name the viewer, section, session and file as strings",
              all(event["viewer"] == "1" and event["section"] == "1" and len(event["session"]) == 24 and event["session"] == got[0]["session"]
                  and event["file"] == MOVIE_FILE and isinstance(event["id"], str)
                  and event["durationMs"] == 734167 for event in got), got)
        check("watched is at the end, unwatched at 0",
              [event["positionMs"] for event in got[-2:]] == [734167, 0], got[-2:])
        last = body["next"]
        ids = [event["id"] for event in got]
        check("after the last cursor nothing is due", events(port, last) == (200, {"next": last, "events": []}))
        check("no cursor is the tail, past what this grant may see",
              events(port)[1]["next"] >= last, events(port))

        write_grants(grants_path, {"scanner": grant(sections=("1", "2"))})
        status, body = events(port, 0)
        check("a widened grant is read at once: the episode is seen",
              any(event["ratingKey"] == episode for event in body["events"]), body)
        write_grants(grants_path, {"scanner": grant(permissions=("media",))})
        check("a grant without events is a 403", events(port, 0)[0] == 403)
        write_grants(grants_path, {"scanner": grant()})
        check("a grant without media may not read a Part",
              call(port, "GET", "/rex/extensions/media/%s/1" % MOVIE, "Bearer " + TOKEN)[0] == 403)
        check("nor without markers write its markers",
              call(port, "PUT", "/rex/extensions/media/%s/1/markers" % MOVIE, "Bearer " + TOKEN)[0] == 403)
        write_grants(grants_path, {"scanner": grant(viewers=("2",))})
        check("a grant for another viewer sees none of the owner's plays", events(port, 0)[1]["events"] == [])
        write_grants(grants_path, {"scanner": grant()}, mode=0o644)
        check("a grants file others can read grants nothing", events(port, 0)[0] == 401)
        write_grants(grants_path, {})
        check("a removed grant is out at once", events(port, 0)[0] == 401)
        write_grants(grants_path, {"scanner": grant()})
    finally:
        stop(proc)

    port, proc = serve(grants_path, state)
    try:
        status, body = events(port, 0)
        check("a restart keeps the journal and its ids",
              status == 200 and [event["id"] for event in body["events"]] == ids, (status, body))
        check("and its cursor", events(port)[1]["next"] >= last)
        before = events(port)[1]["next"]
        beat(port, MOVIE, "playing", 0, session="sess-3")
        status, body = events(port, before)
        check("a new event after the restart takes the next cursor",
              status == 200 and [event["cursor"] for event in body["events"]] == [before + 1], body)
    finally:
        stop(proc)
    check("the journal file is the owner's only", oct(os.stat(state + ".extensions.jsonl").st_mode & 0o777) == "0o600")

    plain = os.path.join(folder, "plain.db")
    port, proc = serve(None, plain)
    try:
        check("unconfigured, the routes are off", call(port, "GET", "/rex/extensions/events", "Bearer " + TOKEN)[0] == 404)
        check("and playback is answered as ever", beat(port, MOVIE, "playing", 0) == 200)
    finally:
        stop(proc)
    check("unconfigured, no journal is written beside its state", not os.path.exists(plain + ".extensions.jsonl"))
    os.environ.pop("REX_EXTENSION_GRANTS", None)
    print("\n%d/%d passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
