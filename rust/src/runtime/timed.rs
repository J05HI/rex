//! Timed observations are independent of Plex's row-level intro/credit markers.
//! A player asks for the Part and audio stream it actually opened.
use super::*;
use sha2::{Digest, Sha256};

fn digest(data: &Value) -> String {
    format!("{:x}", Sha256::digest(data.to_string().as_bytes()))
}

fn valid_range(cue: &Value, duration: i64) -> bool {
    cue.as_object().is_some_and(|o| o.len() == 3)
        && matches!(
            cue["category"].as_str(),
            Some(
                "language"
                    | "violence"
                    | "nudity"
                    | "scare"
                    | "loud"
                    | "intro"
                    | "recap"
                    | "credits"
                    | "preview"
                    | "commercial"
                    | "intermission"
                    | "highlight"
                    | "custom"
            )
        )
        && matches!((cue["startMs"].as_i64(), cue["endMs"].as_i64()),
            (Some(a), Some(b)) if a >= 0 && a < b && b <= duration)
}

fn revision(content: &str, ranges: &Value) -> String {
    digest(&json!([content, ranges]))
}

fn answer(status: u16, value: Value) -> Response {
    // Preserve empty arrays and avoid XML conversion for this non-PMS resource.
    let mut response = Response::plain(status, value.to_string().into_bytes());
    response.content_type = "application/json; charset=utf-8".into();
    response
        .headers
        .push(("Cache-Control".into(), "private, no-store".into()));
    response
}

fn refuse(status: u16, message: &str) -> Response {
    answer(status, json!({"error":message}))
}

impl Runtime {
    pub(super) fn timed_segments(
        &mut self,
        req: &Request,
        key: &str,
        part: &str,
        audio: &str,
    ) -> Response {
        if !matches!(req.method.as_str(), "GET" | "HEAD" | "PUT") {
            let mut r = refuse(405, "expected GET, HEAD or PUT");
            r.headers.push(("Allow".into(), "GET, HEAD, PUT".into()));
            return r;
        }
        let write = req.method == "PUT";
        if write && !self.viewer.is_owner() {
            return refuse(403, "owner only");
        }
        let missing = || refuse(404, "not found");
        let Some(row) = self.catalog.get(key) else {
            return missing();
        };
        if !self.visible(row)
            || self.deleted.contains(key)
            || row.get("deletedAt").is_some()
            || !matches!(row["type"].as_str(), Some("movie" | "episode"))
        {
            return missing();
        }
        let mut parts = row["Media"]
            .as_array()
            .into_iter()
            .flatten()
            .enumerate()
            .flat_map(|(i, m)| {
                m["Part"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .enumerate()
                    .map(move |(j, p)| (i, j, m, p))
            })
            .filter(|(_, _, _, p)| p.get("id").map(string_value).as_deref() == Some(part));
        let Some((i, j, m, p)) = parts.next() else {
            return missing();
        };
        if parts.next().is_some() {
            return refuse(422, "ambiguous part");
        }
        let streams = crate::catalog::part_streams(p);
        let mut tracks = streams
            .iter()
            .filter(|s| s["streamType"] == 2)
            .enumerate()
            .filter(|(_, s)| s.get("id").map(string_value).as_deref() == Some(audio));
        let Some((ordinal, track)) = tracks.next() else {
            return missing();
        };
        if tracks.next().is_some() {
            return refuse(422, "ambiguous audio stream");
        }
        // Never use the full movie's duration for a split file.
        let duration = p["duration"]
            .as_i64()
            .or_else(|| {
                if m["Part"].as_array()?.len() == 1 {
                    m["duration"].as_i64()
                } else {
                    None
                }
            })
            .unwrap_or(0);
        if duration <= 0 {
            return refuse(422, "missing part duration");
        }
        let source = |name: &str| {
            m.get(name)
                .or_else(|| if i == 0 { row.get(name) } else { None })
        };
        let content = digest(&json!([
            key,
            source("_source"),
            source("_sid"),
            source("_hash"),
            m["id"],
            part,
            p["file"],
            p["size"],
            p["hash"],
            p["mtime"],
            duration,
            audio,
            ordinal,
            track["index"],
            track["codec"],
            track["languageCode"],
            track["channels"]
        ]));
        let stored = &p["_timed"][audio];
        let mut ranges = if stored["content"] == content {
            stored["ranges"].clone()
        } else {
            json!([])
        };
        let mut version = revision(&content, &ranges);
        let mut reply = json!({"ratingKey":key,"partId":part,"audioStreamId":audio,
            "audioIndex":track["index"],"audioOrdinal":ordinal,"durationMs":duration,"contentId":content});
        if write {
            if req.body.len() > 262144 {
                return refuse(413, "edit list too large");
            }
            let Ok(mut body) = serde_json::from_slice::<Value>(&req.body) else {
                return refuse(400, "expected JSON");
            };
            if !body.as_object().is_some_and(|o| o.len() == 2)
                || !body["revision"].is_string()
                || !body["ranges"]
                    .as_array()
                    .is_some_and(|a| a.len() <= 2048 && a.iter().all(|v| valid_range(v, duration)))
            {
                return refuse(400, "expected revision and valid ranges");
            }
            if body["revision"] != version {
                return refuse(409, "version or edits changed");
            }
            ranges = body["ranges"].take();
            version = revision(&content, &ranges);
            let Some(row) = self.catalog.get_mut(key) else {
                return missing();
            };
            let target = &mut row["Media"][i]["Part"][j];
            if ranges.as_array().is_some_and(Vec::is_empty) {
                if let Some(map) = target.get_mut("_timed").and_then(Value::as_object_mut) {
                    map.remove(audio);
                    if map.is_empty() {
                        target.as_object_mut().unwrap().remove("_timed");
                    }
                }
            } else {
                target["_timed"][audio] = json!({"content":content,"ranges":ranges});
            }
            self.dirty = true;
            self.save_if_dirty();
        }
        reply["revision"] = json!(version);
        reply["ranges"] = ranges;
        answer(200, reply)
    }
}
