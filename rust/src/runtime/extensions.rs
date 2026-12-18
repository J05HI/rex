//! The extension API (`/rex/extensions/*`, docs/extension-api.md): rex's own, source-neutral and
//! off unless an operator configures it. `REX_EXTENSION_GRANTS` names a JSON file the operator
//! keeps (mode 0600, refused otherwise), one grant per installation:
//!
//! ```json
//! {"scanner": {"tokenSha256": "<64 lowercase hex>", "sections": ["1"], "viewers": ["1"],
//!              "permissions": ["events", "media", "markers"]}}
//! ```
//!
//! The file is read on every use, so removing a grant revokes it at once. A request names its
//! installation by one `Authorization: Bearer` token whose SHA-256 is the grant's; neither the
//! owner's Plex token nor the feed's admits it, and only a peer on a private network
//! (`feed::source_peer`) reaches these routes at all: any other takes the ordinary PMS path.
//!
//! The playback journal is what `events` reads: accepted `/:/timeline` reports and explicit
//! `/:/scrobble` / `/:/unscrobble`, bound to the account the request came from before the
//! account overlay is left (`Runtime::route`). It is kept beside the state file
//! (`<state>.extensions.jsonl`, 0600) so cursors keep rising across restarts, bounded to
//! `RETAINED` events, in memory only under `--no-state`, and never written when no grants file
//! is configured. A failure here is logged; it never changes a Plex answer.

use super::*;
use std::collections::VecDeque;
use std::sync::LazyLock;
use std::time::{Duration, Instant};

/// How many events the journal keeps; a cursor older than the oldest of them is a 410.
const RETAINED: usize = 10_000;
/// At most this many events in one answer; `next` lets the caller go on.
const PAGE: usize = 500;
/// A `progress` event at most this often per play; every other action is written as it comes.
const PROGRESS_GAP: Duration = Duration::from_secs(30);
/// A play that reports nothing for this long is over: rex's own reaper ends a session after
/// 180 s of silence on a 30 s tick, and the journal writes its `stop` at the last position heard.
const SILENT: Duration = Duration::from_secs(210);
/// How far a report's position may stray from where the play should be before it reads as a seek.
const SEEK_SLACK_MS: i64 = 10_000;

/// One installation's grant, as the operator's file names it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) struct Grant {
    pub(super) id: String,
    pub(super) generation: String,
    pub(super) sections: Vec<String>,
    pub(super) viewers: Vec<String>,
    pub(super) permissions: Vec<String>,
}

impl Grant {
    pub(super) fn allows(&self, permission: &str) -> bool {
        self.permissions.iter().any(|held| held == permission)
    }

    pub(super) fn section(&self, section: &str) -> bool {
        self.sections.iter().any(|held| held == section)
    }

    pub(super) fn viewer(&self, viewer: &str) -> bool {
        self.viewers.iter().any(|held| held == viewer)
    }
}

/// `REX_EXTENSION_GRANTS`, read once: the variable is the switch, the file it names is read on use.
fn grants_path() -> Option<&'static Path> {
    static PATH: LazyLock<Option<PathBuf>> = LazyLock::new(|| {
        std::env::var_os("REX_EXTENSION_GRANTS")
            .map(PathBuf::from)
            .filter(|path| !path.as_os_str().is_empty())
    });
    PATH.as_deref()
}

/// Whether the extension API is configured at all; nothing is journalled otherwise.
pub(super) fn configured() -> bool {
    grants_path().is_some()
}

fn lower_hex(bytes: &[u8]) -> String {
    bytes.iter().map(|byte| format!("{byte:02x}")).collect()
}

fn sha256_hex(text: &str) -> String {
    lower_hex(&<sha2::Sha256 as sha2::Digest>::digest(text.as_bytes()))
}

fn strings(value: &Value) -> Option<Vec<String>> {
    value
        .as_array()?
        .iter()
        .map(|item| item.as_str().filter(|text| !text.is_empty()).map(str::to_string))
        .collect()
}

/// A grants document parsed: every well-formed grant with its token's hash. A malformed one is
/// left out (and said), never read as wider than it is.
fn parse_grants(document: &Value) -> Vec<(Grant, String)> {
    let Some(object) = document.as_object() else {
        warning!("extension grants: the file must be a JSON object of grants");
        return Vec::new();
    };
    let mut out = Vec::new();
    for (id, grant) in object {
        let hash = grant.get("tokenSha256").and_then(Value::as_str).unwrap_or_default();
        let well_formed = !id.is_empty() && hash.len() == 64 && hash.bytes().all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'));
        let parts = (
            grant.get("sections").and_then(strings),
            grant.get("viewers").and_then(strings),
            grant.get("permissions").and_then(strings),
        );
        match (well_formed, parts) {
            (true, (Some(sections), Some(viewers), Some(permissions))) => out.push((
                Grant { id: id.clone(), generation: sha256_hex(&format!("marker:{id}:{hash}")), sections, viewers, permissions },
                hash.to_string(),
            )),
            _ => warning!("extension grants: {id:?} is malformed and grants nothing"),
        }
    }
    // An ambiguous bearer must never silently select the most permissive grant.
    let mut seen = std::collections::HashSet::new();
    if out.iter().any(|(_, hash)| !seen.insert(hash)) {
        warning!("extension grants: multiple installations share a token");
        return Vec::new();
    }
    out
}

/// The grants file as it is now, or nothing: unset, unreadable, not JSON, or readable by anyone
/// but its owner (it names what each token may see).
fn read_grants() -> Vec<(Grant, String)> {
    let Some(path) = grants_path() else { return Vec::new() };
    let read = || -> io::Result<Vec<u8>> {
        let mut options = fs::OpenOptions::new();
        options.read(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.custom_flags(libc::O_NONBLOCK);
        }
        let file = options.open(path)?;
        let metadata = file.metadata()?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            if metadata.permissions().mode() & 0o077 != 0 {
                return Err(io::Error::other("grants file must be private (chmod 600)"));
            }
        }
        if !metadata.is_file() || metadata.len() > 1024*1024 {
            return Err(io::Error::other("expected a regular grants file of at most 1 MiB"));
        }
        let mut data = Vec::new();
        file.take(1024*1024 + 1).read_to_end(&mut data)?;
        Ok(data)
    };
    match read().map(|bytes| serde_json::from_slice::<Value>(&bytes)) {
        Ok(Ok(document)) => parse_grants(&document),
        Ok(Err(error)) => {
            warning!("extension grants: {} is not JSON: {error}", path.display());
            Vec::new()
        }
        Err(error) => {
            warning!("extension grants: {}: {error}", path.display());
            Vec::new()
        }
    }
}

/// The active grants, read from the operator's file now.
pub(super) fn grants() -> Vec<Grant> {
    read_grants().into_iter().map(|(grant, _)| grant).collect()
}

fn bearer(request: &Request) -> Option<&str> {
    request
        .headers
        .get("authorization")
        .and_then(|value| value.split_once(' '))
        .filter(|(scheme, _)| scheme.eq_ignore_ascii_case("bearer"))
        .map(|(_, token)| token.trim())
        .filter(|token| !token.is_empty())
}

/// The grant whose hash is this token's. Every grant is compared whole, so the time taken says
/// nothing of which one, or how much of a hash, was close.
fn grant_of(grants: Vec<(Grant, String)>, token: &str) -> Option<Grant> {
    let given = sha256_hex(token);
    let mut found = None;
    for (grant, hash) in grants {
        let same = given.len() == hash.len()
            && given.bytes().zip(hash.bytes()).fold(0u8, |differ, (a, b)| differ | (a ^ b)) == 0;
        if same && found.is_none() {
            found = Some(grant);
        }
    }
    found
}

/// The body exactly as built: `Response::json` drops empty arrays as PMS's XML-shaped answers
/// do, which would turn `"events": []` into no `events` at all.
pub(super) fn answer(status: u16, body: Value) -> Response {
    let mut response = Response::bytes(status, "application/json");
    response.body = serde_json::to_vec(&body).unwrap_or_default();
    response.headers.push(("Cache-Control".to_string(), "no-cache".to_string()));
    response
}

/// `/rex/extensions/*`, called by the socket loop for a private peer only.
pub(super) fn handle(shared: &SharedRuntime, request: &Request, path: &str) -> Response {
    if CONNECTION.with(std::cell::Cell::get).is_some_and(|(peer, _)| !feed::source_peer(peer)) {
        return feed::lock(shared).route(request);
    }
    if !configured() {
        return answer(404, json!({"error": "the extension API is off: no REX_EXTENSION_GRANTS"}));
    }
    let Some(grant) = bearer(request).and_then(|token| grant_of(read_grants(), token)) else {
        return answer(401, json!({"error": "an extension grant's token is wanted as Authorization: Bearer <it>"}));
    };
    let path = path.trim_end_matches('/');
    if path == "/rex/extensions/events" {
        if !matches!(request.method.as_str(), "GET" | "HEAD") {
            return answer(405, json!({"error": "GET only"}));
        }
        if !grant.allows("events") {
            return answer(403, json!({"error": "this grant lacks the events permission"}));
        }
        let (_, raw_query) = split_target(&request.target);
        let after = parse_query(&raw_query).into_iter().rev().find(|(name, _)| name == "after").map(|(_, value)| value);
        let after = match after.as_deref().map(str::parse::<u64>) {
            None => None,
            Some(Ok(after)) => Some(after),
            Some(Err(_)) => return answer(400, json!({"error": "after must be a non-negative integer"})),
        };
        let state = feed::lock(shared).state_path.clone();
        return events(&state, &grant, after);
    }
    if path == "/rex/extensions/library" {
        return feed::lock(shared).extension_library(&grant, request);
    }
    if path.starts_with("/rex/extensions/media/") {
        let mut guard = feed::lock(shared);
        let response = super::extension_media::handle(&mut guard, request, path, &grant);
        if response.status == 200 && request.method == "PUT" {
            let snapshot = guard.flush_state();
            drop(guard);
            write_or_log(snapshot);
        }
        return response;
    }
    answer(404, json!({"error": "no such extension route"}))
}

/// One play the journal follows: what it last said, so the next report's action is known.
struct Play {
    state: String,
    position: i64,
    duration: i64,
    at: Instant,
    progressed: Instant,
    section: String,
    file: Option<String>,
}

struct Journal {
    path: Option<PathBuf>,
    epoch: String,
    events: VecDeque<Value>,
    last: u64,
    lines: usize,
    plays: HashMap<(String, String, String), Play>,
}

static JOURNALS: LazyLock<Mutex<HashMap<Option<PathBuf>, Journal>>> = LazyLock::new(Default::default);

/// The journal beside a state file: `rex.db` keeps `rex.db.extensions.jsonl`.
fn journal_path(state: &Option<PathBuf>) -> Option<PathBuf> {
    let state = state.as_ref()?;
    let mut name = state.file_name()?.to_os_string();
    name.push(".extensions.jsonl");
    Some(state.with_file_name(name))
}

fn new_epoch() -> String {
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or_default();
    sha256_hex(&format!("{nanos}:{}:{:p}", std::process::id(), &nanos))[..16].to_string()
}

fn open_append(path: &Path) -> io::Result<fs::File> {
    let mut options = fs::OpenOptions::new();
    options.create(true).append(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    options.open(path)
}

impl Journal {
    fn load(path: Option<PathBuf>) -> Journal {
        let mut journal = Journal { path, epoch: String::new(), events: VecDeque::new(), last: 0, lines: 0, plays: HashMap::new() };
        if let Some(text) = journal.path.as_ref().and_then(|path| fs::read_to_string(path).ok()) {
            for line in text.lines().filter(|line| !line.trim().is_empty()) {
                let Ok(value) = serde_json::from_str::<Value>(line) else {
                    // A line cut short by a kill mid-write; the rest still counts.
                    continue;
                };
                journal.lines += 1;
                if let Some(epoch) = value.get("epoch").and_then(Value::as_str) {
                    journal.epoch = epoch.to_string();
                    continue;
                }
                let Some(cursor) = value.get("cursor").and_then(Value::as_u64) else { continue };
                if cursor <= journal.last {
                    continue;
                }
                journal.last = cursor;
                journal.events.push_back(value);
                if journal.events.len() > RETAINED {
                    journal.events.pop_front();
                }
            }
        }
        if journal.epoch.is_empty() {
            journal.epoch = new_epoch();
            journal.lines = 0;
            if let Some(path) = journal.path.clone() {
                // A file with events but no header (never written so) starts over with one.
                journal.rewrite(&path);
            }
        } else if let Some(path) = journal.path.clone() {
            // Complete a torn tail before appending, or it would consume the next event too.
            if let Ok(mut file) = fs::File::open(&path) {
                use std::io::{Seek, SeekFrom};
                let mut last = [0];
                if file.seek(SeekFrom::End(-1)).is_ok() && file.read_exact(&mut last).is_ok() && last != [b'\n'] {
                    journal.rewrite(&path);
                }
            }
        }
        journal
    }

    fn header(&self) -> String {
        json!({"journal": "rex-extensions", "epoch": self.epoch}).to_string()
    }

    /// The file rewritten to what is retained, through a temporary file and a rename.
    fn rewrite(&mut self, path: &Path) {
        let temporary = path.with_extension("jsonl.tmp");
        let _ = fs::remove_file(&temporary);
        let mut text = self.header();
        text.push('\n');
        for event in &self.events {
            text.push_str(&event.to_string());
            text.push('\n');
        }
        let written = open_append(&temporary)
            .and_then(|mut file| file.write_all(text.as_bytes()).and_then(|()| file.sync_all()))
            .and_then(|()| fs::rename(&temporary, path));
        match written {
            Ok(()) => self.lines = self.events.len() + 1,
            Err(error) => warning!("extension journal: {}: {error}", path.display()),
        }
    }

    fn record(&mut self, fields: Map<String, Value>) {
        self.last += 1;
        let cursor = self.last;
        // Opaque and stable: the same event reads the same id after a restart, and a journal
        // started over (its file lost) never reuses one, its epoch being new.
        let id = sha256_hex(&format!("{}:{cursor}", self.epoch))[..24].to_string();
        let mut event = Map::new();
        event.insert("id".into(), json!(id));
        event.insert("cursor".into(), json!(cursor));
        event.extend(fields);
        let event = Value::Object(event);
        if let Some(path) = self.path.clone() {
            if self.lines + 1 > 2 * RETAINED {
                self.events.push_back(event.clone());
                while self.events.len() > RETAINED {
                    self.events.pop_front();
                }
                self.rewrite(&path);
                return;
            }
            let line = format!("{event}\n");
            match open_append(&path).and_then(|mut file| file.write_all(line.as_bytes())) {
                Ok(()) => self.lines += 1,
                Err(error) => warning!("extension journal: {}: {error}", path.display()),
            }
        }
        self.events.push_back(event);
        while self.events.len() > RETAINED {
            self.events.pop_front();
        }
    }

    /// Plays silent past `SILENT` end at the last position they reported.
    fn sweep(&mut self, now: Instant) {
        let silent: Vec<_> = self
            .plays
            .iter()
            .filter(|(_, play)| now.duration_since(play.at) >= SILENT)
            .map(|(key, _)| key.clone())
            .collect();
        for key in silent {
            if let Some(play) = self.plays.remove(&key) {
                let (viewer, session, rating_key) = key;
                self.record(event(&viewer, &play.section, &rating_key, &session, "stop", play.position, play.duration, play.file.as_deref()));
            }
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn event(viewer: &str, section: &str, key: &str, session: &str, action: &str, position: i64, duration: i64, file: Option<&str>) -> Map<String, Value> {
    let mut event = Map::new();
    event.insert("viewer".into(), json!(viewer));
    event.insert("section".into(), json!(section));
    event.insert("ratingKey".into(), json!(key));
    event.insert("session".into(), json!(session));
    event.insert("action".into(), json!(action));
    event.insert("origin".into(), json!(if matches!(action, "watched" | "unwatched") { "explicit" } else { "expiry" }));
    event.insert("positionMs".into(), json!(position.max(0)));
    event.insert("durationMs".into(), json!(duration.max(0)));
    if let Some(file) = file.filter(|file| !file.is_empty()) {
        event.insert("file".into(), json!(file));
    }
    event
}

fn with_journal<T>(state: &Option<PathBuf>, run: impl FnOnce(&mut Journal) -> T) -> T {
    let path = journal_path(state);
    let mut journals = JOURNALS.lock().unwrap_or_else(PoisonError::into_inner);
    let journal = journals.entry(path.clone()).or_insert_with(|| Journal::load(path));
    run(journal)
}

/// `GET /rex/extensions/events?after=N` for one grant.
fn events(state: &Option<PathBuf>, grant: &Grant, after: Option<u64>) -> Response {
    with_journal(state, |journal| {
        journal.sweep(Instant::now());
        let last = journal.last;
        let Some(after) = after else {
            // No cursor: the tail, so a new reader starts from now.
            return answer(200, json!({"next": last, "events": []}));
        };
        if after > last {
            return answer(410, json!({"error": "this cursor is ahead of the journal; start again with after=0", "next": last}));
        }
        let oldest = journal.events.front().and_then(|event| event["cursor"].as_u64()).unwrap_or(last + 1);
        if after != 0 && after + 1 < oldest {
            return answer(410, json!({"error": "events after this cursor are no longer kept; start again with after=0", "next": last}));
        }
        let mut next = after;
        let mut out = Vec::new();
        for event in journal.events.iter().filter(|event| event["cursor"].as_u64().is_some_and(|cursor| cursor > after)) {
            if out.len() >= PAGE {
                break;
            }
            next = event["cursor"].as_u64().unwrap_or(next);
            let viewer = event["viewer"].as_str().unwrap_or_default();
            let section = event["section"].as_str().unwrap_or_default();
            if grant.viewer(viewer) && grant.section(section) {
                out.push(event.clone());
            }
        }
        answer(200, json!({"next": next, "events": out}))
    })
}

/// A playable row's library, duration and first Part's file.
fn describe(runtime: &Runtime, key: &str) -> Option<(String, String, i64, Option<String>)> {
    let row = runtime.catalog.get(key)?;
    let kind = row.get("type").and_then(Value::as_str).unwrap_or_default().to_string();
    let section = row.get("librarySectionID").map(string_value).filter(|section| !section.is_empty())?;
    let duration = row.get("duration").and_then(|value| value.as_i64().or_else(|| value.as_str()?.parse().ok())).unwrap_or(0);
    let file = row
        .get("Media")
        .and_then(Value::as_array)
        .filter(|media| media.len()==1)
        .and_then(|media| media.first())
        .and_then(|media| media.get("Part"))
        .and_then(Value::as_array)
        .filter(|parts| parts.len()==1)
        .and_then(|parts| parts.first())
        .and_then(|part| part.get("file"))
        .and_then(Value::as_str)
        .map(str::to_string);
    Some((kind, section, duration, file))
}

/// Keep client identifiers out of extension responses and the persistent event log.
fn session_id(viewer: &str, session: &str) -> String {
    sha256_hex(&format!("{viewer}\0{session}"))[..24].to_string()
}

pub(super) fn marked(runtime: &Runtime, key: String, session: &str, watched: bool) {
    let viewer = runtime.viewer.id.to_string();
    let session = session_id(&viewer, session);
        let Some((kind, _, _, _)) = describe(runtime, &key) else { return };
        let leaves: Vec<String> = match kind.as_str() {
            "show" | "season" => runtime.leaves_refs(&key).iter().filter_map(|row| key_of(row)).collect(),
            "movie" | "episode" | "track" => vec![key],
            _ => Vec::new(),
        };
        let found: Vec<_> = leaves.into_iter().filter_map(|leaf| Some((describe(runtime, &leaf)?, leaf))).collect();
        with_journal(&runtime.state_path, |journal| {
            for ((_, section, duration, file), leaf) in found {
                let position = if watched { duration } else { 0 };
                let action = if watched { "watched" } else { "unwatched" };
                journal.record(event(&viewer, &section, &leaf, &session, action, position, duration, file.as_deref()));
            }
        });
}

/// Record the validated queue selection and actor, before the account overlay is restored.
pub(super) fn timeline(runtime: &Runtime, key: String, session: &str, state: String, time: Option<i64>, total: i64) {
    let viewer = runtime.viewer.id.to_string();
    let session = session_id(&viewer, session);
    let Some((kind, section, row_duration, file)) = describe(runtime, &key) else { return };
    if !matches!(kind.as_str(), "movie" | "episode" | "track") {
        return;
    }
    let duration = if total > 0 { total } else { row_duration };
    let now = Instant::now();
    with_journal(&runtime.state_path, |journal| {
        journal.sweep(now);
        let play_key = (viewer.clone(), session.clone(), key.clone());
        let previous = journal.plays.remove(&play_key);
        let position = time.or(previous.as_ref().map(|play| play.position)).unwrap_or(0);
        let mut actions: Vec<&str> = Vec::new();
        let seeked = previous.as_ref().is_some_and(|play| {
            let elapsed = if play.state == "playing" { now.duration_since(play.at).as_millis() as i64 } else { 0 };
            time.is_some_and(|time| time.abs_diff(play.position.saturating_add(elapsed)) > if play.state == "paused" { 500 } else { (SEEK_SLACK_MS + elapsed / 10) as u64 })
        });
        match (state.as_str(), previous.as_ref().map(|play| play.state.as_str())) {
            ("stopped", Some(_)) => actions.push("stop"),
            ("playing", None) => actions.push("start"),
            ("playing", Some("paused")) => {
                if seeked {
                    actions.push("seek");
                }
                actions.push("resume");
            }
            ("playing", Some(_)) if seeked => actions.push("seek"),
            ("playing", Some(_)) => {
                if previous.as_ref().is_some_and(|play| now.duration_since(play.progressed) >= PROGRESS_GAP) {
                    actions.push("progress");
                }
            }
            ("paused", Some("paused")) if seeked => actions.push("seek"),
            ("paused", Some("paused")) => {}
            ("paused", _) => {
                if seeked {
                    actions.push("seek");
                }
                actions.push("pause");
            }
            // Buffering is neither playing nor paused: its position is kept, nothing is said,
            // and a play that opens buffering starts with its first `playing` (below).
            _ => {}
        }
        for action in &actions {
            let mut fields = event(&viewer, &section, &key, &session, action, position, duration, file.as_deref());
            fields.insert("origin".into(), json!("timeline"));
            if *action == "seek" {
                fields.insert("paused".into(), json!(previous.as_ref().is_some_and(|p| p.state=="paused")));
                fields.insert("inferred".into(), json!(true));
            }
            journal.record(fields);
        }
        if state != "stopped" && !(state == "buffering" && previous.is_none()) {
            let progressed = if actions.is_empty() { previous.as_ref().map_or(now, |play| play.progressed) } else { now };
            let state = if state == "buffering" { previous.as_ref().map_or_else(|| "playing".to_string(), |play| play.state.clone()) } else { state };
            journal.plays.insert(play_key, Play { state, position, duration, at: now, progressed, section, file });
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    fn grant(sections: &[&str], viewers: &[&str]) -> Grant {
        Grant {
            id: "scanner".into(), generation: "test".into(),
            sections: sections.iter().map(|s| s.to_string()).collect(),
            viewers: viewers.iter().map(|s| s.to_string()).collect(),
            permissions: vec!["events".into()],
        }
    }

    #[test]
    fn grants_parse_only_well_formed_entries() {
        let hash = sha256_hex("secret");
        let parsed = parse_grants(&json!({
            "ok": {"tokenSha256": hash, "sections": ["1"], "viewers": ["1"], "permissions": ["events"]},
            "upper": {"tokenSha256": hash.to_uppercase(), "sections": ["1"], "viewers": ["1"], "permissions": ["events"]},
            "short": {"tokenSha256": "abc", "sections": ["1"], "viewers": ["1"], "permissions": ["events"]},
            "nosections": {"tokenSha256": hash, "viewers": ["1"], "permissions": ["events"]},
            "numbers": {"tokenSha256": hash, "sections": [1], "viewers": ["1"], "permissions": ["events"]},
        }));
        assert_eq!(parsed.iter().map(|(grant, _)| grant.id.as_str()).collect::<Vec<_>>(), ["ok"]);
        assert_eq!(grant_of(parsed.clone(), "secret").map(|grant| grant.id), Some("ok".into()));
        assert_eq!(grant_of(parsed, "secreT"), None);
        let one=json!({"tokenSha256": hash,"sections":["1"],"viewers":["1"],"permissions":["events"]});
        assert!(parse_grants(&json!({"first":one,"other":one})).is_empty());
    }

    fn journal() -> Journal {
        Journal { path: None, epoch: "e".into(), events: VecDeque::new(), last: 0, lines: 0, plays: HashMap::new() }
    }

    #[test]
    fn events_are_filtered_paged_and_cursors_expire() {
        let mut journal = journal();
        journal.record(event("1", "1", "10", "s", "start", 0, 100, None));
        journal.record(event("2", "1", "10", "t", "start", 0, 100, None));
        journal.record(event("1", "2", "20", "s", "start", 0, 100, None));
        let first = journal.events[0].clone();
        assert_eq!(first["cursor"], json!(1));
        assert!(first["id"].as_str().is_some_and(|id| id.len() == 24));
        let path = Some(PathBuf::from("/nonexistent/test-extensions-filter/rex.db"));
        JOURNALS.lock().unwrap().insert(journal_path(&path), journal);
        let body = |response: Response| serde_json::from_slice::<Value>(&response.body).unwrap();
        let answered = body(events(&path, &grant(&["1"], &["1"]), Some(0)));
        assert_eq!(answered["next"], json!(3), "next passes events the grant cannot see");
        assert_eq!(answered["events"].as_array().unwrap().len(), 1);
        assert_eq!(body(events(&path, &grant(&["1"], &["1"]), None)), json!({"next": 3, "events": []}));
        assert_eq!(events(&path, &grant(&["1"], &["1"]), Some(4)).status, 410);
        assert_eq!(events(&path, &grant(&["1"], &["1"]), Some(3)).status, 200);
        JOURNALS.lock().unwrap().get_mut(&journal_path(&path)).unwrap().events.pop_front();
        JOURNALS.lock().unwrap().get_mut(&journal_path(&path)).unwrap().events.pop_front();
        assert_eq!(events(&path, &grant(&["1"], &["1"]), Some(1)).status, 410, "event 2 is gone");
        assert_eq!(events(&path, &grant(&["1"], &["1"]), Some(2)).status, 200);
        assert_eq!(events(&path, &grant(&["1"], &["1"]), Some(0)).status, 200, "0 bootstraps from the oldest kept");
    }

    #[test]
    fn the_journal_survives_a_reload_and_keeps_counting() {
        let dir = std::env::temp_dir().join(format!("rex-ext-journal-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("rex.db.extensions.jsonl");
        let mut first = Journal::load(Some(path.clone()));
        first.record(event("1", "1", "10", "s", "start", 0, 100, Some("/m/a.mkv")));
        first.record(event("1", "1", "10", "s", "stop", 5000, 100, Some("/m/a.mkv")));
        let ids: Vec<Value> = first.events.iter().map(|event| event["id"].clone()).collect();
        let mut second = Journal::load(Some(path.clone()));
        assert_eq!(second.last, 2);
        assert_eq!(second.events.iter().map(|event| event["id"].clone()).collect::<Vec<_>>(), ids, "ids are stable");
        second.record(event("1", "1", "10", "s", "start", 0, 100, None));
        assert_eq!(second.last, 3);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o600);
        }
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_full_journal_is_compacted_to_what_it_keeps() {
        let dir = std::env::temp_dir().join(format!("rex-ext-compact-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("rex.db.extensions.jsonl");
        let mut journal = Journal::load(Some(path.clone()));
        for _ in 0..(2 * RETAINED + 5) {
            journal.record(event("1", "1", "10", "s", "progress", 0, 100, None));
        }
        assert_eq!(journal.events.len(), RETAINED);
        let reloaded = Journal::load(Some(path.clone()));
        assert_eq!(reloaded.last, (2 * RETAINED + 5) as u64);
        assert_eq!(reloaded.events.len(), RETAINED);
        assert!(fs::read_to_string(&path).unwrap().lines().count() <= 2 * RETAINED + 1);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_silent_play_stops_at_its_last_position() {
        let mut journal = journal();
        let long_ago = Instant::now();
        journal.plays.insert(("1".into(), "s".into(), "10".into()), Play {
            state: "playing".into(), position: 42_000, duration: 100_000, at: long_ago, progressed: long_ago,
            section: "1".into(), file: None,
        });
        journal.sweep(long_ago + SILENT);
        assert_eq!(journal.events.len(), 1);
        assert_eq!(journal.events[0]["action"], json!("stop"));
        assert_eq!(journal.events[0]["positionMs"], json!(42_000));
        assert!(journal.plays.is_empty());
    }
}
