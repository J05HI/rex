//! The extension API's media read and marker write (`docs/extension-media.md`).
//!
//! An extension (an operator's grant, `runtime/extensions.rs`) reads a Part's revision
//! and duration, then replaces the intro/credits set it owns for that Part. The sets are
//! kept on the row beside the person's own `Marker` (never in it) under `FIELD`, one per
//! grant, each stamped with the Part and the revision it was written against. They are
//! projected as rex's other markers are (`project_analysis`, `includeMarkers`), and only
//! while the grant is still active for the row's section and the Part is unchanged: a
//! revoked grant or a replaced file hides a set without anything rewriting the row.
//!
//! Only a film's or episode's primary Part (`/Media/0/Part/0`) of a single-Part Media
//! takes markers, because the row-level `Marker` Plex shows is that Part's timeline; any
//! other Part, or one of several, would draw offsets on the wrong file.
use super::*;
use super::extensions::Grant;
use sha2::{Digest, Sha256};

/// The row's private field holding each grant's set: `{grant id: {part, revision, markers}}`.
pub(super) const FIELD: &str = "_extension_markers";
/// One intro and one credits marker per set, as rex's own analysis produces.
const TYPES: [&str; 2] = ["intro", "credits"];

pub(super) fn handle(runtime: &mut Runtime, request: &Request, path: &str, grant: &Grant) -> Response {
    let Some(rest) = path.strip_prefix("/rex/extensions/media/") else { return refuse(404, "not found") };
    let (key, part, markers) = match rest.split('/').collect::<Vec<_>>().as_slice() {
        [key, part] => (key.to_string(), part.to_string(), false),
        [key, part, "markers"] => (key.to_string(), part.to_string(), true),
        _ => return refuse(404, "not found"),
    };
    if key.is_empty() || part.is_empty() { return refuse(404, "not found") }
    match (markers, request.method.as_str()) {
        (false, "GET") => runtime.extension_media(grant, &key, &part),
        (true, "PUT") => runtime.extension_markers(grant, &key, &part, &request.body),
        (false, _) => allow(refuse(405, "method not allowed"), "GET"),
        (true, _) => allow(refuse(405, "method not allowed"), "PUT"),
    }
}

fn refuse(status: u16, error: &str) -> Response { super::extensions::answer(status, json!({"error": error})) }
fn allow(mut response: Response, methods: &str) -> Response {
    response.headers.push(("Allow".to_string(), methods.to_string()));
    response
}

fn permits(grant: &Grant, permission: &str) -> bool { grant.permissions.iter().any(|p| p == permission) }
fn covers(grant: &Grant, section: &str) -> bool { grant.sections.iter().any(|s| s == section) }

/// What a set is written against. Content fields only: never the source's url or
/// credentials (a rotated password is the same file) nor timestamps a re-push restamps.
fn revision(row: &Value) -> Option<String> {
    let media = row.pointer("/Media/0")?;
    let part = media.pointer("/Part/0")?;
    let parts = media.get("Part").and_then(Value::as_array).map_or(0, Vec::len);
    let document = json!([1, key_of(row), row.get("type"), media.get("id"), media.get("_sid"), media.get("_source"),
        media.get("_path"), media.get("_hash"), part.get("_probe"), media.get("duration"), parts, part.get("id"), part.get("file"),
        part.get("size"), part.get("hash"), part.get("duration")]);
    let digest = format!("{:x}", Sha256::digest(serde_json::to_vec(&document).ok()?));
    Some(digest[..32].to_string())
}

fn duration_ms(row: &Value) -> i64 {
    row.pointer("/Media/0/Part/0/duration").or_else(|| row.pointer("/Media/0/duration")).or_else(|| row.get("duration"))
        .and_then(Value::as_i64).unwrap_or(0)
}

struct Target { section: String, revision: String, duration_ms: i64, source_ref:String, match_revision:String }
fn opaque(value: Value) -> String {
    format!("{:x}", Sha256::digest(value.to_string().as_bytes()))[..32].to_string()
}

impl Runtime {
    /// The Part a request names, refused in this order: unknown or deleted (404), outside
    /// the grant's sections (404, as unknown: a grant learns nothing of other libraries),
    /// then a row or Part that cannot take markers (422).
    fn extension_target(&self, grant: &Grant, key: &str, part: &str) -> Result<Target, Response> {
        let Some(row) = self.catalog.get(key) else { return Err(refuse(404, "not found")) };
        if row.get("deletedAt").is_some() || self.deleted.contains(key) { return Err(refuse(404, "not found")) }
        let section = row.get("librarySectionID").map(string_value).unwrap_or_default();
        if section.is_empty() || !covers(grant, &section) { return Err(refuse(404, "not found")) }
        let found = row.get("Media").and_then(Value::as_array).into_iter().flatten()
            .flat_map(|media| media.get("Part").and_then(Value::as_array).into_iter().flatten())
            .filter(|p| p.get("id").map(string_value).as_deref() == Some(part)).count();
        if found == 0 { return Err(refuse(404, "not found")) }
        if found > 1 { return Err(refuse(422, "ambiguous part")) }
        if !matches!(row.get("type").and_then(Value::as_str), Some("movie" | "episode")) {
            return Err(refuse(422, "not a film or episode"))
        }
        if row.pointer("/Media/0/Part/0/id").map(string_value).as_deref() != Some(part) {
            return Err(refuse(422, "not the primary part"))
        }
        if row.pointer("/Media/0/Part").and_then(Value::as_array).map_or(0, Vec::len) != 1 {
            return Err(refuse(422, "a media of several parts"))
        }
        let Some(revision) = revision(row) else { return Err(refuse(404, "not found")) };
        let media=&row["Media"][0];
        let source_ref=match (media.get("_source"),media.get("_sid")) {
            (Some(source),Some(id))=>opaque(json!([source,id])),
            _=>opaque(json!([key,part])),
        };
        let match_revision=opaque(json!([row.get("guid"),row.get("_ids"),row.get("Guid"),row.get("parentIndex"),row.get("index"),row.get("grandparentRatingKey")]));
        Ok(Target { section, revision, duration_ms: duration_ms(row), source_ref, match_revision })
    }

    pub(super) fn extension_media(&self, grant: &Grant, key: &str, part: &str) -> Response {
        if !permits(grant, "media") { return refuse(403, "the grant lacks the media permission") }
        match self.extension_target(grant, key, part) {
            Ok(target) => super::extensions::answer(200, json!({"ratingKey": key, "part": part, "revision": target.revision,
                "durationMs": target.duration_ms, "section": target.section,"sourceRef":target.source_ref,"matchRevision":target.match_revision})),
            Err(response) => response,
        }
    }

    /// Replaces this grant's set for the Part; `[]` withdraws it. A person's `Marker`,
    /// rex's generated markers and other grants' sets are never touched.
    pub(super) fn extension_markers(&mut self, grant: &Grant, key: &str, part: &str, body: &[u8]) -> Response {
        if !permits(grant, "markers") { return refuse(403, "the grant lacks the markers permission") }
        let target = match self.extension_target(grant, key, part) { Ok(target) => target, Err(response) => return response };
        let (revision, markers) = match parse_markers(body) { Ok(parsed) => parsed, Err(error) => return refuse(400, &error) };
        if revision != target.revision { return refuse(409, "stale revision") }
        if !markers.is_empty() && target.duration_ms <= 0 { return refuse(422, "the part has no known duration") }
        if let Some((kind, _, end)) = markers.iter().find(|(_, _, end)| *end > target.duration_ms) {
            return refuse(400, &format!("{kind}: endMs {end} is past durationMs {}", target.duration_ms))
        }
        let stored: Vec<Value> = markers.iter().map(|(kind, start, end)|
            json!({"type": kind, "startTimeOffset": start, "endTimeOffset": end})).collect();
        let Some(row) = self.catalog.get_mut(key) else { return refuse(404, "not found") };
        let Some(object) = row.as_object_mut() else { return refuse(404, "not found") };
        let mut sets = object.get(FIELD).and_then(Value::as_object).cloned().unwrap_or_default();
        let before = sets.get(&grant.id).cloned();
        if stored.is_empty() {
            sets.remove(&grant.id);
        } else {
            sets.insert(grant.id.clone(), json!({"part": part, "revision": target.revision, "generation":grant.generation,"markers": stored}));
        }
        if before.as_ref() != sets.get(&grant.id) {
            if sets.is_empty() { object.remove(FIELD); } else { object.insert(FIELD.to_string(), Value::Object(sets)); }
            self.dirty = true;
        }
        super::extensions::answer(200, json!({"ratingKey": key, "part": part, "revision": target.revision,
            "durationMs": target.duration_ms, "section": target.section, "markers": markers.iter().map(|(kind, start, end)|
                json!({"type": kind, "startMs": start, "endMs": end})).collect::<Vec<_>>()}))
    }
}

/// `{"revision": "...", "markers": [{"type", "startMs", "endMs"}]}`, nothing else: an
/// unknown field is refused rather than ignored, so a newer extension's field is never
/// silently dropped. At most one marker of each type, none overlapping, sorted by start.
fn parse_markers(body: &[u8]) -> Result<(String, Vec<(String, i64, i64)>), String> {
    let value: Value = serde_json::from_slice(body).map_err(|_| "the body is not JSON".to_string())?;
    let object = value.as_object().ok_or("the body is not an object")?;
    if let Some(field) = object.keys().find(|k| !matches!(k.as_str(), "revision" | "markers")) {
        return Err(format!("unknown field {field}"))
    }
    let revision = object.get("revision").and_then(Value::as_str).filter(|r| !r.is_empty())
        .ok_or("revision must be a non-empty string")?.to_string();
    let entries = object.get("markers").and_then(Value::as_array).ok_or("markers must be an array")?;
    if entries.len() > TYPES.len() { return Err(format!("at most {} markers", TYPES.len())) }
    let mut markers = Vec::with_capacity(entries.len());
    for entry in entries {
        let marker = entry.as_object().ok_or("a marker is not an object")?;
        if let Some(field) = marker.keys().find(|k| !matches!(k.as_str(), "type" | "startMs" | "endMs")) {
            return Err(format!("unknown marker field {field}"))
        }
        let kind = marker.get("type").and_then(Value::as_str).filter(|t| TYPES.contains(t))
            .ok_or("type must be intro or credits")?;
        // Integers only: 1.5 or 3e3 is not a millisecond boundary rex stores.
        let int = |name: &str| marker.get(name).filter(|v| v.is_i64() || v.is_u64()).and_then(Value::as_i64)
            .ok_or(format!("{name} must be an integer"));
        let (start, end) = (int("startMs")?, int("endMs")?);
        if start < 0 || end <= start { return Err(format!("{kind}: need 0 <= startMs < endMs")) }
        if markers.iter().any(|(k, _, _): &(String, i64, i64)| k == kind) { return Err(format!("two {kind} markers")) }
        markers.push((kind.to_string(), start, end));
    }
    markers.sort_by_key(|(_, start, _)| *start);
    if markers.windows(2).any(|pair| pair[1].1 < pair[0].2) { return Err("markers overlap".into()) }
    Ok((revision, markers))
}

/// Adds the active grants' sets to a projection whose `Marker` was just built from the
/// person's own markers and rex's generated ones. A person's marker of a type wins over
/// every set; a set's marker of a type replaces a generated one of that type; between
/// grants, the lowest grant id's wins. A set is shown only while its grant is listed with
/// `markers` and the row's section, and the row's primary Part and revision are the ones
/// it was written against.
pub(super) fn project(row: &Value, projected: &mut Value, grants: &[Grant]) {
    let Some(sets) = row.get(FIELD).and_then(Value::as_object).filter(|s| !s.is_empty()) else { return };
    let section = row.get("librarySectionID").map(string_value).unwrap_or_default();
    let primary = row.pointer("/Media/0/Part/0/id").map(string_value);
    let single = row.pointer("/Media/0/Part").and_then(Value::as_array).is_some_and(|p| p.len() == 1);
    let (Some(primary), Some(current)) = (primary, revision(row)) else { return };
    if !single { return }
    let manual: Vec<String> = row.get("Marker").and_then(Value::as_array).into_iter().flatten()
        .filter_map(|m| m.get("type").and_then(Value::as_str).map(str::to_string)).collect();
    let mut ids: Vec<&String> = sets.keys().collect();
    ids.sort();
    let mut shown: Vec<String> = Vec::new();
    let mut added = Vec::new();
    for id in ids {
        let set = &sets[id];
        if !grants.iter().any(|g| &g.id == id && set["generation"]==g.generation && permits(g, "markers") && covers(g, &section)) { continue }
        if set.get("part").and_then(Value::as_str) != Some(primary.as_str()) { continue }
        if set.get("revision").and_then(Value::as_str) != Some(current.as_str()) { continue }
        for marker in set.get("markers").and_then(Value::as_array).into_iter().flatten() {
            let Some(kind) = marker.get("type").and_then(Value::as_str) else { continue };
            if manual.iter().any(|t| t == kind) || shown.iter().any(|t| t == kind) { continue }
            shown.push(kind.to_string());
            added.push(marker.clone());
        }
    }
    if added.is_empty() { return }
    if projected.get("Marker").and_then(Value::as_array).is_none() { projected["Marker"] = json!([]); }
    if let Some(found) = projected.get_mut("Marker").and_then(Value::as_array_mut) {
        // What is left of a shown type is rex's generated marker: a person's types were skipped above.
        found.retain(|m| !m.get("type").and_then(Value::as_str).is_some_and(|t| shown.iter().any(|s| s == t)));
        found.extend(added);
        found.sort_by_key(|m| m.get("startTimeOffset").and_then(Value::as_i64).unwrap_or(0));
    }
}

#[cfg(test)]
#[path = "extension_media_tests.rs"]
mod tests;
