#!/usr/bin/env python3
"""A channel played from the library (docs/feed-api.md, "Channels from the library"), tuned and
watched as Plex Web does, its live stream read across two programme changes.

A source pushes three films unlike each other -- HEVC 1920x800 with 5.1 AC3, H.264 640x480 with
mono AAC, MPEG-4 1280x720 with no sound -- and a channel whose guide names them back to back,
the second in a slot a second longer than it. Tuned mid-way through the first, rex's conversion
must be one live stream: segments numbered on with none missing, each one 1280x720 H.264 with
stereo AAC whatever file it came from, their clock running on across each change, and the
programmes in the guide's order -- the wide film letterboxed, the 4:3 one pillarboxed, the silent
one silent. On a rex without scheduled channels the channel is never made (its item, with no
probe, is held), so there is nothing to tune.

    python3 tests/test_livetv_schedule.py      # needs ffmpeg with libx265 (REX_TRANSCODER, else PATH's); ~1 min
"""
import functools
import re
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_command import server_command, test_ffmpeg  # noqa: E402
from startup_wait import poll_until  # noqa: E402
from test_ports import free_port  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FFMPEG = test_ffmpeg()
FFPROBE = None
if FFMPEG:
    FFPROBE = os.path.join(os.path.dirname(FFMPEG), "ffprobe")
    if not os.path.exists(FFPROBE):
        FFPROBE = shutil.which("ffprobe")
CLIENT = "rex-schedule-test"

results = []


def check(label, ok, detail=""):
    results.append((label, bool(ok)))
    print("%s %s%s" % ("PASS" if ok else "FAIL", label, "" if ok else "  -- %s" % detail))
    return ok


class Quiet(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        pass


class Ranged(http.server.SimpleHTTPRequestHandler):
    """Files with Range, as a source serves them: FFmpeg seeks a Matroska or MP4 by its index."""

    def log_message(self, *args):
        pass

    def send_head(self):
        path = self.translate_path(self.path)
        if not os.path.isfile(path):
            self.send_error(404)
            return None
        size = os.path.getsize(path)
        handle = open(path, "rb")
        wanted = self.headers.get("Range", "")
        if wanted.startswith("bytes="):
            first, _, last = wanted[6:].partition("-")
            first = int(first or 0)
            last = min(int(last) if last else size - 1, size - 1)
            if first >= size:
                handle.close()
                self.send_error(416)
                return None
            handle.seek(first)
            self.send_response(206)
            self.send_header("Content-Range", "bytes %d-%d/%d" % (first, last, size))
            self.send_header("Content-Length", str(last - first + 1))
            self.remaining = last - first + 1
        else:
            self.send_response(200)
            self.send_header("Content-Length", str(size))
            self.remaining = size
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", "application/octet-stream")
        self.end_headers()
        return handle

    def copyfile(self, source, outputfile):
        left = self.remaining
        while left > 0:
            chunk = source.read(min(65536, left))
            if not chunk:
                break
            outputfile.write(chunk)
            left -= len(chunk)


# The three films: (file, FFmpeg's inputs and encoders, seconds).
FILMS = [
    ("wide.mkv", ["-f", "lavfi", "-i", "testsrc2=s=1920x800:r=24", "-f", "lavfi", "-i", "sine=f=440:r=48000",
                  "-ac", "6", "-c:v", "libx265", "-preset", "ultrafast", "-c:a", "ac3"], 13),
    ("square.mp4", ["-f", "lavfi", "-i", "testsrc=s=640x480:r=30000/1001", "-f", "lavfi", "-i", "sine=f=880:r=44100",
                    "-ac", "1", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac"], 9),
    ("silent.avi", ["-f", "lavfi", "-i", "smptebars=s=1280x720:r=25", "-c:v", "mpeg4"], 7),
]


def call(port, method, path, body=None, query=(), headers=(), timeout=60):
    url = "http://127.0.0.1:%d%s" % (port, path)
    if query:
        url += "?" + urllib.parse.urlencode(list(query))
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers=dict(headers))
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except OSError as error:
        return 0, str(error).encode()


def probe(path):
    out = subprocess.run([FFPROBE, "-v", "error", "-show_format", "-show_streams", "-of", "json", path], capture_output=True, text=True)
    return json.loads(out.stdout)


def segment_facts(path, picture_only=False):
    """A segment's picture and sound: size, codecs, first video time, and what it shows."""
    streams = probe(path).get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    times = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time", "-of", "csv=p=0", path],
                           capture_output=True, text=True).stdout.split()
    # jellyfin-ffmpeg's ffprobe ends each csv line with a comma (`10.021333,`), Homebrew's does not.
    times = sorted(float(t.split(",")[0]) for t in times if t.split(",")[0].strip())
    # One frame's luma along the middle row's left edge and the middle column's top: black bars
    # are pillarboxing and letterboxing.
    raw = subprocess.run([FFMPEG, "-v", "error", "-i", path, "-frames:v", "1", "-vf", "format=gray", "-f", "rawvideo", "-"],
                         capture_output=True).stdout
    width, height = video.get("width", 0), video.get("height", 0)
    edge = lambda x, y: raw[y * width + x] if width and len(raw) >= width * height else 0
    left = max(edge(x, height // 2) for x in range(0, 40)) if width else 0
    top = max(edge(width // 2 + dx, y) for y in range(0, 20) for dx in (-200, 0, 200)) if width else 0
    volume = subprocess.run([FFMPEG, "-v", "info", "-i", path, "-vn", "-af", "volumedetect", "-f", "null", "-"],
                            capture_output=True, text=True).stderr
    mean = next((float(line.split(":")[1].split()[0]) for line in volume.splitlines() if "mean_volume" in line), -999.0)
    middle = raw[(height // 2) * width + width // 2] if width and len(raw) >= width * height else 0
    if picture_only:
        # A DASH representation of the picture alone: what it shows, nothing of its sound.
        kind = "slate" if middle < 30 else "pillarbox" if left < 30 else "letterbox" if top < 30 else "full"
    else:
        kind = ("slate" if middle < 30 else "silent") if mean < -80 else "pillarbox" if left < 30 else "letterbox" if top < 30 else "full"
    return {"width": width, "height": height, "video": video.get("codec_name"), "audio": audio.get("codec_name"),
            "channels": audio.get("channels"), "first": times[0] if times else None, "last": times[-1] if times else None, "kind": kind}


def main():
    if not FFMPEG or not FFPROBE:
        print("SKIP: no ffmpeg (set REX_TRANSCODER)")
        return 0
    scratch = tempfile.mkdtemp(prefix="rex-schedule-test-")
    files = os.path.join(scratch, "source", "films")
    os.makedirs(files)
    for name, args, seconds in FILMS:
        subprocess.run([FFMPEG, "-v", "error", *args, "-t", str(seconds), os.path.join(files, name)], check=True)
    source_port = free_port()
    httpd = Quiet(("127.0.0.1", source_port), functools.partial(Ranged, directory=os.path.join(scratch, "source")))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = free_port()
    catalog = os.path.join(scratch, "catalog.json")
    json.dump({"machineIdentifier": "0000000000000000000000000000000000000018", "friendlyName": "rex-schedule",
               "sections": [{"key": "1", "type": "movie", "title": "Movies", "uuid": "0" * 39 + "1"}], "items": []}, open(catalog, "w"))
    env = dict(os.environ, REX_TRANSCODER=FFMPEG, REX_TRANSCODE_HW="none", REX_TRANSCODE_DIR=os.path.join(scratch, "segments"),
               REX_PLEXTV_URL="http://127.0.0.1:%d" % free_port())
    env.pop("REX_LIVETV_NOW", None)
    log = open(os.path.join(scratch, "rex.log"), "w")
    process = subprocess.Popen(server_command("--port", port, "--catalog", catalog, "--assert-claimed", root=ROOT),
                               cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    session = None
    try:
        if not poll_until(lambda: call(port, "GET", "/identity", timeout=2)[0] == 200, 40):
            raise RuntimeError("rex did not start: %s" % log.name)
        call(port, "PUT", "/rex/sources/films", {"url": "http://127.0.0.1:%d" % source_port})
        items = [{"id": name, "path": "films/" + name, "display": {"title": name.split(".")[0].title()},
                  "media_info": probe(os.path.join(files, name))} for name, _, _ in FILMS]
        # A fourth film whose file its source no longer has: a 404 to the run that reads it.
        items.append(dict(items[0], id="gone.mkv", path="films/gone.mkv", display={"title": "Gone"}))
        status, body = call(port, "POST", "/rex/feed/films/items", {"items": items})
        check("the three films are pushed", status == 200, body[:200])
        _, body = call(port, "GET", "/rex/feed/films/items", headers=[("Accept", "application/json")])
        keys = {row["id"]: str(row["ratingKey"]) for row in json.loads(body).get("items", json.loads(body) if isinstance(json.loads(body), list) else [])}
        if not check("each film has a ratingKey", all(name in keys for name, _, _ in FILMS) and "gone.mkv" in keys, body[:300]):
            return 1
        # The guide, from 4 s ago: wide 13 s; square in a 12 s slot, 9.009 s of film then black to
        # its end, which is one run of one segment whichever second the clock starts on; silent
        # 7 s; the gone film 8 s; over and over for an hour.
        now = int(time.time())
        guide, at = [], now - 4
        while at < now + 3600:
            for name, slot in (("wide.mkv", 13), ("square.mp4", 12), ("silent.avi", 7), ("gone.mkv", 8)):
                guide.append({"start": at, "end": at + slot, "title": name.split(".")[0].title(), "type": "movie",
                              "categories": ["Movie"], "item": keys[name]})
                at += slot
        channel = {"id": "channels/5.m3u8", "path": "channels/5.m3u8", "display": {"title": "Rex Mix"},
                   "channel": {"number": "5", "title": "Rex Mix", "guide": guide}}
        status, body = call(port, "POST", "/rex/feed/films/items", {"items": [channel]})
        answer = json.loads(body) if status == 200 else {}
        check("the scheduled channel is taken, not held for a probe", status == 200 and not answer.get("held") and not answer.get("rejected"), body[:300])
        headers = [("Accept", "application/json"), ("X-Plex-Client-Identifier", CLIENT), ("X-Plex-Platform", "Chrome"),
                   ("X-Plex-Product", "Plex Web"), ("X-Plex-Device", "OSX")]
        status, body = call(port, "GET", "/livetv/dvrs", headers=headers)
        check("Live TV has a DVR once the channel is pushed", status == 200 and b'"5"' in body, body[:200])
        status, body = call(port, "POST", "/livetv/dvrs/2/channels/5/tune", headers=headers)
        tuned = json.loads(body) if status == 200 else {}
        metadata = tuned.get("MediaContainer", {}).get("MediaSubscription", [{}])[0].get("MediaGrabOperation", [{}])[0].get("Metadata", {})
        uuid = metadata.get("key", "").rsplit("/", 1)[-1]
        if not check("the channel tunes, on the guide's programme (%s)" % metadata.get("title"), status == 200 and uuid and metadata.get("title") == "Wide", body[:300]):
            return 1
        session = "schedule-%d" % now
        query = [("hasMDE", "1"), ("path", "/livetv/sessions/" + uuid), ("mediaIndex", "0"), ("partIndex", "0"), ("protocol", "hls"),
                 ("fastSeek", "1"), ("directPlay", "0"), ("directStream", "1"), ("directStreamAudio", "1"), ("subtitles", "burn"),
                 ("location", "lan"), ("offset", "-1"), ("session", session), ("X-Plex-Session-Identifier", session)]
        status, body = call(port, "GET", "/video/:/transcode/universal/decision", query=query, headers=headers)
        decision = json.loads(body).get("MediaContainer", {}) if status == 200 else {}
        media = (decision.get("Metadata") or decision.get("Video") or [{}])[0].get("Media", [{}])[0]
        streams = media.get("Part", [{}])[0].get("Stream", [])
        check("the decision converts the channel (video %s, audio %s)" % tuple(s.get("decision") for s in streams[:2]),
              status == 200 and media.get("origin") == "livetv" and all(s.get("decision") == "transcode" for s in streams if s.get("streamType") in (1, 2)),
              body[:400])
        status, body = call(port, "GET", "/video/:/transcode/universal/start.m3u8", query=query, headers=headers)
        check("start.m3u8 answers", status == 200, body[:200])
        base = "/video/:/transcode/universal/session/%s/base/" % session
        # Read the live playlist for 36 s: past the change to the square film (~9 s in) and to
        # the silent one (~19 s in), fetching every segment as it is listed.
        fetched, sequence, deadline = {}, [], time.time() + 48
        while time.time() < deadline:
            status, body = call(port, "GET", base + "index.m3u8", headers=headers)
            if status == 200:
                lines = body.decode().splitlines()
                first = next((int(line.split(":")[1]) for line in lines if line.startswith("#EXT-X-MEDIA-SEQUENCE")), 0)
                names = [line for line in lines if line and not line.startswith("#")]
                # The newest is being written: everything before it is finished.
                for index, name in enumerate(names[:-1]):
                    number = first + index
                    if number not in fetched:
                        status, segment = call(port, "GET", base + name.split("?")[0], headers=headers)
                        if status == 200:
                            path = os.path.join(scratch, "%05d.ts" % number)
                            open(path, "wb").write(segment)
                            fetched[number] = path
                            sequence.append(number)
            time.sleep(1)
        numbers = sorted(fetched)
        check("%d segments listed and read, numbered on with none missing" % len(numbers),
              len(numbers) >= 12 and numbers == list(range(numbers[0], numbers[-1] + 1)), str(numbers))
        facts = [segment_facts(fetched[number]) for number in numbers]
        odd = [(number, fact) for number, fact in zip(numbers, facts)
               if (fact["width"], fact["height"], fact["video"], fact["audio"], fact["channels"]) != (1280, 720, "h264", "aac", 2)]
        check("every segment is 1280x720 H.264 with stereo AAC, whatever its film", not odd, str(odd[:3]))
        jumps = [(numbers[i], facts[i]["last"], facts[i + 1]["first"]) for i in range(len(facts) - 1)
                 if facts[i]["last"] is None or facts[i + 1]["first"] is None or not (0 < facts[i + 1]["first"] - facts[i]["last"] < 0.2)]
        check("the picture's clock runs on from segment to segment, across each change", not jumps, str(jumps[:4]))
        kinds = [fact["kind"] for fact in facts]
        runs = [kind for index, kind in enumerate(kinds) if index == 0 or kinds[index - 1] != kind]
        check("the programmes air in the guide's order: %s" % " -> ".join(runs),
              runs[:6] == ["letterbox", "pillarbox", "slate", "silent", "slate", "letterbox"], str(kinds))
        # Its first airing: from the boundary after the wide film's end (1 s into it) to the boundary
        # after its own (8.009 s on), so 5 segments; then the rest of its 14 s slot is a black,
        # silent slate (the 2 segments to the boundary at or after the silent film's start).
        start = kinds.index("pillarbox") if "pillarbox" in kinds else len(kinds)
        square = len(list(__import__("itertools").takewhile(lambda kind: kind == "pillarbox", kinds[start:])))
        check("the square film fills its slot to the boundary after it: %d segments" % square, square == 5, str(kinds))
        slate = len(list(__import__("itertools").takewhile(lambda kind: kind == "slate", kinds[start + square:])))
        check("then one segment of black and silence, a run of one segment, to the next programme: %d" % slate, slate == 1, str(kinds))
        # The gone film: its run fails at the source, and its time is black, then the wide film again.
        gone = [index for index in range(1, len(runs)) if runs[index - 1] == "silent" and runs[index] == "slate"]
        check("a film its source no longer has is black for its time, and the channel goes on", bool(gone) and "letterbox" in runs[gone[0]:], str(kinds))
        # Plex Web's DASH: the same channel tuned again, each segment asked by number as Shaka asks
        # it, across the change from the wide film to the square one: none missing, every one whole.
        dash = "schedule-dash-%d" % now
        status, body = call(port, "POST", "/livetv/dvrs/2/channels/5/tune", headers=headers)
        dash_uuid = (json.loads(body).get("MediaContainer", {}).get("MediaSubscription", [{}])[0].get("MediaGrabOperation", [{}])[0]
                     .get("Metadata", {}).get("key", "").rsplit("/", 1)[-1]) if status == 200 else ""
        dash_query = [(name, value.replace(uuid, dash_uuid).replace(session, dash)) for name, value in query if name != "protocol"] + [("protocol", "dash")]
        call(port, "GET", "/video/:/transcode/universal/decision", query=dash_query, headers=headers)
        status, mpd = call(port, "GET", "/video/:/transcode/universal/start.mpd", query=dash_query, headers=headers)
        # Its clock is rex's, said in the MPD: Shaka in a Chrome 2.4 s behind the server otherwise
        # asked for segment 1 of a session starting at 2, and played nothing (2026-12-15).
        timing = re.search(rb'<UTCTiming schemeIdUri="urn:mpeg:dash:utc:direct:2014" value="(\d{4})-(\d\d)-(\d\d)T(\d\d):(\d\d):(\d\d)Z"/>', mpd or b"")
        said = __import__("calendar").timegm(tuple(int(part) for part in timing.groups()) + (0, 0, 0)) if timing else 0
        check("the live MPD says rex's time (UTCTiming), within 5 s of now", timing and abs(said - time.time()) < 5, mpd[-300:])
        # A live DASH session's first segment is 2 (`LIVE_DASH_FIRST`), where its clock starts.
        first = 2
        chunks = []
        for index in range(first, first + 20):
            got, body = call(port, "GET", "/video/:/transcode/universal/session/%s/0/%d.m4s" % (dash, index), headers=headers, timeout=60)
            path = os.path.join(scratch, "dash-%05d.mp4" % index)
            open(path, "wb").write(body if got == 200 else b"")
            chunks.append((index, got, segment_facts(path, picture_only=True) if got == 200 else {}))
        call(port, "GET", "/video/:/transcode/universal/stop", query=[("session", dash)])
        bad = [(index, got) for index, got, facts in chunks if got != 200 or facts.get("width") != 1280 or facts.get("first") is None]
        dash_kinds = [facts.get("kind") for _, _, facts in chunks]
        jumps = [(chunks[i][0], chunks[i][2]["last"], chunks[i + 1][2]["first"]) for i in range(len(chunks) - 1)
                 if not bad and not (0 < chunks[i + 1][2]["first"] - chunks[i][2]["last"] < 0.2)]
        changes = sum(1 for i in range(1, len(dash_kinds)) if dash_kinds[i] != dash_kinds[i - 1])
        check("over DASH, 20 segments in a row by number, each whole, on one clock, across programme changes: %s" % dash_kinds,
              status == 200 and not bad and not jumps and changes >= 2 and "slate" in dash_kinds, "%s %s" % (bad[:4], jumps[:4]))
        # With no FFmpeg the channel could never be watched: it is not offered at all.
        off_port = free_port()
        off_env = dict(env, REX_TRANSCODER="off")
        off = subprocess.Popen(server_command("--port", off_port, "--catalog", catalog, "--assert-claimed", root=ROOT),
                               cwd=ROOT, env=off_env, stdout=log, stderr=subprocess.STDOUT)
        try:
            poll_until(lambda: call(off_port, "GET", "/identity", timeout=2)[0] == 200, 40)
            call(off_port, "PUT", "/rex/sources/films", {"url": "http://127.0.0.1:%d" % source_port})
            call(off_port, "POST", "/rex/feed/films/items", {"items": items})
            _, body = call(off_port, "GET", "/rex/feed/films/items", headers=[("Accept", "application/json")])
            off_keys = {row["id"]: str(row["ratingKey"]) for row in json.loads(body).get("items", [])}
            for programme in channel["channel"]["guide"]:
                programme["item"] = off_keys[[name for name, key in keys.items() if key == programme["item"]][0]]
            call(off_port, "POST", "/rex/feed/films/items", {"items": [channel]})
            status, body = call(off_port, "GET", "/livetv/dvrs", headers=headers)
            tune, _ = call(off_port, "POST", "/livetv/dvrs/2/channels/5/tune", headers=headers)
            check("with no FFmpeg the channel is not offered (no DVR, no tune)", status == 200 and json.loads(body)["MediaContainer"]["size"] == 0
                  and tune == 404, (status, body[:200], tune))
        finally:
            off.kill()
            off.wait()
    finally:
        if session:
            call(port, "GET", "/video/:/transcode/universal/stop", query=[("session", session)])
        process.kill()
        process.wait()
        httpd.shutdown()
        if os.environ.get("REX_KEEP_TMP"):
            print("scratch kept: %s" % scratch)
        else:
            shutil.rmtree(scratch, ignore_errors=True)
    failed = [label for label, ok in results if not ok]
    print("\n%d/%d passed" % (len(results) - len(failed), len(results)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
