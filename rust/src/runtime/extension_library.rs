//! The extension API's library read (`library`, docs/extension-api.md): what a grant's sections
//! hold, for a tool that builds on the library rather than on files -- the Channels addon makes
//! its schedules from it (`docs/feed-api.md`, "Channels from the library").
//!
//! A registered source reads the same at `GET /rex/feed/{source}/library`, under the feed's own
//! gate (a peer on a private network, and `REX_FEED_TOKEN` where set): every library, since what
//! a source pushes is already the library's, and rex-addons, a source, needs no grants file.
//!
//! `GET /rex/extensions/library` lists the grant's libraries; `?section=<id>` pages one of
//! them by ratingKey: a film library's films, or a show library's shows with each of their
//! episodes. Each entry is what rex shows of the row (its titles, numbers, length, Plex's genres,
//! content rating and collections), never a file's path or a source's address. Rows trashed or
//! held are left out, as a library listing leaves them out.

use super::extensions::Grant;
use super::*;

/// At most this many films in one answer, or shows with all their episodes: a page reads only
/// its own rows, so a library of 40,000 films is 80 reads of 500, not 80 reads of every row.
const PAGE: usize = 500;
const SHOW_PAGE: usize = 25;

fn refuse(status: u16, error: &str) -> Response {
    super::extensions::answer(status, json!({"error": error}))
}

fn tags(row: &Value, field: &str) -> Vec<String> {
    row.get(field).and_then(Value::as_array).into_iter().flatten().filter_map(|tag| tag.get("tag").and_then(Value::as_str)).map(str::to_string).collect()
}

fn duration_ms(row: &Value) -> i64 {
    row.pointer("/Media/0/duration")
        .or_else(|| row.pointer("/Media/0/Part/0/duration"))
        .or_else(|| row.get("duration"))
        .and_then(Value::as_i64)
        .unwrap_or(0)
}

/// One row as a grant reads it.
fn entry(row: &Value) -> Value {
    let mut out = Map::new();
    out.insert("ratingKey".to_string(), json!(key_of(row).unwrap_or_default()));
    out.insert("type".to_string(), row.get("type").cloned().unwrap_or(Value::Null));
    for (from, to) in [("title", "title"), ("year", "year"), ("contentRating", "contentRating"), ("summary", "summary"),
                       ("originallyAvailableAt", "originallyAvailableAt"), ("addedAt", "addedAt"), ("guid", "guid")] {
        if let Some(value) = row.get(from).filter(|value| !value.is_null()) {
            out.insert(to.to_string(), value.clone());
        }
    }
    let duration = duration_ms(row);
    if duration > 0 {
        out.insert("durationMs".to_string(), json!(duration));
    }
    for (field, name) in [("Genre", "genres"), ("Collection", "collections")] {
        let names = tags(row, field);
        if !names.is_empty() {
            out.insert(name.to_string(), json!(names));
        }
    }
    Value::Object(out)
}

impl Runtime {
    /// Whether a row is in the library as a listing shows it: not trashed, deleted or held.
    fn listed_row(&self, row: &Value) -> bool {
        row.get("deletedAt").is_none() && !key_of(row).is_some_and(|key| self.deleted.contains(&key))
    }

    pub(super) fn extension_library(&self, grant: &Grant, request: &Request) -> Response {
        if !grant.allows("library") {
            return refuse(403, "this grant lacks the library permission");
        }
        if !matches!(request.method.as_str(), "GET" | "HEAD") {
            let mut response = refuse(405, "GET only");
            response.headers.push(("Allow".to_string(), "GET".to_string()));
            return response;
        }
        let (_, raw_query) = split_target(&request.target);
        self.library_read(&|section| grant.section(section), &raw_query)
    }

    /// The library read itself, over the libraries `allowed` names: a grant's
    /// (`/rex/extensions/library`) or every one (`/rex/feed/{source}/library`, a source's).
    pub(super) fn library_read(&self, allowed: &dyn Fn(&str) -> bool, raw_query: &str) -> Response {
        let query = parse_query(raw_query);
        let field = |name: &str| query.iter().rev().find(|(key, _)| key == name).map(|(_, value)| value.clone());
        let sections = self
            .catalog
            .sections
            .iter()
            .filter(|section| allowed(&section.get("key").map(string_value).unwrap_or_default()))
            .filter(|section| matches!(Value::get(section, "type").and_then(Value::as_str), Some("movie" | "show")))
            .collect::<Vec<_>>();
        let Some(wanted) = field("section") else {
            let rows = sections
                .iter()
                .map(|section| json!({"id": section.get("key").map(string_value), "title": section.get("title"), "type": section.get("type")}))
                .collect::<Vec<_>>();
            return super::extensions::answer(200, json!({"sections": rows}));
        };
        // A library the grant does not name answers as one that does not exist.
        let Some(section) = sections.iter().find(|section| section.get("key").map(string_value).as_deref() == Some(wanted.as_str())) else {
            return refuse(404, "no such library");
        };
        let after = match field("after").map(|after| after.parse::<u64>()) {
            None => 0,
            Some(Ok(after)) => after,
            Some(Err(_)) => return refuse(400, "after must be a ratingKey"),
        };
        let show = Value::get(section, "type").and_then(Value::as_str) == Some("show");
        // Chosen by the fields every row keeps at hand (`HotRow`): only the page's rows are read.
        let kind = if show { "show" } else { "movie" };
        let mut keys = self
            .catalog
            .lazy_by(crate::catalog::By::Section, &wanted)
            .into_iter()
            .filter(|row| row.get("deletedAt").is_none() && row.get("type").and_then(Field::as_str) == Some(kind))
            .filter_map(|row| key_of(&row)?.parse::<u64>().ok())
            .filter(|key| *key > after && !self.deleted.contains(&key.to_string()))
            .collect::<Vec<_>>();
        keys.sort_unstable();
        let page = if show { SHOW_PAGE } else { PAGE };
        let more = keys.len() > page;
        keys.truncate(page);
        let tops = keys.iter().filter_map(|key| Some((*key, self.catalog.get(&key.to_string())?))).collect::<Vec<_>>();
        let mut items = Vec::new();
        for (_, row) in &tops {
            let mut item = entry(row);
            if show {
                let mut episodes = Vec::new();
                let mut seasons = self.catalog.rows_by(crate::catalog::By::Parent, &key_of(row).unwrap_or_default());
                seasons.retain(|season| self.listed_row(season) && Value::get(season, "type").and_then(Value::as_str) == Some("season"));
                for season in seasons {
                    for episode in self.catalog.rows_by(crate::catalog::By::Parent, &key_of(season).unwrap_or_default()) {
                        if !self.listed_row(episode) || episode.get("type").and_then(Value::as_str) != Some("episode") {
                            continue;
                        }
                        let mut out = entry(episode);
                        if let Some(object) = out.as_object_mut() {
                            object.insert("season".to_string(), season.get("index").cloned().unwrap_or(Value::Null));
                            object.insert("episode".to_string(), episode.get("index").cloned().unwrap_or(Value::Null));
                        }
                        episodes.push(out);
                    }
                }
                // In the show's own order: season, then episode.
                episodes.sort_by_key(|episode| (episode.get("season").and_then(Value::as_i64).unwrap_or(0), episode.get("episode").and_then(Value::as_i64).unwrap_or(0)));
                if let Some(object) = item.as_object_mut() {
                    object.insert("episodes".to_string(), json!(episodes));
                }
            }
            items.push(item);
        }
        let mut answer = json!({"section": wanted, "type": if show { "show" } else { "movie" }, "items": items});
        if more {
            answer["next"] = json!(keys.last().map(|key| key.to_string()));
        }
        super::extensions::answer(200, answer)
    }
}
