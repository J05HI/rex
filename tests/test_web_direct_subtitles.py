"""Replay the captured direct-play subtitle request and the PMS session permission check."""

import http.client
import json
from pathlib import Path
import tempfile
from urllib.parse import urlencode

import test_unclaimed_gate as lab
from test_ports import free_port


def main():
    reference = json.loads((Path(__file__).parent / "fixtures/subtitles/plex_web_direct.json").read_text())
    port = free_port()
    catalog = json.loads(Path(lab.CATALOG).read_text())
    row = next(r for r in catalog["items"] if str(r["ratingKey"]) == "1007")
    streams = row["Media"][0]["Part"][0]["Stream"]
    streams.append({"id": 900003, "streamType": 3, "selected": True, "key": "/library/streams/900003",
                    "codec": "srt", "languageCode": "eng", "_content": reference["srt"]})
    query = dict(reference["query"], path="/library/metadata/1007")

    def get(path, params):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
        try:
            conn.request("GET", path + "?" + urlencode(params))
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    start = "/subtitles/:/transcode/universal/start"
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "library.json"
        path.write_text(json.dumps(catalog))
        old = lab.CATALOG
        lab.CATALOG = str(path)
        try:
            proc, log = lab.start(port, "--assert-claimed", "--no-state")
        finally:
            lab.CATALOG = old
        try:
            assert get(start, query)[0] == 400
            decision = "/video/:/transcode/universal/decision"
            status, _, body = get(decision, dict(query, protocol="dash"))
            assert status == 200 and b"sidecar-subs" in body, (status, body[:300])
            assert get(start, {**query, "X-Plex-Session-Identifier": "other"})[0] == 400
            for offset in ("0", "7"):
                status, headers, body = get(start, dict(query, offset=offset))
                assert status == 200, (status, body[:150])
                for name, value in reference["headers"].items():
                    assert headers[name] == value, (name, headers[name])
                assert body.decode().replace("\r\n", "\n") == reference["ass"], body[:300]
            print("PASS Plex Web direct play sends the selected ASS cues on start and seek")
        finally:
            lab.stop(proc)
            log.close()


if __name__ == "__main__":
    main()
