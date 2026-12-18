// anywidget front end for the drag-and-drop photometry dashboard.
//
// Four widget classes share this one module, dispatched on the `_role`
// model trait: the folder drop zone that streams FITS frames to the
// kernel, a "download zip" button, the tester-report opt-in box that
// confirms in a dialog before it ticks, and the telescope chooser's
// settings memory (localStorage), which shows nothing. Plain ESM, no build step, no
// module-level DOM access, so this file can be imported directly by
// `node --test` as well as by anywidget in the browser.

/**
 * True for FITS file names (.fit/.fits/.fts, case-insensitive), with a
 * non-empty stem. Rejects macOS AppleDouble resource-fork shadow files
 * (`._foo.fits`) that riding along on a dropped folder would otherwise
 * get uploaded as bogus "frames".
 */
export function isFitsName(name) {
  if (typeof name !== 'string' || name.length === 0) return false;
  if (name.startsWith('._')) return false;
  const match = /^(.+)\.(fits|fit|fts)$/i.exec(name);
  return match !== null && match[1].length > 0;
}

function stripLeadingSlash(fullPath) {
  return fullPath.startsWith('/') ? fullPath.slice(1) : fullPath;
}

function basename(path) {
  const idx = path.lastIndexOf('/');
  return idx === -1 ? path : path.slice(idx + 1);
}

// The folder a path sits in. Loose files count as having an empty
// top-level folder, which the kernel treats as no folder at all.
function topFolder(path) {
  return path.includes('/') ? path.split('/')[0] : '';
}

// The file name without its last extension, as the kernel's Path.stem
// gives it: each frame's results are saved as <stem>.star.
function stem(name) {
  return name.replace(/\.[^.]*$/, '');
}

/**
 * Sort comparator for { path, ... } entries, by path. Used to give both
 * upload sources (drag-and-drop's collectEntries and the folder-picker
 * <input>) the same deterministic order regardless of the (unspecified)
 * order the browser hands entries back in.
 */
export function byPath(a, b) {
  return a.path < b.path ? -1 : a.path > b.path ? 1 : 0;
}

/**
 * The run name to send as the manifest's `folder` for an already-validated
 * file list: the shared top-level folder of a folder drop/pick, or, for
 * loose files (paths with no '/'), the first file's name without its FITS
 * extension -- telescope file names usually carry the target, which a bare
 * "run" would not. validateFound guarantees the list is one or the other;
 * the list is sorted, so "first" is stable. The kernel sanitizes the name
 * and disambiguates repeats ("x", "x (1)", ...).
 */
export function manifestFolder(files) {
  if (files.length === 0) return undefined;
  return topFolder(files[0].path) || stem(files[0].path);
}

/**
 * Recursively walk an array of FileSystemEntry objects (as produced by
 * DataTransferItem.webkitGetAsEntry()) and resolve to a sorted array of
 * { path, file } for every FITS file found.
 */
export async function collectEntries(entries) {
  const found = [];

  async function walk(entry) {
    if (entry.isFile) {
      // Skip non-FITS files silently; the drop may contain logs, previews,
      // .DS_Store, etc. alongside the frames we actually want.
      if (!isFitsName(entry.name)) return;
      const file = await new Promise((resolve, reject) => {
        entry.file(resolve, reject);
      });
      found.push({ path: stripLeadingSlash(entry.fullPath), file });
      return;
    }

    if (entry.isDirectory) {
      const reader = entry.createReader();
      // Chromium's readEntries() returns at most 100 entries per call, so a
      // single call silently truncates large folders. The only documented
      // way to get the rest is to call it again on the SAME reader until it
      // returns an empty array.
      for (;;) {
        const batch = await new Promise((resolve, reject) => {
          reader.readEntries(resolve, reject);
        });
        if (batch.length === 0) break;
        for (const child of batch) {
          await walk(child);
        }
      }
    }
  }

  for (const entry of entries) {
    await walk(entry);
  }

  found.sort(byPath);
  return found;
}

/**
 * Split [0, size) into chunks of at most chunkBytes. A 0-byte file still
 * gets exactly one (empty) chunk so the upload protocol always sends at
 * least one 'chunk' message per file, keeping the manifest/chunk/file_done
 * sequence uniform for the kernel side regardless of file size.
 */
export function sliceChunks(size, chunkBytes) {
  if (chunkBytes <= 0) {
    throw new RangeError('chunkBytes must be > 0');
  }
  if (size === 0) {
    return [{ index: 0, start: 0, end: 0 }];
  }
  const chunks = [];
  let start = 0;
  let index = 0;
  while (start < size) {
    const end = Math.min(start + chunkBytes, size);
    chunks.push({ index, start, end });
    start = end;
    index += 1;
  }
  return chunks;
}

/**
 * Validate a sorted array of { path, file } (as produced by collectEntries
 * or the folder-picker <input>) and filter out 0-byte files before upload.
 * Pure and DOM-free so node can test it directly without a fake DOM.
 *
 * Returns { ok: false, message } to reject the whole drop/pick, or
 * { ok: true, files, emptyCount } with the (possibly narrowed) file list
 * to actually upload.
 */
export function validateFound(found) {
  // Two accepted shapes. Loose files ("file.fits", one path segment) come
  // from the file picker or from dragging files in. They can come from
  // several folders at once (a Finder search, or the Recents view in the
  // file dialog), so two of them can share a name; that is checked below,
  // after the empty files are dropped. A "simple folder" has
  // every FITS file exactly one level below the dropped/picked folder root
  // ("FolderName/file.fits"). Files with matching basenames in two
  // different subfolders would otherwise silently overwrite each other's
  // .star results downstream, because the kernel keys everything on the
  // basename alone -- a single flat folder makes that collision
  // structurally impossible. Subfolders with no FITS files in them are
  // harmless and never show up here: collectEntries only collects FITS
  // files, so an all-non-FITS subfolder contributes nothing.
  for (const { path } of found) {
    if (path.split('/').length > 2) {
      return {
        ok: false,
        message:
          `FITS files inside subfolders are not supported (e.g. ${path}) — ` +
          'drop a folder whose FITS files sit directly in it.',
      };
    }
  }

  // One folder, or only loose files: never a mix, never two folders. The
  // drop handler refuses those before walking anything, but the pickers
  // have no such chokepoint, so the rule is enforced here for all sources.
  if (found.some(({ path }) => topFolder(path) !== topFolder(found[0].path))) {
    return { ok: false, message: 'Drop one folder at a time, or only files.' };
  }

  // A 0-byte .fits is never a processable frame. Filter it out client-side
  // rather than sending it through the manifest/chunk/file_done protocol --
  // otherwise the (untested) empty-buffer path through the kernel comm only
  // ever gets exercised by a user's broken file, in production.
  const files = found.filter((f) => f.file.size > 0);
  const emptyCount = found.length - files.length;

  if (found.length > 0 && files.length === 0) {
    return { ok: false, message: 'All the FITS files you chose are empty (0 bytes).' };
  }

  // Two files with the same name (or a.fit beside a.fits) would save their
  // results to the same <stem>.star. The kernel refuses such a run too, but
  // only after the confirmation dialog; saying so here is sooner and names
  // the file plainly.
  const seen = new Map();
  for (const { path } of files) {
    const name = basename(path);
    const key = stem(name);
    if (seen.has(key)) {
      const other = seen.get(key);
      const which = other === name ? `two files named ${name}` : `${other} and ${name}`;
      return {
        ok: false,
        message: `You chose ${which}; their results would overwrite each other. Leave one out.`,
      };
    }
    seen.set(key, name);
  }

  return { ok: true, files, emptyCount };
}

// One timeout tier for every wait. The first frame of a run legitimately
// takes minutes: a ~39MB weights download, a Gaia cone search, and batch
// prep all happen before the first file_done, and all of that is slower
// still on a throttled background tab. With windowed sending (see
// startUpload) acks share this tier too -- an ack now legitimately arrives
// a whole frame's compute (or that first-frame setup) after its chunk went
// out, so the old fast transport-only tier would cancel healthy runs.
const KERNEL_TIMEOUT_MS = 600_000;

// How many files may have their file_done outstanding before the sender
// waits. 2 = the frame the kernel is computing plus the one file queued
// behind it: the sender stays exactly one file ahead, the kernel's unread
// backlog stays bounded to about one file's bytes, and every pending
// timeout above spans at most a frame or two rather than a whole run.
const DONE_LOOKAHEAD = 2;

// A refused manifest still has chunks racing behind it on the wire (the
// windowed sender does not wait for a manifest ack), and each of those
// bounces back as its own kernel `error` ("no active run to receive
// chunks"). Only the first error of a run carries the reason it actually
// died; the echoes behind it would overwrite the status line. The latch
// keeps the first and swallows the rest; startUpload re-arms it when the
// next run's manifest goes out.
//
// The latch also holds that first error, because rejecting the pending
// waiters is not enough to reach the upload loop. The refusal can land
// while the loop is still reading its first chunk, before it has
// registered any waiter at all (issue #11): with nobody to reject, the
// loop would carry on sending chunks for a run the kernel never seeded,
// every echo those draw is swallowed here, and nothing unwinds it until
// an ack watchdog fires ten minutes later. So the loop's rethrow() asks
// the latch for the first error as well as its own failure slot.
export function makeErrorLatch() {
  let tripped = false;
  let first = null;
  return {
    arm() {
      tripped = false;
      first = null;
    },
    // Returns true for the first error of a run (the caller should act on
    // it) and false for every echo after it. `err` is kept for error().
    trip(err) {
      if (tripped) return false;
      tripped = true;
      first = err || null;
      return true;
    },
    // The error that tripped the latch this run, or null if none has.
    error() {
      return first;
    },
  };
}

// The `cancel` the upload loop's three failure paths send the kernel:
// `reason` is "timeout" (a waitFor watchdog), "error" (a kernel `error`
// reply) or "upload" (the loop itself died), and `message` is the text the
// status line shows after "Error: " for that failure -- for "error", the
// kernel's own exception text. The kernel ends the run as failed and
// passes both to the tester report's on_end hook, where
// feedback_report.clean_failure makes them fit the schema's run.failure
// (one line, URLs redacted, 300 characters). The cleaning is done there,
// not here, so the text rules have one implementation (the one the skip
// reasons already use), which the host tests check against the schema and
// the preview shows. Nothing here trims: the comm is local.
export function cancelMessage(reason, text) {
  return { type: 'cancel', reason, message: text == null ? '' : String(text) };
}

// What the status line shows after "Error: " for a failure the upload loop
// caught, and what its cancel then carries.
export function errorText(err) {
  return err && err.message ? err.message : String(err);
}

// One upload's first-failure slot. Waiters the loop is not currently
// awaiting must never reject unobserved (that's an unhandled rejection and
// a lost error), so every stored waiter goes through guard(): it records
// the first failure and swallows the rest. rethrow() surfaces it at the
// next point the loop can act on it. A kernel error reaches the slot only
// through a rejected waiter, and there may be none registered yet when it
// arrives (a manifest refused during the first chunk read, issue #11), so
// rethrow() also consults the latch, which keeps the first kernel error of
// the run whether or not anyone was waiting. Exported so that contract can
// be tested without the DOM-bound loop around it; startUpload makes a
// fresh one per run, after re-arming the latch.
export function makeRunFailure(latch) {
  let failure = null;
  return {
    guard(promise) {
      return promise.catch((err) => {
        if (!failure) failure = err;
      });
    },
    rethrow() {
      const err = failure || latch.error();
      if (err) throw err;
    },
  };
}

// ---------------------------------------------------------------------
// Tab-visibility warnings (issue #9)
//
// Chrome throttles a hidden tab's main thread, and every widget-comm
// message is brokered there, so a run slows by `slowdown_factor` (a synced
// trait; one Python constant behind it) while the tab is hidden. The
// helpers below are DOM-free so node can test them; renderDropZone wires
// them to the dialog, the toast, document.title and visibilitychange.
// ---------------------------------------------------------------------

// Versioned so a future change to what the dialog says can re-show it to
// people who ticked "Don't show this again" on the old wording.
export const SKIP_TAB_WARNING_KEY = 'browser-photom:dashboard:skip-tab-warning:v1';

/** One-line warning used for the dialog heading and the toast. */
export function tabWarningText(factor) {
  return `Keep this tab visible — hiding it slows the run ~${factor}×.`;
}

/**
 * document.title while the tab is hidden mid-run: the warning first (tab
 * strips truncate from the right), then the original title so the tab is
 * still recognisable. No dangling separator when there is no original.
 */
export function hiddenTitle(original, factor) {
  const warning = `⚠ Slowed ~${factor}× – switch back`;
  return original ? `${warning} · ${original}` : warning;
}

/**
 * Whether the dialog closed via the start button. MDN does not define
 * returnValue after Esc (the caller resets it to '' before every
 * showModal()), so only the start button's own value counts.
 */
export function dialogChoseStart(returnValue) {
  return returnValue === 'start';
}

/**
 * Heuristic for "the pointer left the page": a document-level mouseout
 * whose relatedTarget is null went to no element at all. Not a documented
 * guarantee (MDN does not specify viewport exit), which is why it only
 * drives a one-time hint.
 */
export function isViewportExit(ev) {
  return Boolean(ev) && ev.relatedTarget == null;
}

/**
 * Whether the user asked not to see the pre-run dialog again. localStorage
 * can be missing or throw SecurityError (site data blocked), and either
 * way the answer is "show the dialog".
 */
export function readSkipTabWarning(storage) {
  try {
    return Boolean(storage) && storage.getItem(SKIP_TAB_WARNING_KEY) === '1';
  } catch (err) {
    return false;
  }
}

/** Save (true) or clear (false) the skip flag; returns whether it stuck. */
export function writeSkipTabWarning(storage, value) {
  if (!storage) return false;
  try {
    if (value) storage.setItem(SKIP_TAB_WARNING_KEY, '1');
    else storage.removeItem(SKIP_TAB_WARNING_KEY);
    return true;
  } catch (err) {
    return false;
  }
}

// The telescope chooser's remembered settings (`SettingsStore` in
// dropzone.py): the last telescope, the observer code, and each
// telescope's site values, as one JSON object.
export const SCOPE_SETTINGS_KEY = 'browser-photom:dashboard:scope-settings:v1';

/**
 * The saved settings object, or {} when there is none, storage is missing
 * or throws, or what is saved is not a JSON object.
 */
export function readScopeSettings(storage) {
  try {
    if (!storage) return {};
    const raw = storage.getItem(SCOPE_SETTINGS_KEY);
    if (!raw) return {};
    const value = JSON.parse(raw);
    return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
  } catch (err) {
    return {};
  }
}

/** Save the settings object; returns whether it stuck. */
export function writeScopeSettings(storage, settings) {
  if (!storage) return false;
  try {
    storage.setItem(SCOPE_SETTINGS_KEY, JSON.stringify(settings ?? {}));
    return true;
  } catch (err) {
    return false;
  }
}

// Merely touching window.localStorage can throw SecurityError when site
// data is blocked; the read/write helpers then see null and fall back.
function windowStorage() {
  try {
    return window.localStorage;
  } catch (err) {
    return null;
  }
}

/**
 * Run-scoped hidden-tab bookkeeping, fed wall-clock readings by the caller
 * (Date.now(), not performance.now(), which may not advance through a
 * macOS sleep). Separate from the drop zone's `uploading` flag, which is
 * also true while a folder is being enumerated and while the dialog is
 * open -- neither of those is a run the kernel is working on.
 *
 * - start(now, hiddenNow): a run began; resets the frame count and the
 *   pointer nudge, and opens a hidden interval at once if the tab is
 *   already hidden. Returns whether it did (so the caller can retitle).
 * - hide(now): opens an interval, only mid-run and only if not already
 *   hidden. Returns whether it did.
 * - fileDone(): counts a finished frame, only while hidden mid-run.
 * - stop(now): the run ended; an open interval is capped here, since the
 *   slowdown ended with the run, but is kept for show() to report.
 * - discard(): the kernel never accepted the run (the manifest was refused
 *   before any ack or file_done); forget it, open interval included, so
 *   time hidden during a refused drop is never reported as an episode.
 * - show(now): the tab is visible again; returns { hiddenMs, frames } for
 *   the episode (hiddenMs never negative) and clears it, or null.
 * - pointerLeft(): true at most once per run, and only while visible.
 */
export function makeTabWatch() {
  let running = false;
  let hiddenAt = null;
  let endAt = null;
  let frames = 0;
  let nudged = false;

  return {
    start(nowMs, hiddenNow) {
      running = true;
      frames = 0;
      nudged = false;
      endAt = null;
      hiddenAt = hiddenNow ? nowMs : null;
      return Boolean(hiddenNow);
    },
    stop(nowMs) {
      if (!running) return;
      running = false;
      if (hiddenAt !== null) endAt = nowMs;
    },
    discard() {
      running = false;
      hiddenAt = null;
      endAt = null;
      frames = 0;
    },
    hide(nowMs) {
      if (!running || hiddenAt !== null) return false;
      hiddenAt = nowMs;
      endAt = null;
      return true;
    },
    fileDone() {
      if (running && hiddenAt !== null) frames += 1;
    },
    show(nowMs) {
      if (hiddenAt === null) return null;
      const end = endAt === null ? nowMs : endAt;
      const episode = { hiddenMs: Math.max(0, Math.round(end - hiddenAt)), frames };
      hiddenAt = null;
      endAt = null;
      frames = 0;
      return episode;
    },
    pointerLeft() {
      if (!running || hiddenAt !== null || nudged) return false;
      nudged = true;
      return true;
    },
  };
}

// ---------------------------------------------------------------------
// Opt-in tester reports (docs/dashboard.md §11, docs/feedback-deploy.md)
//
// The kernel builds the rows and the header (content/feedback_report.py)
// and pushes them here as report_start / report_row / report_end, each
// carrying the whole current header. This side owns the buffer and does
// all the sending, because only the page can: the kernel is a web worker
// (no sendBeacon), and a report has to outlive a crashed kernel or a
// closed tab, which the kernel cannot see. Rows go out every
// REPORT_ROWS_PER_CHUNK as a fetch(keepalive); the run's end sends a
// `final` chunk; `pagehide` mid-run sends one with sendBeacon and outcome
// "page_closed". Every failure is swallowed and counted: reporting must
// never break or slow a run. DOM-free, with fetch/sendBeacon injected, so
// node can test it.
// ---------------------------------------------------------------------

// Rows per POST. feedback_report.ROWS_PER_CHUNK is the Python copy (the
// preview uses it); the schema allows 50.
export const REPORT_ROWS_PER_CHUNK = 25;

// Rows per POST while the tab is hidden, where the browser may freeze or
// discard the page with no pagehide and take the buffer with it (subject to
// the spacing below).
export const REPORT_HIDDEN_FLUSH_ROWS = 5;

// Minimum spacing between those short hidden-tab flushes. Frames that fail
// at once (a pipeline setup that did not work, a folder bandaid cannot
// read) arrive several a second, and 5-row chunks at that rate would pass
// the worker's 60-a-minute limit inside a minute and lose rows to 429s.
// Spaced like this a hidden run sends at most 30 short chunks a minute.
// The 25-row cap still applies on top and is not spaced, so a run that
// produces rows faster than 25 a second for a whole minute can still
// exceed 60 POSTs a minute and lose the overflow to 429s. That is over
// 1,500 rows in the minute, each with its file uploaded first (the page
// filters 0-byte files before the manifest goes out): a folder of over
// 1,500 files that cost almost nothing each (tiny unreadable files, or
// small ones after the setup-failure latch). A 350-frame run is at most
// 14 full chunks and cannot get there, hidden or not.
export const REPORT_HIDDEN_FLUSH_MIN_MS = 2000;

// The browser's budget for keepalive requests: per the Fetch and Beacon
// specs, fetch(keepalive) bodies and sendBeacon payloads in flight at once
// share 64 KiB per page, and one that would go over is refused (fetch
// rejects, sendBeacon returns false). An engine that counts beacons on
// their own only makes the reserve below more generous than it need be.
export const KEEPALIVE_QUOTA_BYTES = 64 * 1024;

// Per-body byte cap: half the quota, less a margin, so that one keepalive
// POST still in flight when the tab closes leaves room for the pagehide
// beacon. `post` also stops using keepalive once the in-flight bytes plus
// a body would eat into that reserve (see there). A body over the cap is
// split by rows. The worker accepts up to the full 64 KiB.
export const REPORT_MAX_BYTES = 32_000;

// The schema's seq maximum. A run long enough to reach it (~25,000 frames)
// stops reporting rather than sending chunks the worker rejects; each body
// that would have gone out is counted as failed, so the status line and
// the pull script's "no-final" flag both tell the truth about it.
export const REPORT_MAX_SEQ = 999;
// The schema's run.hidden_ms maximum (~11.6 days). Wall-clock time, so a
// laptop asleep for a fortnight, or a clock jump, must not make every later
// chunk invalid.
export const REPORT_MAX_HIDDEN_MS = 1_000_000_000;

/**
 * One POST body, assembled exactly as feedback_report.build_chunk does it:
 * the header the kernel sent, then seq/final/rows, with run.outcome and
 * run.hidden_ms overridden when given. run.failure (the kernel puts it in
 * a failed run's report_end header, already cleaned) is kept only on a
 * final chunk whose outcome is "failed", and dropped from every other
 * chunk: the non-final parts of a split final, a report closed as
 * "cancelled" or "page_closed". The Python tests validate that shape
 * against the schema; the JS tests pin that this matches it.
 */
export function buildReportChunk(header, rows, seq, final, outcome, hiddenMs) {
  const run = { ...header.run };
  if (outcome != null) run.outcome = outcome;
  if (hiddenMs != null) run.hidden_ms = hiddenMs;
  if (!(final && run.outcome === 'failed')) delete run.failure;
  return { ...header, run, seq, final: Boolean(final), rows: [...rows] };
}

function byteLength(text) {
  return new TextEncoder().encode(text).length;
}

/**
 * Serialised bodies for `rows`, starting at sequence number `seq`, each at
 * most `maxBytes`. Normally one body; a body over the cap is split in half
 * by rows (recursively), every part but the last non-final. A single row
 * that alone is over the cap is dropped (the schema's limits make one
 * impossible in practice). Returns [{ seq, body }].
 */
export function reportBodies(header, rows, seq, final, outcome, hiddenMs, maxBytes = REPORT_MAX_BYTES) {
  const out = [];
  function emit(part, isFinal) {
    const body = JSON.stringify(
      buildReportChunk(header, part, seq + out.length, isFinal, isFinal ? outcome : null, hiddenMs)
    );
    if (byteLength(body) <= maxBytes) {
      out.push({ seq: seq + out.length, body });
      return;
    }
    if (part.length > 1) {
      const mid = Math.ceil(part.length / 2);
      emit(part.slice(0, mid), false);
      emit(part.slice(mid), isFinal);
      return;
    }
    if (part.length === 1) {
      emit([], isFinal);
    }
    // An empty chunk over the cap: nothing smaller to send.
  }
  emit(rows, final);
  return out;
}

/**
 * Run-scoped report buffer and sender.
 *
 * - start(url, header, nowMs, hiddenNow): the kernel accepted a run it is
 *   reporting. A previous report still open is finished as "cancelled".
 * - row(row, header): buffer one row; send a chunk every rowsPerChunk
 *   (every hiddenFlushRows while the tab is hidden).
 * - end(outcome, header): send the final chunk ("done"/"cancelled",
 *   "failed" when the run died -- the kernel's header then carries
 *   run.failure, which goes on this chunk only -- or "report_error" when
 *   the kernel's own reporting broke mid-run).
 * - pageClosed(nowMs, persisted): the page is going away mid-run; send the
 *   final chunk by beacon with outcome "page_closed". With `persisted` (the
 *   page is entering the back/forward cache, not closing) POST the
 *   buffered rows as a non-final chunk, with keepalive, and stay open.
 * - hide(nowMs) / show(nowMs): tab visibility, for run.hidden_ms. hide()
 *   also POSTs the buffered rows: a hidden tab can be frozen or discarded
 *   by the browser without any pagehide, and rows still in the buffer
 *   then would be gone.
 * - counts(): { sent, failed } POSTs of the current run so far.
 *
 * `fetchFn(url, init)` and `beaconFn(url, body)` are injected; `onStatus`
 * gets `{ sent, failed, report_id, last_http }` after every settled POST:
 * the counts, the id of the report they belong to (the kernel matches it
 * against the run it is reporting, since a POST of the previous run can
 * settle after the next has started), and the HTTP status of the most
 * recent failed POST the server answered (null when the last failure got
 * no answer at all), so the status line can say whether the server is
 * refusing reports or cannot be reached. Nothing here throws.
 */
export function makeReporter({ fetchFn, beaconFn, onStatus, rowsPerChunk = REPORT_ROWS_PER_CHUNK, hiddenFlushRows = REPORT_HIDDEN_FLUSH_ROWS, hiddenFlushMinMs = REPORT_HIDDEN_FLUSH_MIN_MS, maxBytes = REPORT_MAX_BYTES, quotaBytes = KEEPALIVE_QUOTA_BYTES } = {}) {
  let url = '';
  let header = null;
  let active = false;
  let rows = [];
  let seq = 0;
  let hiddenTotal = 0;
  let hiddenAt = null;
  let lastFlushMs = -Infinity;
  let sent = 0;
  let failed = 0;
  // Which run the counts belong to: a POST settles whenever the network
  // lets it, and one from the previous run must not land in this run's
  // "N reports sent" line. The report_id goes out with every status so the
  // kernel can tell as well: it marks the new run before this side has
  // seen the report_start, and a count landing in that gap is the old
  // run's.
  let run = 0;
  let reportId = null;
  let lastHttp = null;
  // Bytes of keepalive bodies this reporter has in flight, by its own
  // accounting (settled when the response arrives, which for a 204 is when
  // the browser lets the quota go too).
  let inflight = 0;

  function status() {
    try {
      if (onStatus) onStatus({ sent, failed, report_id: reportId, last_http: lastHttp });
    } catch (err) {
      // A status line is not worth an exception.
    }
  }

  function hiddenMs(nowMs) {
    const open = hiddenAt === null ? 0 : Math.max(0, nowMs - hiddenAt);
    const total = Math.min(REPORT_MAX_HIDDEN_MS, Math.round(hiddenTotal + open));
    return total > 0 ? total : null;
  }

  // `http` is the status of a refused POST (the server answered), or null
  // when there was no answer: a rejected fetch, a refused beacon, the seq
  // ceiling.
  function settle(ok, ofRun = run, http = null) {
    if (ofRun !== run) return;
    if (ok) {
      sent += 1;
    } else {
      failed += 1;
      lastHttp = http;
    }
    status();
  }

  function httpStatus(resp) {
    const code = resp && resp.status;
    return Number.isInteger(code) && code > 0 ? code : null;
  }

  function post(body) {
    const ofRun = run;
    const bytes = byteLength(body);
    // Reserve one body's worth of the keepalive quota for the pagehide
    // beacon: when this POST would leave less than that, send it without
    // keepalive instead. Such a POST dies with the page, but so would the
    // beacon the alternative starves, and the final chunk is the one that
    // says how the run ended.
    const keepalive = inflight + bytes <= quotaBytes - maxBytes;
    const init = { method: 'POST', body, keepalive, credentials: 'omit' };
    const attempt = (opts) => Promise.resolve().then(() => fetchFn(url, opts));
    if (keepalive) inflight += bytes;
    // Released once, whichever path settles first: the retry below runs
    // release() before the non-keepalive attempt and the final handlers
    // run it again, and subtracting twice would wipe out another
    // keepalive POST's share and let a later one past the reserve.
    let held = keepalive;
    const release = () => {
      if (!held) return;
      held = false;
      inflight = Math.max(0, inflight - bytes);
    };
    // The browser's own accounting may differ from ours (another keepalive
    // sender on the page), so a keepalive fetch can still reject at once;
    // one retry without keepalive covers that and a transient network blip.
    attempt(init)
      .catch(() => {
        release();
        return attempt({ ...init, keepalive: false });
      })
      .then((resp) => {
        release();
        const ok = Boolean(resp && resp.ok);
        settle(ok, ofRun, ok ? null : httpStatus(resp));
      }, () => { release(); settle(false, ofRun, null); });
  }

  function beacon(body) {
    let ok = false;
    try {
      ok = Boolean(beaconFn && beaconFn(url, body));
    } catch (err) {
      ok = false;
    }
    settle(ok);
  }

  function flush(final, outcome, nowMs, viaBeacon) {
    const batch = rows;
    rows = [];
    if (typeof nowMs === 'number') lastFlushMs = nowMs;
    if (!url || !header) return;
    const bodies = reportBodies(header, batch, seq, final, outcome, hiddenMs(nowMs), maxBytes);
    for (const { seq: s, body } of bodies) {
      if (s > REPORT_MAX_SEQ) settle(false);
      else if (viaBeacon) beacon(body);
      else post(body);
    }
    seq += bodies.length;
  }

  // Would `candidate` go out as one body under the current header, however
  // it ends up being flushed? Sized as the largest body the same rows can
  // become: a final chunk with the longest outcome string the schema has
  // and a hidden_ms grown to its 10-digit maximum. Not run.failure: only
  // the kernel's report_end brings one, and that final goes out by
  // fetch, where reportBodies splits a body the failure pushed over the
  // cap; the pagehide beacon this sizing protects is "page_closed" and
  // never carries it.
  function fits(candidate, nowMs) {
    try {
      const body = JSON.stringify(
        buildReportChunk(header, candidate, seq, true, 'report_error', REPORT_MAX_HIDDEN_MS)
      );
      return byteLength(body) <= maxBytes;
    } catch (err) {
      return true;
    }
  }

  function finish(outcome, nowMs, viaBeacon) {
    if (!active) return;
    active = false;
    try {
      flush(true, outcome, nowMs, viaBeacon);
    } catch (err) {
      // Swallowed: see the section comment.
    }
  }

  return {
    start(newUrl, newHeader, nowMs, hiddenNow) {
      if (active) finish('cancelled', nowMs, false);
      url = typeof newUrl === 'string' ? newUrl : '';
      header = newHeader || null;
      active = Boolean(url && header);
      rows = [];
      seq = 0;
      hiddenTotal = 0;
      hiddenAt = hiddenNow ? nowMs : null;
      lastFlushMs = typeof nowMs === 'number' ? nowMs : -Infinity;
      // The status line reads "N reports sent" for *this* run (the view
      // clears it at each start), so the counts start over too, and a POST
      // of the previous run still in flight settles into nothing.
      run += 1;
      sent = 0;
      failed = 0;
      lastHttp = null;
      reportId = header && typeof header.report_id === 'string' ? header.report_id : null;
    },
    row(row, newHeader, nowMs) {
      if (!active) return;
      if (newHeader) header = newHeader;
      // The buffer is kept to what one body can carry, so a pagehide flush
      // is a single beacon: beacons and keepalive fetches share one 64 KB
      // in-flight budget per page, and two bodies queued back to back on
      // pagehide would lose the second. Rows are at most ~3 KB (4-byte
      // characters throughout) so this only ever triggers on hostile-size
      // input; reportBodies' split stays as the fallback (a header that
      // grew by a long comment between here and the flush).
      if (rows.length > 0 && !fits([...rows, row], nowMs)) {
        try {
          flush(false, null, nowMs, false);
        } catch (err) {
          // Swallowed.
        }
      }
      rows.push(row);
      // A hidden tab is the dashboard's normal case (the run goes on in
      // the background) and the one the browser may freeze or discard
      // without a pagehide, so while hidden the buffer is kept short:
      // hide() sent what was there when the tab went dark, and this keeps
      // the window after it to a few rows, at most one short chunk every
      // REPORT_HIDDEN_FLUSH_MIN_MS. A 350-frame run hidden throughout at
      // background frame rates (12-14 s a frame, over an hour in all) is
      // ~70 POSTs, one per 5 frames, instead of
      // ~15; one whose frames fail several a second goes out 25 rows at a
      // time, so neither passes the worker's 60-a-minute limit (only a
      // burst above 25 rows a second could, see REPORT_HIDDEN_FLUSH_MIN_MS).
      const shortDue = hiddenAt !== null && rows.length >= hiddenFlushRows
        && nowMs - lastFlushMs >= hiddenFlushMinMs;
      if (rows.length >= rowsPerChunk || shortDue) {
        try {
          flush(false, null, nowMs, false);
        } catch (err) {
          // Swallowed.
        }
      }
    },
    end(outcome, newHeader, nowMs) {
      if (newHeader && active) header = newHeader;
      // "failed" is the run dying on an error (the upload loop's cancel
      // carries a reason); "report_error" is the kernel closing the report
      // because its own reporting failed mid-run; anything else unknown is
      // a finished run.
      const known = outcome === 'cancelled' || outcome === 'failed' || outcome === 'report_error';
      finish(known ? outcome : 'done', nowMs, false);
    },
    pageClosed(nowMs, persisted) {
      // pagehide with `persisted` is the page going into the back/forward
      // cache, from which it may come back with the run still going: send
      // what is buffered as an ordinary chunk and keep the report open. If
      // the page is evicted instead, the report simply has no final chunk,
      // which the pull script flags as "no-final".
      if (persisted) {
        // Nothing buffered (hide() usually ran first and sent it): no
        // empty chunk, which would cost a seq, an object and a rate-limit
        // slot for every back/forward-cache entry.
        if (!active || rows.length === 0) return;
        // A keepalive POST, like hide(), not a beacon: it outlives the page
        // the same way, and it is counted in `inflight`, so if the page
        // comes back while it is still pending the next POST sees it and
        // leaves the closing beacon its reserve (a beacon is invisible to
        // our accounting, and a pending one plus one keepalive POST would
        // leave the final chunk no room).
        try {
          flush(false, null, nowMs, false);
        } catch (err) {
          // Swallowed: see the section comment.
        }
        return;
      }
      finish('page_closed', nowMs, true);
    },
    hide(nowMs) {
      if (!active) return;
      if (hiddenAt === null) hiddenAt = nowMs;
      // A background tab may be frozen or discarded with no pagehide at
      // all (Chrome's memory saver, phones), taking the buffer with it: get
      // the buffered rows out now, as an ordinary keepalive POST (which
      // survives a discard; a beacon could be refused for quota and the
      // rows would be gone with it).
      if (rows.length > 0) {
        try {
          flush(false, null, nowMs, false);
        } catch (err) {
          // Swallowed.
        }
      }
    },
    show(nowMs) {
      if (hiddenAt === null) return;
      hiddenTotal += Math.max(0, nowMs - hiddenAt);
      hiddenAt = null;
    },
    isActive() {
      return active;
    },
    counts() {
      return { sent, failed };
    },
  };
}

/**
 * Route one kernel message to the reporter. Returns true when it was a
 * report message (handled or deliberately ignored), false otherwise.
 */
export function handleReportMessage(reporter, url, msg, nowMs, hiddenNow) {
  if (!msg || typeof msg.type !== 'string' || !msg.type.startsWith('report_')) return false;
  if (msg.type === 'report_start') reporter.start(url, msg.header, nowMs, hiddenNow);
  else if (msg.type === 'report_row') reporter.row(msg.row, msg.header, nowMs);
  else if (msg.type === 'report_end') reporter.end(msg.outcome, msg.header, nowMs);
  return true;
}

// One reporter per drop-zone *model*, not per view: anywidget calls
// initialize() once per model, and a model rendered twice must not send
// every row twice. The view's upload loop lets report_* messages fall
// through (no waiter predicate matches them), and the report_status
// messages sent back only feed the view's status line.
function initializeDropZone({ model }) {
  const ac = new AbortController();
  const listen = { signal: ac.signal };
  const reporter = makeReporter({
    fetchFn: (url, init) => globalThis.fetch(url, init),
    beaconFn: (url, body) => navigator.sendBeacon(url, body),
    onStatus: ({ sent, failed, report_id, last_http }) => {
      try {
        model.send({ type: 'report_status', report_id, sent, failed, last_http });
      } catch (err) {
        // The comm is gone (a crashed kernel); the page still reported.
      }
    },
  });
  function onMessage(msg) {
    try {
      handleReportMessage(
        reporter,
        model.get('feedback_url') || '',
        msg,
        Date.now(),
        document.visibilityState === 'hidden'
      );
    } catch (err) {
      // Never let reporting disturb the comm.
    }
  }
  model.on('msg:custom', onMessage);
  window.addEventListener('pagehide', (ev) => reporter.pageClosed(Date.now(), ev.persisted), listen);
  // Coming back from the back/forward cache: the spec fires
  // visibilitychange on reactivation too, but a pageshow with the page
  // visible costs nothing and keeps hidden_ms honest if an engine skips it.
  window.addEventListener('pageshow', () => {
    if (document.visibilityState === 'visible') reporter.show(Date.now());
  }, listen);
  // Chrome (only) says when it is about to freeze a hidden tab, and a frozen
  // tab can then be discarded with no further event: get the rows buffered
  // since the hide flush (up to 24 inside the 2 s gate) out first. hide()
  // is idempotent on the hidden clock.
  document.addEventListener('freeze', () => reporter.hide(Date.now()), listen);
  document.addEventListener(
    'visibilitychange',
    () => {
      if (document.visibilityState === 'hidden') reporter.hide(Date.now());
      else reporter.show(Date.now());
    },
    listen
  );
  return () => {
    // The model is being disposed (a kernel restart clears the widget
    // state) with a report possibly still open: close it as cancelled
    // rather than losing the buffered rows and leaving the report with no
    // final chunk. The page is still here, so an ordinary fetch will do.
    try {
      reporter.end('cancelled', null, Date.now());
    } catch (err) {
      // Swallowed: see the section comment.
    }
    ac.abort();
    model.off('msg:custom', onMessage);
  };
}

/**
 * Drop-zone widget: drag a folder of FITS frames in, stream them to the
 * kernel over the comm in chunk_bytes-sized pieces.
 */
// Fallback for `slowdown_factor` when the Python side predates the trait.
// The real value is the synced trait (one Python constant behind it); this
// is only what the copy says if that trait is missing.
const DEFAULT_SLOWDOWN_FACTOR = 7;

// How long the pointer-exit toast stays up if nobody dismisses it.
const TOAST_MS = 15_000;

function renderDropZone({ model, el, signal }) {
  el.innerHTML = '';

  // Every document-level listener this view adds hangs off this controller,
  // so cleanup (ours, or anywidget aborting the render `signal`) removes
  // them all at once -- a re-rendered view must not leave the old view's
  // visibilitychange handler retitling the page or sending episodes.
  const ac = new AbortController();
  if (signal) {
    if (signal.aborted) ac.abort();
    else signal.addEventListener('abort', () => ac.abort(), { once: true });
  }
  const listen = { signal: ac.signal };

  function slowdownFactor() {
    const f = model.get('slowdown_factor');
    return Number.isFinite(f) && f > 0 ? f : DEFAULT_SLOWDOWN_FACTOR;
  }

  // Merely touching window.localStorage can throw SecurityError when site
  // data is blocked; the read/write helpers then see null and fall back.
  function safeStorage() {
    try {
      return window.localStorage;
    } catch (err) {
      return null;
    }
  }

  const container = document.createElement('div');
  container.className = 'bp-drop';

  // Armed/disarmed/uploading glyph -- purely decorative, so it lives before
  // hintEl and inherits pointer-events:none like the other children (see
  // below). Its content comes from the `.bp-drop .bp-icon::before` /
  // `.bp-drop.armed .bp-icon::before` CSS rules, not from JS.
  const iconEl = document.createElement('span');
  iconEl.className = 'bp-icon';

  const hintEl = document.createElement('div');
  const statusEl = document.createElement('div');
  statusEl.style.marginTop = '0.5em';
  statusEl.style.fontSize = '0.9em';
  statusEl.style.minHeight = '1.2em';
  // Children must not take drag events of their own, or moving the pointer
  // from the hint onto the status line fires dragleave on the container and
  // the highlight flickers all the way through the drag. Enforced by the
  // `.bp-drop > *` rule in dropzone.css rather than per-element inline
  // styles here.

  container.appendChild(iconEl);
  container.appendChild(hintEl);
  container.appendChild(statusEl);
  el.appendChild(container);

  // Keyboard/touch-accessible alternative to the drag-only container above.
  // This is a SIBLING of the container, not a child of it -- the container's
  // children are pointer-events:none (see above) to stop dragleave flicker,
  // and a real button needs to receive click/keyboard events.
  const pickerRow = document.createElement('div');
  pickerRow.style.marginTop = '0.75em';
  pickerRow.style.textAlign = 'center';

  const pickerButton = document.createElement('button');
  pickerButton.type = 'button';
  pickerButton.textContent = '…or choose a folder';
  pickerButton.className = 'bp-btn';

  const pickerInput = document.createElement('input');
  pickerInput.type = 'file';
  pickerInput.webkitdirectory = true;
  pickerInput.multiple = true;
  pickerInput.style.display = 'none';

  // One <input> cannot pick both folders and files (webkitdirectory is
  // all-or-nothing), so individual files get their own button and input.
  const filesButton = document.createElement('button');
  filesButton.type = 'button';
  filesButton.textContent = '…or choose files';
  filesButton.className = 'bp-btn';
  filesButton.style.marginLeft = '0.5em';

  const filesInput = document.createElement('input');
  filesInput.type = 'file';
  filesInput.multiple = true;
  filesInput.accept = '.fit,.fits,.fts';
  filesInput.style.display = 'none';

  pickerRow.appendChild(pickerButton);
  pickerRow.appendChild(pickerInput);
  pickerRow.appendChild(filesButton);
  pickerRow.appendChild(filesInput);
  el.appendChild(pickerRow);

  // The only way back from "Don't show this again" (the flag is browser-
  // local, so Python cannot offer one). Shown only while there is a saved
  // skip to undo; paint() keeps that in step with the stored flag.
  const showAgainRow = document.createElement('div');
  showAgainRow.className = 'bp-show-warning';
  const showAgainButton = document.createElement('button');
  showAgainButton.type = 'button';
  showAgainButton.className = 'bp-btn secondary';
  showAgainButton.textContent = 'Show the tab warning again';
  showAgainButton.addEventListener('click', () => {
    writeSkipTabWarning(safeStorage(), false);
    paint();
  });
  showAgainRow.appendChild(showAgainButton);
  el.appendChild(showAgainRow);

  // Pre-run warning dialog (issue #9, item 1). Built once per view and
  // appended to `el` -- not to the container, whose children are
  // pointer-events:none -- so it is connected before showModal() (which
  // throws otherwise). It fires before the manifest, while Python still
  // shows this widget; during the run `el` is display:none.
  const dialog = document.createElement('dialog');
  dialog.className = 'bp-dialog';
  const dialogForm = document.createElement('form');
  dialogForm.method = 'dialog';
  const dialogHeading = document.createElement('h3');
  const dialogBody = document.createElement('p');
  // A dialog gets no accessible name from its content, so the heading and
  // body are wired in by id -- unique per view, since a view can be
  // re-rendered -- rather than a static aria-label, which would not track
  // the factor the heading is rebuilt with on every confirmRun().
  const dialogId = `bp-dialog-${Math.random().toString(36).slice(2, 10)}`;
  dialogHeading.id = `${dialogId}-title`;
  dialogBody.id = `${dialogId}-body`;
  dialog.setAttribute('aria-labelledby', dialogHeading.id);
  dialog.setAttribute('aria-describedby', dialogBody.id);
  const skipLabel = document.createElement('label');
  skipLabel.className = 'bp-dialog-skip';
  const skipBox = document.createElement('input');
  skipBox.type = 'checkbox';
  skipLabel.appendChild(skipBox);
  skipLabel.appendChild(document.createTextNode(' Don’t show this again'));
  const dialogActions = document.createElement('div');
  dialogActions.className = 'bp-dialog-actions';
  // Start first in DOM order and autofocused, so Enter starts the run.
  const startButton = document.createElement('button');
  startButton.type = 'submit';
  startButton.value = 'start';
  startButton.className = 'bp-btn primary';
  startButton.autofocus = true;
  startButton.textContent = 'Got it — start the run';
  const cancelButton = document.createElement('button');
  cancelButton.type = 'submit';
  cancelButton.value = 'cancel';
  cancelButton.className = 'bp-btn secondary';
  cancelButton.textContent = 'Cancel';
  dialogActions.appendChild(startButton);
  dialogActions.appendChild(cancelButton);
  dialogForm.appendChild(dialogHeading);
  dialogForm.appendChild(dialogBody);
  dialogForm.appendChild(skipLabel);
  dialogForm.appendChild(dialogActions);
  dialog.appendChild(dialogForm);
  el.appendChild(dialog);

  // A folder dropped on the backdrop lands on the dialog element; without
  // these the browser would navigate away to the dropped file.
  dialog.addEventListener('dragover', (ev) => {
    ev.preventDefault();
    if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'none';
  });
  dialog.addEventListener('drop', (ev) => ev.preventDefault());

  // Resolves true to go ahead with the run, false to leave the zone armed.
  // Only the start button's value counts as yes (dialogChoseStart): Esc,
  // Cancel and a cleanup abort are all no.
  function confirmRun() {
    if (readSkipTabWarning(safeStorage())) return Promise.resolve(true);
    if (ac.signal.aborted) return Promise.resolve(false);
    return new Promise((resolve) => {
      const factor = slowdownFactor();
      dialogHeading.textContent = tabWarningText(factor);
      dialogBody.textContent =
        'Your browser slows down pages it thinks you are not looking at. ' +
        'Every frame of the run passes through this tab, so switching to ' +
        'another tab, minimizing this window, or covering it completely with ' +
        `other windows makes the run take about ${factor}× as long. To use other ` +
        'tabs meanwhile, drag this tab into its own window first and keep that ' +
        'window at least partly visible.';
      skipBox.checked = false;
      // returnValue persists across closes and is undefined after Esc, so
      // it must be cleared before every showModal().
      dialog.returnValue = '';
      const finish = (go) => {
        dialog.removeEventListener('close', onClose);
        ac.signal.removeEventListener('abort', onAbort);
        resolve(go);
      };
      function onClose() {
        const go = dialogChoseStart(dialog.returnValue);
        if (go && skipBox.checked) writeSkipTabWarning(safeStorage(), true);
        finish(go);
      }
      function onAbort() {
        finish(false);
      }
      dialog.addEventListener('close', onClose);
      ac.signal.addEventListener('abort', onAbort);
      try {
        dialog.showModal();
      } catch (err) {
        // No dialog support, or not connected after all: run anyway. The
        // run-panel notice and the on-return banner still cover the user.
        finish(true);
      }
    });
  }

  // Run-scoped hidden-tab bookkeeping (see makeTabWatch).
  const watch = makeTabWatch();

  // document.title while hidden mid-run (issue #9, item 4). The original is
  // captured at hide time, and only put back if the title is still the one
  // we set -- anything else changed it since and owns it now.
  let savedTitle = null;
  let ourTitle = null;
  function applyHiddenTitle() {
    if (ourTitle !== null && document.title === ourTitle) return;
    savedTitle = document.title;
    document.title = hiddenTitle(savedTitle, slowdownFactor());
    // Read back: the title getter collapses whitespace.
    ourTitle = document.title;
  }
  function restoreTitle() {
    if (ourTitle === null) return;
    if (document.title === ourTitle) document.title = savedTitle;
    ourTitle = null;
    savedTitle = null;
  }

  // One-time pointer-exit toast (issue #9, item 3). It goes on
  // document.body, not `el`: Python hides this widget for the whole run.
  let toast = null;
  let toastTimer = null;
  function dismissToast() {
    clearTimeout(toastTimer);
    toastTimer = null;
    if (toast) {
      toast.remove();
      toast = null;
    }
  }
  function showToast() {
    dismissToast();
    toast = document.createElement('div');
    toast.className = 'bp-toast';
    toast.setAttribute('role', 'status');
    toast.setAttribute('aria-live', 'polite');
    const text = document.createElement('span');
    text.textContent = tabWarningText(slowdownFactor());
    const close = document.createElement('button');
    close.type = 'button';
    close.setAttribute('aria-label', 'Dismiss');
    close.textContent = '×';
    close.addEventListener('click', dismissToast);
    toast.appendChild(text);
    toast.appendChild(close);
    document.body.appendChild(toast);
    toastTimer = setTimeout(dismissToast, TOAST_MS);
  }

  // The kernel must never answer this with `error` (that would kill the
  // run -- see onCustomMessage), and a dead comm must not throw out of an
  // event handler either.
  function sendQuiet(content) {
    try {
      model.send(content);
    } catch (err) {
      // Comm is gone; the episode is only advisory.
    }
  }

  // Bubbling mouseout on document with no relatedTarget is the pointer
  // leaving the page (a heuristic -- see isViewportExit).
  document.addEventListener(
    'mouseout',
    (ev) => {
      if (!isViewportExit(ev) || !watch.pointerLeft()) return;
      showToast();
    },
    listen
  );

  // Hidden mid-run: retitle. Visible again: restore, and report the
  // episode -- even when the run ended while the tab was away, which is
  // the usual case (the kernel accepts it in any phase).
  document.addEventListener(
    'visibilitychange',
    () => {
      const now = Date.now();
      dismissToast();
      if (document.visibilityState === 'hidden') {
        if (watch.hide(now)) applyHiddenTitle();
        return;
      }
      restoreTitle();
      const episode = watch.show(now);
      if (episode) {
        sendQuiet({ type: 'hidden_episode', hidden_ms: episode.hiddenMs, frames: episode.frames });
      }
    },
    listen
  );

  // DOM state outside this view's own nodes, torn down however the view
  // goes away (our cleanup or anywidget's signal).
  ac.signal.addEventListener(
    'abort',
    () => {
      if (dialog.open) dialog.close();
      restoreTitle();
      dismissToast();
    },
    { once: true }
  );

  // Local upload-in-progress flag. This is NOT the `armed` model trait
  // (that one is driven by Python, from form validity upstream) — it's a
  // purely local guard so a second drop/pick can't interleave with an
  // upload already streaming to the single-threaded kernel.
  let uploading = false;

  const errorLatch = makeErrorLatch();

  function isArmed() {
    return model.get('armed') && !uploading;
  }

  function paint() {
    hintEl.textContent = model.get('hint');
    // `armed` (the model trait) and `busy` (uploading) are split out rather
    // than collapsed straight to isArmed(), because the drop zone has three
    // distinct looks, not two: disarmed, armed-idle, and armed-but-uploading
    // (see docs/dashboard.md §4). isArmed() itself still governs the drop/
    // click/highlight guards below -- only the classes painted here need the
    // finer distinction.
    const armed = model.get('armed');
    const busy = uploading;
    container.classList.toggle('armed', armed && !busy);
    container.classList.toggle('uploading', armed && busy);
    for (const button of [pickerButton, filesButton]) {
      button.disabled = !(armed && !busy);
      button.classList.toggle('secondary', armed && !busy);
    }
    container.setAttribute('aria-disabled', String(!(armed && !busy)));
    showAgainRow.hidden = !readSkipTabWarning(safeStorage());
  }
  paint();

  function setStatus(text) {
    statusEl.textContent = text || '';
  }

  function highlight(on) {
    if (!isArmed()) return;
    container.classList.toggle('hover', on);
  }

  // Waiters for kernel acks/completion messages, registered ONCE for the
  // life of this widget instance. A folder can contain thousands of chunks;
  // registering a fresh msg:custom listener per chunk would leak listeners
  // and slow the comm dispatch to a crawl over the course of an upload.
  const waiters = [];

  // Bumped at the start of every upload. A watchdog timer created during
  // run N must not cancel run N+1: the catch path below drains abandoned
  // waiters (settling clears their timers), and this counter is the
  // belt-and-braces for any timer that fires anyway.
  let runCounter = 0;

  // Whether the kernel has accepted the current run: set by the first ack
  // or file_done. A manifest it refuses (a stem collision, say) only ever
  // draws an `error`, and startUpload's finally uses this to tell the two
  // apart -- a refused run's tab watch is discarded, not capped.
  let accepted = false;

  // Each waiter times out on its own: a healthy kernel always acks or
  // finishes, so if it stops responding entirely (a wedged Pyodide worker,
  // a crashed tab) the upload loop must not hang forever. There is no retry
  // that un-wedges a dead wasm kernel from here, so a page reload really is
  // the recovery path -- the rejected error says so.
  function waitFor(predicate, timeoutMs, label) {
    return new Promise((resolve, reject) => {
      const waiter = { predicate, runId: runCounter };
      waiter.resolve = (msg) => {
        clearTimeout(waiter.timer);
        resolve(msg);
      };
      waiter.reject = (err) => {
        clearTimeout(waiter.timer);
        reject(err);
      };
      waiter.timer = setTimeout(() => {
        const idx = waiters.indexOf(waiter);
        if (idx !== -1) waiters.splice(idx, 1);
        // Tell the kernel the run is over, or it sits at "running" forever
        // waiting for chunks this loop has given up on sending -- but only
        // if this watchdog still belongs to the current run; a stale one
        // firing here must not cancel a healthy later upload.
        const err = new Error(`${label}: kernel not responding — reload the page to recover`);
        if (waiter.runId === runCounter) {
          try {
            // The same words the loop's catch puts in the status line.
            model.send(cancelMessage('timeout', err.message));
          } catch (sendErr) {
            // Comm is gone; the reject below still unwinds the loop, and
            // the status line it produces says reload is the recovery.
          }
        }
        reject(err);
      }, timeoutMs);
      waiters.push(waiter);
    });
  }

  function onCustomMessage(msg) {
    if (!msg) return;
    if (msg.type === 'error') {
      // First error wins: anything after it this run is an echo of the
      // same death (see makeErrorLatch) and must not overwrite the reason.
      // The latch keeps the error too, for the upload loop's rethrow():
      // there may be no waiter to reject yet if this landed during the
      // loop's first chunk read (issue #11).
      const text = msg.reason || 'unknown error';
      // Tagged, so the loop's catch can still label the cancel "error"
      // when no waiter was pending here and the catch is what sends it.
      const err = Object.assign(new Error(text), { fromKernel: true });
      if (!errorLatch.trip(err)) return;
      // No way to know which in-flight step a kernel-side error belongs
      // to, so fail every pending waiter and let the upload loop unwind.
      const pending = waiters.splice(0, waiters.length);
      for (const w of pending) w.reject(err);
      // Tell the kernel the run is over. Without this it would sit at
      // "running" forever waiting for files this loop is never going to
      // send, and the download button would never appear. With no waiter
      // pending the loop itself sends it, from its catch, once rethrow()
      // picks the error up from the latch.
      if (pending.length > 0) model.send(cancelMessage('error', text));
      setStatus(`Error: ${text}`);
      return;
    }
    // Frames finished while the tab is hidden, for the on-return banner.
    // Counted here, at arrival, so the count is taken at the real moment
    // the user comes back. Any other type no waiter wants (including
    // `hidden_episode_error`, deliberately not `error`) falls through the
    // loop below untouched and never trips the error latch.
    if (msg.type === 'ack' || msg.type === 'file_done') accepted = true;
    if (msg.type === 'file_done') watch.fileDone();
    for (let i = waiters.length - 1; i >= 0; i--) {
      if (waiters[i].predicate(msg)) {
        const [w] = waiters.splice(i, 1);
        w.resolve(msg);
      }
    }
  }
  model.on('msg:custom', onCustomMessage);

  // Shared by the drag-and-drop path and the folder-picker path. The kernel
  // is single-threaded and photometers a frame the moment its last chunk
  // arrives, so a sender that awaited every ack inline would sit idle for
  // the whole ~3.4s of each frame's compute. Sends are windowed instead:
  // the sender runs up to one file ahead of the kernel (DONE_LOOKAHEAD), so
  // the next file is read and queued while the current frame computes, and
  // acks are collected asynchronously -- they exist to catch a wedged
  // kernel (each carries a timeout that cancels the run), not to pace
  // individual chunks.
  async function startUpload(files, emptyCount) {
    uploading = true;
    paint();
    const skippedSuffix = emptyCount > 0 ? ` (skipped ${emptyCount} empty file(s))` : '';
    setStatus(`Uploading 0 / ${files.length}...${skippedSuffix}`);

    // A fresh run gets a fresh first-error slot; errors that raced in
    // after the previous run already failed stay swallowed. Bumping the
    // run counter first orphans any watchdog left over from the previous
    // run (see waitFor).
    runCounter += 1;
    accepted = false;
    errorLatch.arm();
    model.send({
      type: 'manifest',
      // validateFound has already enforced either a single shared top-level
      // folder or all loose files; loose files are named after the first one.
      folder: manifestFolder(files),
      files: files.map((f) => ({ name: basename(f.path), size: f.file.size })),
    });
    // The run is live from here (not from `uploading`, which also covers
    // folder enumeration and the dialog). A tab already hidden by now gets
    // no visibilitychange, so start() opens that interval itself. The
    // kernel has not accepted the manifest yet; if it never does, the
    // finally below discards whatever the watch recorded meanwhile.
    if (watch.start(Date.now(), document.visibilityState === 'hidden')) applyHiddenTitle();

    // First failure wins, whether it came through a guarded waiter or
    // straight from the kernel via the latch (see makeRunFailure).
    const { guard, rethrow } = makeRunFailure(errorLatch);

    // Acks are batched per file, not flattened across the whole run: a
    // file's acks all precede its file_done on the wire (kernel-side
    // ordering pinned by test_the_ack_precedes_the_file_done_it_belongs_to),
    // so the moment a pendingDone entry resolves, that file's whole ack
    // batch is already settled -- draining it here is free, not a new await
    // point that would re-serialize the upload. pendingAckBatches stays
    // parallel to pendingDone (one batch per outstanding file) and so shares
    // its DONE_LOOKAHEAD bound, instead of growing by one entry per chunk
    // for the entire run.
    const pendingAckBatches = [];
    const pendingDone = [];

    // The guards never reject, so this always completes; rethrow() after it
    // reports a real failure (including a timed-out ack) as soon as its
    // file's batch comes up for draining.
    async function drainAckBatch(batch) {
      while (batch.length > 0) await batch.shift();
    }

    try {
      for (let i = 0; i < files.length; i++) {
        while (pendingDone.length >= DONE_LOOKAHEAD) {
          await pendingDone.shift();
          rethrow();
          await drainAckBatch(pendingAckBatches.shift());
          rethrow();
        }
        const { path, file } = files[i];
        const name = basename(path);
        const chunks = sliceChunks(file.size, model.get('chunk_bytes'));
        const fileAcks = [];
        for (const c of chunks) {
          const buf = await file.slice(c.start, c.end).arrayBuffer();
          // A kernel error may have landed during the read -- a refused
          // manifest, typically -- with no waiter yet to carry it; the
          // latch has it (issue #11). Sending this chunk anyway would only
          // draw a "no active run" echo and leave the loop waiting on an
          // ack that never comes.
          rethrow();
          model.send(
            { type: 'chunk', name, index: c.index, nchunks: chunks.length },
            null,
            [buf]
          );
          fileAcks.push(
            guard(
              waitFor(
                (m) => m.type === 'ack' && m.name === name && m.index === c.index,
                KERNEL_TIMEOUT_MS,
                'ack'
              )
            )
          );
        }
        pendingAckBatches.push(fileAcks);
        pendingDone.push(
          guard(
            waitFor(
              (m) => m.type === 'file_done' && m.name === name,
              KERNEL_TIMEOUT_MS,
              'file_done'
            )
          )
        );
        setStatus(`Uploading ${i + 1} / ${files.length}...${skippedSuffix}`);
      }
      // Tail: files still in the window when the loop ends never got their
      // batch drained above, so drain what's left the same way.
      while (pendingDone.length > 0) {
        await pendingDone.shift();
        rethrow();
        await drainAckBatch(pendingAckBatches.shift());
        rethrow();
      }
      setStatus(`Uploaded ${files.length} file${files.length === 1 ? '' : 's'}.${skippedSuffix}`);
    } catch (err) {
      const text = errorText(err);
      setStatus(`Error: ${text}`);
      // Settle every waiter this loop abandoned (a kernel error already
      // drained them; a local failure -- a read error, one timed-out ack --
      // did not). Settling clears their 10-minute watchdog timers, so a
      // stale watchdog can't fire mid-next-run; every stored waiter is
      // guard()ed, so these rejections are observed, not unhandled.
      const abandoned = waiters.splice(0, waiters.length);
      for (const w of abandoned) w.reject(err);
      // Read errors (the file moved, permission lapsed), a dead comm, anything
      // -- the kernel has no other way to learn this loop died, and would sit
      // at "running" forever with the drop zone hidden and no download button.
      // `cancel` is idempotent, so the extra one sent when the kernel's own
      // error message is what unwound us is harmless.
      try {
        // A kernel error that landed with no waiter pending (issue #11's
        // window) unwinds the loop through rethrow(); it is still the
        // kernel's death, not an upload failure, and is labelled so.
        model.send(cancelMessage(err && err.fromKernel ? 'error' : 'upload', text));
      } catch (sendErr) {
        // Comm is gone; nothing left to tell it with. Reload is the only
        // recovery, and the status line above says so as well as it can.
      }
    } finally {
      // The slowdown ends with the run: cap any open hidden interval (it is
      // still reported on return) and drop the title and toast now. A run
      // the kernel refused never slowed anything, and its hidden time must
      // not land on the previous run's banner, so that one is discarded.
      if (accepted) watch.stop(Date.now());
      else watch.discard();
      restoreTitle();
      dismissToast();
      uploading = false;
      paint();
    }
  }

  // Shared tail of the drop and folder-picker paths, once each has its own
  // sorted { path, file } list in hand: reject an empty or invalid find,
  // otherwise hand the narrowed file list to startUpload.
  async function validateAndUpload(found) {
    if (found.length === 0) {
      setStatus('No FITS files (.fit/.fits/.fts) found in what you chose.');
      return;
    }

    const result = validateFound(found);
    if (!result.ok) {
      setStatus(result.message);
      return;
    }

    if (!(await confirmRun())) {
      setStatus('Run not started — drop or choose the folder or files again when you are ready.');
      return;
    }

    await startUpload(result.files, result.emptyCount);
  }

  container.addEventListener('dragenter', (ev) => {
    ev.preventDefault(); // required, or the browser navigates to the file
    ev.dataTransfer.dropEffect = 'copy';
    highlight(true);
  });

  container.addEventListener('dragover', (ev) => {
    ev.preventDefault();
    ev.dataTransfer.dropEffect = 'copy';
    highlight(true);
  });

  container.addEventListener('dragleave', () => {
    highlight(false);
  });

  container.addEventListener('drop', async (ev) => {
    ev.preventDefault();
    highlight(false);

    if (!isArmed()) {
      setStatus('Enter the observer code and site elevation first.');
      return;
    }

    // Claimed before the first await, not after enumeration: walking a folder
    // of hundreds of frames takes long enough that a second drop landing in
    // that window would otherwise pass isArmed() and start a concurrent
    // upload, and the kernel resets its assembler on every manifest -- which
    // would pull the first run's state out from under it.
    uploading = true;
    paint();
    try {
      const entries = [...ev.dataTransfer.items]
        .filter((item) => item.kind === 'file')
        .map((item) => item.webkitGetAsEntry())
        .filter(Boolean);

      // Nothing usable was dropped (dragged text/image, or every
      // webkitGetAsEntry() came back null): say so here, before the
      // folder/file checks below.
      if (entries.length === 0) {
        setStatus('Nothing usable was dropped — drag a folder or some FITS files.');
        return;
      }

      // One folder, or any number of loose files. Two folders could each
      // hold a file of the same name, whose results would overwrite each
      // other. Refused here, before the folder is walked; validateFound
      // would refuse it too, but only after reading every file.
      if (entries.length > 1 && entries.some((entry) => entry.isDirectory)) {
        setStatus('Drop one folder at a time, or only files.');
        return;
      }

      let found;
      try {
        found = await collectEntries(entries);
      } catch (err) {
        setStatus(`Error reading the dropped files: ${err && err.message ? err.message : err}`);
        return;
      }

      await validateAndUpload(found);
    } finally {
      // startUpload clears this too, but the guards above return before it
      // ever runs -- without this a rejected drop would leave the zone
      // dimmed and dead until reload.
      uploading = false;
      paint();
    }
  });

  function openPicker(input) {
    if (!isArmed()) {
      setStatus('Enter the observer code and site elevation first.');
      return;
    }
    input.click();
  }

  // Shared by the folder and files pickers. A folder pick gives each file a
  // "Folder/name.fits" webkitRelativePath; a files pick leaves it empty, so
  // the bare name makes a loose one-segment path.
  async function handlePicked(input) {
    // Same claim as the drop handler: the dialog in validateAndUpload is an
    // await point, and a drop landing behind it must not start a second run.
    uploading = true;
    paint();
    try {
      const found = [...input.files]
        .map((file) => ({ path: file.webkitRelativePath || file.name, file }))
        .filter((f) => isFitsName(basename(f.path)))
        .sort(byPath);
      // Let the same folder or files be picked again later (e.g. after fixing them).
      input.value = '';

      await validateAndUpload(found);
    } finally {
      uploading = false;
      paint();
    }
  }

  pickerButton.addEventListener('click', () => openPicker(pickerInput));
  filesButton.addEventListener('click', () => openPicker(filesInput));
  pickerInput.addEventListener('change', () => handlePicked(pickerInput));
  filesInput.addEventListener('change', () => handlePicked(filesInput));

  model.on('change:armed', paint);
  model.on('change:hint', paint);

  return () => {
    // Removes the document listeners and, via the abort handler above,
    // closes an open dialog (resolving confirmRun to false), restores the
    // title and removes the toast.
    ac.abort();
    model.off('msg:custom', onCustomMessage);
    model.off('change:armed', paint);
    model.off('change:hint', paint);
  };
}

/**
 * Which run the chooser should show after the runs list changes.
 *
 * `previous` survives only when the *user* picked it (and it is still in the
 * list); otherwise the newest run wins. The select always carries a value --
 * the default assigned while it sat hidden behind a single run -- so "keep
 * whatever it was" would pin the chooser to the first run forever and the
 * download button would quietly keep serving night 1.
 */
export function pickRun(runs, previous, userPicked) {
  if (userPicked && runs.includes(previous)) return previous;
  return runs[runs.length - 1] || '';
}

/**
 * Zip-download widget: a single button that asks the kernel to bundle up
 * results and streams the zip bytes back as a comm buffer.
 */
function renderZip({ model, el }) {
  el.innerHTML = '';

  // Which run's results to zip, when there's more than one to choose from.
  // Options come from the `runs` trait (most-recent-last -- see dropzone.py),
  // rebuilt on every change:runs so a run finishing mid-session shows up
  // without a reload.
  const runSelect = document.createElement('select');
  runSelect.className = 'bp-select';
  runSelect.setAttribute('aria-label', 'Night to download');

  const button = document.createElement('button');
  // Always the primary look: this button only ever appears once `enabled`
  // is already true (dashboard_view.py reveals it and sets `enabled` in the
  // same _refresh), so its disabled state is only ever the transient
  // "Preparing…" click state below -- the `.bp-btn:disabled` CSS rule wins
  // over `.primary` there (see dropzone.css) and gives it the outline look
  // without needing to toggle the class here.
  button.className = 'bp-btn primary cta';

  // Select + button on one row (see .bp-zip-row in dropzone.css).
  const row = document.createElement('div');
  row.className = 'bp-zip-row';

  const statusEl = document.createElement('div');
  statusEl.style.marginTop = '0.5em';
  statusEl.style.fontSize = '0.9em';

  row.appendChild(runSelect);
  row.appendChild(button);
  el.appendChild(row);
  el.appendChild(statusEl);

  function paint() {
    const enabled = model.get('enabled');
    button.textContent = model.get('label');
    button.disabled = !enabled;
  }
  paint();

  // Hidden outright below two runs: a single run needs no chooser, and
  // Python defaults `runs` to [] before any run has ever finished. Selection
  // policy lives in pickRun: a run the user picked sticks, anything else
  // follows the newest run (the trait is most-recent-last).
  let userPicked = false;
  runSelect.addEventListener('change', () => {
    userPicked = true;
  });
  function paintRuns() {
    const runs = model.get('runs') || [];
    const previous = runSelect.value;
    runSelect.innerHTML = '';
    for (const run of runs) {
      const opt = document.createElement('option');
      opt.value = run;
      opt.textContent = run;
      runSelect.appendChild(opt);
    }
    runSelect.value = pickRun(runs, previous, userPicked);
    runSelect.style.display = runs.length < 2 ? 'none' : '';
  }
  paintRuns();

  function onCustomMessage(msg, buffers) {
    if (!msg) return;
    if (msg.type === 'zip') {
      const raw = buffers && buffers[0];
      // The comm transport can hand buffers back as a DataView rather than
      // a Uint8Array/ArrayBuffer; Blob needs an actual typed array/buffer,
      // so normalise before constructing it.
      const bytes = raw && raw.buffer
        ? new Uint8Array(raw.buffer, raw.byteOffset, raw.byteLength)
        : raw;
      const blob = new Blob([bytes], { type: 'application/zip' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = msg.filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      // Revoking synchronously can cancel a download that has not committed
      // to the blob yet; the object URL is cheap to hold for a moment.
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
      statusEl.textContent = '';
      paint();
      return;
    }
    if (msg.type === 'zip_error') {
      statusEl.textContent = msg.reason || 'Error preparing zip.';
      paint();
    }
  }
  model.on('msg:custom', onCustomMessage);

  button.addEventListener('click', () => {
    statusEl.textContent = '';
    button.disabled = true;
    button.textContent = 'Preparing…';
    try {
      const runs = model.get('runs') || [];
      model.send(
        runs.length > 0 ? { type: 'zip_request', run: runSelect.value } : { type: 'zip_request' }
      );
    } catch (err) {
      // Only a `zip`/`zip_error` reply re-enables the button, and a send that
      // threw will never get one -- so undo the disable here rather than
      // leaving the user stuck at "Preparing…" until they reload.
      statusEl.textContent = `Error: ${err && err.message ? err.message : err}`;
      paint();
    }
  });

  model.on('change:label', paint);
  model.on('change:enabled', paint);
  model.on('change:runs', paintRuns);

  return () => {
    model.off('msg:custom', onCustomMessage);
    model.off('change:label', paint);
    model.off('change:enabled', paint);
    model.off('change:runs', paintRuns);
  };
}

/**
 * Whether the consent dialog closed via its accept button. As with
 * dialogChoseStart, only that button's own value counts: the decline
 * button, Esc (returnValue undefined) and a close with no value are all no.
 */
export function consentGiven(returnValue) {
  return returnValue === 'accept';
}

// The tester-report opt-in (docs/dashboard.md §11; `ConsentCheckbox` in
// dropzone.py). An ipywidgets Checkbox cannot open a dialog, so the box is
// built here: ticking it opens a modal carrying the consent text (the
// `consent_html` trait, the dashboard's own REPORT_CONSENT) and the synced
// `value` only becomes true when the tester confirms. Anything else --
// decline, Esc -- puts the box back to unticked without touching the model.
// Unticking needs no confirmation. Without <dialog> support the browser's
// own confirm box carries the same text, so the question is always asked.
function renderConsent({ model, el }) {
  el.innerHTML = '';

  const label = document.createElement('label');
  label.className = 'bp-consent';
  const box = document.createElement('input');
  box.type = 'checkbox';
  const text = document.createElement('span');
  label.appendChild(box);
  label.appendChild(text);
  el.appendChild(label);

  // Appended to `el` so it is connected before showModal() (see the
  // pre-run dialog in renderDropZone for the same reasoning).
  const dialog = document.createElement('dialog');
  dialog.className = 'bp-dialog bp-consent-dialog';
  const form = document.createElement('form');
  form.method = 'dialog';
  const heading = document.createElement('h3');
  const body = document.createElement('div');
  const id = `bp-consent-${Math.random().toString(36).slice(2, 10)}`;
  heading.id = `${id}-title`;
  body.id = `${id}-body`;
  dialog.setAttribute('aria-labelledby', heading.id);
  dialog.setAttribute('aria-describedby', body.id);
  const actions = document.createElement('div');
  actions.className = 'bp-dialog-actions';
  const accept = document.createElement('button');
  accept.type = 'submit';
  accept.value = 'accept';
  accept.className = 'bp-btn primary';
  accept.autofocus = true;
  accept.textContent = 'Yes, send reports';
  const decline = document.createElement('button');
  decline.type = 'submit';
  decline.value = 'decline';
  decline.className = 'bp-btn secondary';
  decline.textContent = 'No, don’t send';
  actions.appendChild(accept);
  actions.appendChild(decline);
  form.appendChild(heading);
  form.appendChild(body);
  form.appendChild(actions);
  dialog.appendChild(form);
  el.appendChild(dialog);

  function paint() {
    box.checked = model.get('value');
    box.disabled = model.get('disabled');
    text.textContent = model.get('label');
    heading.textContent = model.get('heading');
    body.innerHTML = model.get('consent_html');
  }
  paint();

  function decide(given) {
    if (given) {
      model.set('value', true);
      model.save_changes();
    } else {
      box.checked = false;
    }
  }

  box.addEventListener('change', () => {
    if (!box.checked) {
      model.set('value', false);
      model.save_changes();
      return;
    }
    // returnValue persists across closes and is undefined after Esc, so
    // it is cleared before every showModal().
    dialog.returnValue = '';
    const onClose = () => {
      dialog.removeEventListener('close', onClose);
      decide(consentGiven(dialog.returnValue));
    };
    dialog.addEventListener('close', onClose);
    try {
      dialog.showModal();
    } catch (err) {
      dialog.removeEventListener('close', onClose);
      const plain = (body.textContent || '').replace(/\s+/g, ' ').trim();
      decide(window.confirm(`${model.get('heading')}\n\n${plain}`));
    }
  });

  const traits = ['value', 'disabled', 'label', 'heading', 'consent_html'];
  for (const t of traits) model.on(`change:${t}`, paint);
  return () => {
    for (const t of traits) model.off(`change:${t}`, paint);
  };
}

// The telescope chooser's memory (`SettingsStore` in dropzone.py). Shows
// nothing. The first render after a page load hands the kernel what
// localStorage holds and sets `loaded`; from then on every `settings` the
// kernel pushes is written back. A re-render skips the read, so it cannot
// put stale values over what the kernel has since saved.
function renderSettings({ model, el }) {
  el.innerHTML = '';
  const storage = windowStorage();
  if (!model.get('loaded')) {
    model.set('settings', readScopeSettings(storage));
    model.set('loaded', true);
    model.save_changes();
  }
  const save = () => writeScopeSettings(storage, model.get('settings'));
  model.on('change:settings', save);
  return () => model.off('change:settings', save);
}

function render({ model, el, signal }) {
  const role = model.get('_role');
  if (role === 'zip') return renderZip({ model, el });
  if (role === 'consent') return renderConsent({ model, el });
  if (role === 'settings') return renderSettings({ model, el });
  return renderDropZone({ model, el, signal });
}

function initialize({ model }) {
  if (model.get('_role') !== 'drop') return undefined;
  return initializeDropZone({ model });
}

export default { initialize, render };
