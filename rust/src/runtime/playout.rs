//! Channels played from the library: a Live TV channel whose guide names library rows
//! (`docs/feed-api.md`, "Channels from the library"), converted as one live stream.
//!
//! A source -- the Channels addon, or anything that pushes the feed -- decides what airs when;
//! rex only plays it. The channel is a live channel like any other (`livetv.rs`): a row with a
//! `_channel`, its tune, decision and Now Playing all a live channel's. What differs is where
//! its conversion reads: not a stream at its source, but each programme's row, from the point
//! the clock is at, one FFmpeg run a clip. Every run converts to the one picture and sound the
//! row's probe describes (`livetv::scheduled_probe`), so the stream a player holds never
//! changes codec, size or layout from one programme to the next, whatever each file is.
//!
//! The session's clock is its segments: segment `k` airs at `anchor + (k - first) * length`.
//! A run starts on a segment, seeks its clip to that moment and stops on the first segment
//! boundary at or after the clip's end, padding the last frame and silence up to it. The
//! next run starts there, on the next clip, seeked as far into it as the boundary is past its
//! start (less than one segment). So no run drifts from the guide, and every segment is whole:
//! a live DASH player asks by the clock and its timeline has no hole (measured with FFmpeg 9.1:
//! three runs over HEVC 5.1, H.264 mono and silent MPEG-4 made one continuous MPEG-TS timeline,
//! 2026-12-15).

use super::*;

/// The picture every programme is converted to: 720p at NTSC's rate, which every Plex client
/// decodes and a CPU converts in real time.
pub(super) const WIDTH: i64 = 1280;
pub(super) const HEIGHT: i64 = 720;
pub(super) const FRAME_RATE: &str = "30000/1001";
/// How far ahead of the clock a run may read before it is held to real time: a tune's first
/// segments are made at once, not one a segment's length apart.
const BURST: f64 = 6.0;
/// How far past now a session's clips are found: a programme further off waits for a tune of
/// its own (the session then ends where its clips do).
const AHEAD: i64 = 48 * 3600;

/// One stretch of a channel's picture: a Part of a row, from `offset` into it, or a slate.
#[derive(Clone, Debug)]
pub(crate) struct Clip {
    begins: f64,
    ends: f64,
    /// The Part's input and its source's auth; `None` is a black, silent slate.
    input: Option<(String, Option<String>)>,
    offset: f64,
    audio: bool,
    hdr: bool,
    interlaced: bool,
    bit_depth: i64,
}

/// A session's schedule, fixed when its conversion is decided.
#[derive(Clone, Debug)]
pub(crate) struct Playout {
    anchor: f64,
    first: i64,
    clips: Vec<Clip>,
    /// Clips whose file could not be read (gone at its source, a link expired, a filter the
    /// FFmpeg lacks): black and silence for the rest of their time, never tried again by this
    /// session, so one bad file is a gap in the channel and not its end.
    failed: Arc<std::sync::Mutex<HashSet<usize>>>,
}

/// What one run of a scheduled session reads.
#[derive(Clone, Debug, PartialEq)]
pub(crate) struct Run {
    /// The input and its auth; `None` is a slate.
    pub input: Option<(String, Option<String>)>,
    pub seek: f64,
    /// The run's length: whole segments, ending on the boundary at or after its clip's end.
    pub take: f64,
    pub audio: bool,
    pub hdr: bool,
    pub interlaced: bool,
    pub bit_depth: i64,
    /// How much of the input to read before holding it to real time (`-readrate_initial_burst`).
    pub burst: f64,
}

impl Playout {
    /// When segment `segment` airs.
    fn clock(&self, segment: i64, length: i64) -> f64 {
        self.anchor + ((segment - self.first) * length) as f64
    }

    /// The session's first segment, which airs at its anchor.
    pub(crate) fn first_segment(&self) -> i64 {
        self.first
    }

    /// The clip airing when `segment` starts, if any.
    fn clip_at(&self, segment: i64, length: i64) -> Option<usize> {
        let at = self.clock(segment, length);
        self.clips.iter().position(|clip| clip.ends > at + 0.001).filter(|found| self.clips[*found].begins <= at + 0.001)
    }

    /// The clip a run starting on `segment` read could not be read: black for the rest of its time.
    pub(crate) fn fail(&self, segment: i64, length: i64) {
        if let (Some(found), Ok(mut failed)) = (self.clip_at(segment, length), self.failed.lock()) {
            failed.insert(found);
        }
    }

    /// The run that starts on `segment`, or `None` once the clips are over.
    pub(crate) fn run(&self, segment: i64, length: i64, now: f64) -> Option<Run> {
        let at = self.clock(segment, length);
        let length = length as f64;
        let failed = self.failed.lock().map(|failed| failed.clone()).unwrap_or_default();
        // The clip on now; in a gap between two, a slate until the next.
        let (clip, ends) = match self.clips.iter().position(|clip| clip.ends > at + 0.001) {
            Some(found) if self.clips[found].begins <= at + 0.001 && failed.contains(&found) => (None, self.clips[found].ends),
            Some(found) if self.clips[found].begins <= at + 0.001 => (Some(&self.clips[found]), self.clips[found].ends),
            Some(found) => (None, self.clips[found].begins),
            None => return None,
        };
        let segments = ((ends - at) / length - 0.001).ceil().max(1.0);
        // A run that starts behind the clock (a relaunch's lead is spent) reads ahead to make it
        // up; one ahead already reads in real time, or each programme would add a burst to the
        // lead until the player fell out of the playlist's window.
        let burst = (BURST - (at - now)).clamp(0.0, BURST);
        Some(match clip {
            Some(clip) => Run {
                input: clip.input.clone(),
                seek: clip.offset + (at - clip.begins).max(0.0),
                take: segments * length,
                audio: clip.audio,
                hdr: clip.hdr,
                interlaced: clip.interlaced,
                bit_depth: clip.bit_depth,
                burst,
            },
            None => Run { input: None, seek: 0.0, take: segments * length, audio: false, hdr: false, interlaced: false, bit_depth: 8, burst },
        })
    }
}

impl Runtime {
    /// A scheduled channel row's playout for a session starting now, the first of its segments
    /// being `first`: each programme's rows from the channel's guide, what this account may not
    /// see a slate (a share's libraries and filters, `accounts.rs`).
    pub(super) fn playout(&self, row: &Value, first: i64) -> Option<Playout> {
        let channel = row.get("_channel")?;
        if !super::livetv::scheduled(channel) {
            return None;
        }
        let now = super::livetv::clock();
        let mut clips = Vec::new();
        let slate = |begins: f64, ends: f64| Clip { begins, ends, input: None, offset: 0.0, audio: false, hdr: false, interlaced: false, bit_depth: 8 };
        for programme in channel.get("guide").and_then(Value::as_array).into_iter().flatten() {
            let (Some(start), Some(end)) = (programme.get("start").and_then(Value::as_i64), programme.get("end").and_then(Value::as_i64)) else {
                continue;
            };
            if end <= now || start > now + AHEAD {
                continue;
            }
            let (start, end) = (start as f64, end as f64);
            let mut cursor = start;
            for part in programme.get("play").and_then(Value::as_array).into_iter().flatten() {
                if cursor >= end {
                    break;
                }
                let offset = part.get("offset").and_then(Value::as_f64).unwrap_or(0.0);
                let wanted = part.get("duration").and_then(Value::as_f64);
                let item = part.get("item").map(string_value).unwrap_or_default();
                let found: Option<Value> = self.catalog.get(&item).cloned().filter(|row| row.get("deletedAt").is_none());
                let playable = found.as_ref().filter(|row| matches!(Value::get(row, "type").and_then(Value::as_str), Some("movie" | "episode" | "clip")) && self.visible(*row));
                let Some(item_row) = playable else {
                    // A row gone, or one this account may not see, keeps its time as a slate when
                    // the programme says how long it is; otherwise the rest of the programme is.
                    let ends = wanted.map_or(end, |seconds| (cursor + seconds).min(end));
                    clips.push(slate(cursor, ends));
                    cursor = ends;
                    continue;
                };
                let mut item_row = item_row.clone();
                crate::catalog::unpack_streams(&mut item_row);
                // The first Media, as a play with no choice made plays it; each of its Parts in
                // turn, as a stacked episode plays.
                let parts = item_row.pointer("/Media/0/Part").and_then(Value::as_array).cloned().unwrap_or_default();
                let mut skip = offset;
                let mut left = wanted;
                for part in parts {
                    if cursor >= end || left.is_some_and(|left| left <= 0.0) {
                        break;
                    }
                    let length = part.get("duration").and_then(Value::as_f64).map(|ms| ms / 1000.0).unwrap_or(0.0);
                    if length <= 0.0 {
                        continue;
                    }
                    if skip >= length {
                        skip -= length;
                        continue;
                    }
                    let file = part.get("file").and_then(Value::as_str).unwrap_or_default();
                    let input = self.part_source(&item_row, file).map(|(source, path)| source.ffmpeg_input(&path)).filter(|(_, auth)| !auth.as_ref().is_some_and(|auth| auth.contains(['\r', '\n'])));
                    let streams = part.get("Stream").and_then(Value::as_array).cloned().unwrap_or_default();
                    let kind = |stream: &Value| Value::get(stream, "streamType").and_then(Value::as_i64);
                    let video = streams.iter().find(|stream| kind(stream) == Some(1));
                    let mut span = length - skip;
                    if let Some(left) = left.as_mut() {
                        span = span.min(*left);
                        *left -= span;
                    }
                    let ends = (cursor + span).min(end);
                    clips.push(Clip {
                        begins: cursor,
                        ends,
                        offset: skip,
                        audio: streams.iter().any(|stream| kind(stream) == Some(2)),
                        hdr: video.is_some_and(|video| super::universal::hdr_stream(video)),
                        interlaced: video.and_then(|video| video.get("scanType")).and_then(Value::as_str) == Some("interlaced"),
                        bit_depth: video.and_then(|video| video.get("bitDepth")).and_then(Value::as_i64).unwrap_or(8),
                        input: if video.is_some() { input } else { None },
                    });
                    skip = 0.0;
                    cursor = ends;
                }
            }
            // A programme its rows do not fill ends on a slate, so the next starts on time.
            if cursor < end {
                clips.push(slate(cursor, end));
            }
        }
        clips.sort_by(|a, b| a.begins.total_cmp(&b.begins));
        (!clips.is_empty()).then_some(Playout { anchor: now as f64, first, clips, failed: Arc::default() })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn clip(begins: f64, ends: f64, url: &str, offset: f64) -> Clip {
        Clip { begins, ends, input: Some((url.to_string(), None)), offset, audio: true, hdr: false, interlaced: false, bit_depth: 8 }
    }

    #[test]
    fn runs_follow_the_clock_and_end_on_segment_boundaries() {
        // The FFmpeg-only proof's schedule: a 0-13 s, b 13-22.009 s, c 22.009-29.009 s, tuned at 4.
        let playout = Playout { failed: Arc::default(), anchor: 4.0, first: 2, clips: vec![clip(0.0, 13.0, "a", 0.0), clip(13.0, 22.009, "b", 0.0), clip(22.009, 29.009, "c", 0.0)] };
        // Segment 2 airs at 4: a from 4 s, to the boundary after 13 (segment 7, at 14).
        let run = playout.run(2, 2, 4.0).unwrap();
        assert_eq!((run.input.unwrap().0.as_str(), run.seek, run.take), ("a", 4.0, 10.0));
        // The run ended at segment 7, which airs at 14: b from 1 s, to the boundary at 24.
        let run = playout.run(7, 2, 14.0).unwrap();
        assert_eq!(run.input.unwrap().0, "b");
        assert!((run.seek - 1.0).abs() < 1e-9);
        assert_eq!(run.take, 10.0);
        let run = playout.run(12, 2, 24.0).unwrap();
        assert_eq!(run.input.unwrap().0, "c");
        assert!((run.seek - 1.991).abs() < 1e-9);
        assert_eq!(run.take, 6.0);
        // Past the last clip: nothing.
        assert!(playout.run(15, 2, 30.0).is_none());
    }

    #[test]
    fn a_clip_that_failed_is_black_for_the_rest_of_its_time() {
        let playout = Playout { failed: Arc::default(), anchor: 0.0, first: 0, clips: vec![clip(0.0, 10.0, "a", 0.0), clip(10.0, 20.0, "b", 0.0)] };
        playout.fail(2, 2);
        let run = playout.run(2, 2, 4.0).unwrap();
        assert_eq!((run.input, run.take), (None, 6.0));
        assert_eq!(playout.run(5, 2, 10.0).unwrap().input.unwrap().0, "b");
    }

    #[test]
    fn a_gap_is_a_slate_until_the_next_clip_and_a_lead_spends_no_burst() {
        let playout = Playout { failed: Arc::default(), anchor: 100.0, first: 0, clips: vec![clip(100.0, 103.0, "a", 30.0), clip(110.0, 200.0, "b", 0.0)] };
        let run = playout.run(0, 2, 100.0).unwrap();
        assert_eq!((run.seek, run.take, run.burst), (30.0, 4.0, BURST));
        // 104 is in the gap: a slate to the boundary at or after 110.
        let run = playout.run(2, 2, 104.0).unwrap();
        assert_eq!((run.input.clone(), run.take), (None, 6.0));
        // A run that starts 4 s ahead of the clock bursts only what makes its lead 6 s.
        let run = playout.run(5, 2, 106.0).unwrap();
        assert_eq!(run.burst, BURST - 4.0);
        let run = playout.run(5, 2, 100.0).unwrap();
        assert_eq!(run.burst, 0.0);
    }
}
