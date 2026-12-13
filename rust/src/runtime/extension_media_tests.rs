use super::*;

/// The one place a `Grant` is built, so a field the grants module adds changes one line.
fn grant(id: &str, sections: &[&str], permissions: &[&str]) -> Grant {
    Grant {
        id: id.to_string(), generation:"test".into(),
        sections: sections.iter().map(|s| s.to_string()).collect(),
        viewers: vec!["1".to_string()],
        permissions: permissions.iter().map(|p| p.to_string()).collect(),
    }
}
fn scanner() -> Grant { grant("scanner", &["1"], &["media", "markers"]) }

fn runtime() -> Runtime {
    static SERIAL: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
    let dir = std::env::temp_dir().join(format!("rex-extension-media-{}-{}", std::process::id(),
        SERIAL.fetch_add(1, std::sync::atomic::Ordering::Relaxed)));
    std::fs::create_dir_all(&dir).unwrap();
    let catalog = dir.join("catalog.json");
    std::fs::write(&catalog, serde_json::to_vec(&json!({
        "sections": [{"key": "1", "type": "movie", "title": "Films"}, {"key": "2", "type": "movie", "title": "Other"}],
        "items": [
            // A person's credits marker on the row: it wins over every set.
            {"ratingKey": "10", "type": "movie", "title": "One", "librarySectionID": 1,
             "Marker": [{"type": "credits", "startTimeOffset": 9500, "endTimeOffset": 12000}],
             "Media": [{"id": 1, "duration": 12000, "Part": [{"id": 11, "file": "/m/one.mkv", "size": 100, "duration": 12000}]}]},
            // Two versions: only the first Media's Part is the row's timeline.
            {"ratingKey": "20", "type": "movie", "title": "Two", "librarySectionID": 1, "Media": [
                {"id": 2, "duration": 12000, "Part": [{"id": 21, "file": "/m/two-a.mkv", "duration": 12000}]},
                {"id": 3, "duration": 12000, "Part": [{"id": 22, "file": "/m/two-b.mkv", "duration": 12000}]}]},
            // One Media of two Parts: offsets would name no single file.
            {"ratingKey": "30", "type": "movie", "title": "Three", "librarySectionID": 1, "Media": [
                {"id": 4, "duration": 24000, "Part": [{"id": 31, "file": "/m/three-1.mkv", "duration": 12000},
                                                      {"id": 32, "file": "/m/three-2.mkv", "duration": 12000}]}]},
            // A library the grant does not cover.
            {"ratingKey": "40", "type": "movie", "title": "Four", "librarySectionID": 2,
             "Media": [{"id": 5, "duration": 12000, "Part": [{"id": 41, "file": "/o/four.mkv", "duration": 12000}]}]},
            // A Part id held twice is ambiguous.
            {"ratingKey": "50", "type": "movie", "title": "Five", "librarySectionID": 1, "Media": [
                {"id": 6, "duration": 12000, "Part": [{"id": 51, "file": "/m/five-a.mkv", "duration": 12000}]},
                {"id": 7, "duration": 12000, "Part": [{"id": 51, "file": "/m/five-b.mkv", "duration": 12000}]}]},
            // No known duration.
            {"ratingKey": "60", "type": "movie", "title": "Six", "librarySectionID": 1,
             "Media": [{"id": 8, "Part": [{"id": 61, "file": "/m/six.mkv"}]}]}
        ]
    })).unwrap()).unwrap();
    Runtime::load(RuntimeOptions { catalog, state: None, assert_claimed: true, ..RuntimeOptions::default() }).unwrap()
}

fn intro(markers: &[Value]) -> i64 {
    markers.iter().find(|m| m["type"] == "intro").and_then(|m| m["startTimeOffset"].as_i64()).unwrap()
}
fn body(response: &Response) -> Value { serde_json::from_slice(&response.body).unwrap_or(Value::Null) }
fn revision_of(runtime: &Runtime, key: &str, part: &str) -> String {
    let response = runtime.extension_media(&scanner(), key, part);
    assert_eq!(response.status, 200, "{}", String::from_utf8_lossy(&response.body));
    body(&response)["revision"].as_str().unwrap().to_string()
}
fn put(runtime: &mut Runtime, grant: &Grant, key: &str, part: &str, document: Value) -> Response {
    runtime.extension_markers(grant, key, part, &serde_json::to_vec(&document).unwrap())
}
fn projected(runtime: &Runtime, key: &str, grants: &[Grant]) -> Vec<Value> {
    let row = runtime.catalog.get(key).unwrap().clone();
    // As project_analysis leaves it: the person's markers, plus a generated intro.
    let mut value = json!({"Marker": row.get("Marker").cloned().unwrap_or(json!([]))});
    value["Marker"].as_array_mut().unwrap().push(json!({"type": "intro", "startTimeOffset": 100, "endTimeOffset": 900}));
    project(&row, &mut value, grants);
    value["Marker"].as_array().cloned().unwrap_or_default()
}

#[test]
fn media_answers_the_primary_part() {
    let runtime = runtime();
    let response = runtime.extension_media(&scanner(), "10", "11");
    assert_eq!(response.status, 200);
    let document = body(&response);
    assert_eq!(document["ratingKey"], "10");
    assert_eq!(document["part"], "11");
    assert_eq!(document["section"], "1");
    assert_eq!(document["durationMs"], 12000);
    let revision = document["revision"].as_str().unwrap();
    assert!(revision.len() == 32 && revision.bytes().all(|b| b.is_ascii_hexdigit()));
    assert_eq!(revision_of(&runtime, "10", "11"), revision, "a revision is stable while nothing changes");
}

#[test]
fn refusals_name_no_other_library() {
    let runtime = runtime();
    assert_eq!(runtime.extension_media(&grant("x", &["1"], &["markers"]), "10", "11").status, 403);
    assert_eq!(runtime.extension_media(&scanner(), "40", "41").status, 404, "a section outside the grant reads as unknown");
    assert_eq!(runtime.extension_media(&scanner(), "999", "11").status, 404);
    assert_eq!(runtime.extension_media(&scanner(), "10", "999").status, 404);
    assert_eq!(runtime.extension_media(&scanner(), "20", "22").status, 422, "a second version's Part is not the row's");
    assert_eq!(runtime.extension_media(&scanner(), "30", "31").status, 422, "one Part of several");
    assert_eq!(runtime.extension_media(&scanner(), "50", "51").status, 422, "a Part id held twice");
    assert_eq!(runtime.extension_media(&grant("s", &["2"], &["media"]), "40", "41").status, 200);
}

#[test]
fn markers_are_replaced_per_grant_and_projected() {
    let mut runtime = runtime();
    let revision = revision_of(&runtime, "10", "11");
    let response = put(&mut runtime, &scanner(), "10", "11", json!({"revision": revision, "markers": [
        {"type": "credits", "startMs": 9000, "endMs": 12000}, {"type": "intro", "startMs": 0, "endMs": 3000}]}));
    assert_eq!(response.status, 200, "{}", String::from_utf8_lossy(&response.body));
    assert!(runtime.dirty);
    let stored = runtime.catalog.get("10").unwrap()[FIELD]["scanner"].clone();
    assert_eq!(stored["part"], "11");
    assert_eq!(stored["markers"], json!([{"type": "intro", "startTimeOffset": 0, "endTimeOffset": 3000},
        {"type": "credits", "startTimeOffset": 9000, "endTimeOffset": 12000}]));
    assert_eq!(runtime.catalog.get("10").unwrap()["Marker"], json!([{"type": "credits", "startTimeOffset": 9500, "endTimeOffset": 12000}]),
        "the person's markers are never rewritten");
    // The extension's intro replaces the generated one; the person's credits stay.
    assert_eq!(projected(&runtime, "10", &[scanner()]), vec![
        json!({"type": "intro", "startTimeOffset": 0, "endTimeOffset": 3000}),
        json!({"type": "credits", "startTimeOffset": 9500, "endTimeOffset": 12000})]);

    let mut rotated=scanner();
    rotated.generation="rotated".into();
    assert_eq!(intro(&projected(&runtime,"10",&[rotated])),100,"reusing a name does not reactivate old credentials");

    // A second grant's set is its own; the lower grant id wins a type.
    let other = grant("another", &["1"], &["media", "markers"]);
    assert_eq!(put(&mut runtime, &other, "10", "11", json!({"revision": revision, "markers": [
        {"type": "intro", "startMs": 500, "endMs": 2500}]})).status, 200);
    assert_eq!(intro(&projected(&runtime, "10", &[scanner(), other.clone()])), 500);
    assert_eq!(intro(&projected(&runtime, "10", &[scanner()])), 0, "a grant no longer listed is not shown");
    assert_eq!(intro(&projected(&runtime, "10", &[grant("scanner", &["2"], &["markers"])])), 100,
        "a grant that lost the section shows nothing; the generated intro is back");
    assert_eq!(intro(&projected(&runtime, "10", &[grant("scanner", &["1"], &["media"])])), 100,
        "a grant that lost the markers permission shows nothing");

    // [] withdraws only that grant's set.
    assert_eq!(put(&mut runtime, &other, "10", "11", json!({"revision": revision, "markers": []})).status, 200);
    assert!(runtime.catalog.get("10").unwrap()[FIELD].get("another").is_none());
    assert!(runtime.catalog.get("10").unwrap()[FIELD].get("scanner").is_some());
    assert_eq!(put(&mut runtime, &scanner(), "10", "11", json!({"revision": revision, "markers": []})).status, 200);
    assert!(runtime.catalog.get("10").unwrap().get(FIELD).is_none(), "the last set withdrawn leaves no field");
    assert_eq!(intro(&projected(&runtime, "10", &[scanner()])), 100);
}

#[test]
fn a_changed_part_hides_the_set_and_refuses_its_revision() {
    let mut runtime = runtime();
    let revision = revision_of(&runtime, "10", "11");
    assert_eq!(put(&mut runtime, &scanner(), "10", "11", json!({"revision": revision, "markers": [
        {"type": "intro", "startMs": 0, "endMs": 3000}]})).status, 200);
    runtime.catalog.get_mut("10").unwrap()["Media"][0]["Part"][0]["size"] = json!(200);
    assert_eq!(intro(&projected(&runtime, "10", &[scanner()])), 100, "a replaced file shows no stale set");
    let response = put(&mut runtime, &scanner(), "10", "11", json!({"revision": revision, "markers": [
        {"type": "intro", "startMs": 0, "endMs": 3000}]}));
    assert_eq!(response.status, 409);
    assert_ne!(revision_of(&runtime, "10", "11"), revision);
}

#[test]
fn invalid_sets_are_refused_and_change_nothing() {
    let mut runtime = runtime();
    let revision = revision_of(&runtime, "10", "11");
    let bad = [
        json!({"revision": revision, "markers": [{"type": "intro", "startMs": 3000, "endMs": 3000}]}),
        json!({"revision": revision, "markers": [{"type": "intro", "startMs": -1, "endMs": 3000}]}),
        json!({"revision": revision, "markers": [{"type": "intro", "startMs": 0, "endMs": 12001}]}),
        json!({"revision": revision, "markers": [{"type": "intro", "startMs": 0.5, "endMs": 3000}]}),
        json!({"revision": revision, "markers": [{"type": "commercial", "startMs": 0, "endMs": 3000}]}),
        json!({"revision": revision, "markers": [{"type": "intro", "startMs": 0, "endMs": 3000, "final": true}]}),
        json!({"revision": revision, "markers": [{"type": "intro", "startMs": 0, "endMs": 3000}, {"type": "intro", "startMs": 4000, "endMs": 5000}]}),
        json!({"revision": revision, "markers": [{"type": "intro", "startMs": 0, "endMs": 5000}, {"type": "credits", "startMs": 4000, "endMs": 6000}]}),
        json!({"revision": revision, "markers": {}}),
        json!({"revision": revision, "markers": [], "extra": 1}),
        json!({"markers": []}),
    ];
    for document in bad {
        assert_eq!(put(&mut runtime, &scanner(), "10", "11", document.clone()).status, 400, "{document}");
    }
    assert_eq!(runtime.extension_markers(&scanner(), "10", "11", b"not json").status, 400);
    assert_eq!(put(&mut runtime, &grant("scanner", &["1"], &["media"]), "10", "11",
        json!({"revision": revision, "markers": []})).status, 403);
    assert_eq!(put(&mut runtime, &scanner(), "20", "22", json!({"revision": revision, "markers": []})).status, 422);
    let unknown = revision_of(&runtime, "60", "61");
    assert_eq!(put(&mut runtime, &scanner(), "60", "61", json!({"revision": unknown, "markers": [
        {"type": "intro", "startMs": 0, "endMs": 3000}]})).status, 422, "no duration to bound a marker by");
    assert!(runtime.catalog.get("10").unwrap().get(FIELD).is_none());
}

#[test]
fn routes_split_on_method_and_path() {
    let mut runtime = runtime();
    let request = |method: &str, body: &[u8]| Request { method: method.to_string(), target: String::new(), version: "HTTP/1.1".into(),
        headers: HashMap::new(), body: body.to_vec(), body_complete: true };
    assert_eq!(handle(&mut runtime, &request("GET", b""), "/rex/extensions/media/10/11", &scanner()).status, 200);
    assert_eq!(handle(&mut runtime, &request("PUT", b""), "/rex/extensions/media/10/11", &scanner()).status, 405);
    assert_eq!(handle(&mut runtime, &request("GET", b""), "/rex/extensions/media/10/11/markers", &scanner()).status, 405);
    assert_eq!(handle(&mut runtime, &request("GET", b""), "/rex/extensions/media/10/11/other", &scanner()).status, 404);
    assert_eq!(handle(&mut runtime, &request("GET", b""), "/rex/extensions/media/10", &scanner()).status, 404);
    let revision = revision_of(&runtime, "10", "11");
    let document = serde_json::to_vec(&json!({"revision": revision, "markers": [{"type": "intro", "startMs": 0, "endMs": 3000}]})).unwrap();
    assert_eq!(handle(&mut runtime, &request("PUT", &document), "/rex/extensions/media/10/11/markers", &scanner()).status, 200);
}
