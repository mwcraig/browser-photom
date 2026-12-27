import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  isFitsName,
  collectEntries,
  sliceChunks,
  validateFound,
  manifestFolder,
  byPath,
  pickRun,
  makeErrorLatch,
  makeRunFailure,
  cancelMessage,
  errorText,
  SKIP_TAB_WARNING_KEY,
  tabWarningText,
  hiddenTitle,
  dialogChoseStart,
  consentGiven,
  isViewportExit,
  readSkipTabWarning,
  writeSkipTabWarning,
  SCOPE_SETTINGS_KEY,
  readScopeSettings,
  writeScopeSettings,
  makeTabWatch,
} from '../../content/dropzone.js';

// ---------------------------------------------------------------------
// Fake FileSystemEntry helpers.
//
// Callbacks are dispatched via queueMicrotask (never synchronously) so
// these tests can't accidentally pass because collectEntries happens to
// assume synchronous callbacks -- the real webkitGetAsEntry() API never
// resolves synchronously either.
// ---------------------------------------------------------------------

function fakeFile(name, fullPath, size = 0) {
  return {
    name,
    fullPath,
    isFile: true,
    isDirectory: false,
    file(successCb) {
      queueMicrotask(() => successCb({ name, size }));
    },
  };
}

function fakeFileError(name, fullPath, error) {
  return {
    name,
    fullPath,
    isFile: true,
    isDirectory: false,
    file(successCb, errorCb) {
      queueMicrotask(() => errorCb(error));
    },
  };
}

// batches: array of arrays of entries, one array per readEntries() call;
// the call after the last batch (and any call beyond) returns [].
function fakeDir(name, fullPath, batches) {
  const state = { readEntriesCalls: 0, createReaderCalls: 0 };
  return {
    name,
    fullPath,
    isFile: false,
    isDirectory: true,
    _state: state,
    createReader() {
      state.createReaderCalls += 1;
      return {
        readEntries(successCb) {
          queueMicrotask(() => {
            const idx = state.readEntriesCalls;
            state.readEntriesCalls += 1;
            successCb(idx < batches.length ? batches[idx] : []);
          });
        },
      };
    },
  };
}

// ---------------------------------------------------------------------
// isFitsName
// ---------------------------------------------------------------------

test('isFitsName accepts known FITS extensions, case-insensitively', () => {
  assert.equal(isFitsName('a.fit'), true);
  assert.equal(isFitsName('a.fits'), true);
  assert.equal(isFitsName('a.fts'), true);
  assert.equal(isFitsName('A.FITS'), true);
  assert.equal(isFitsName('x.Fits'), true);
});

test('isFitsName rejects non-FITS names, double extensions, and AppleDouble shadow files', () => {
  assert.equal(isFitsName('a.fits.txt'), false);
  assert.equal(isFitsName('a.txt'), false);
  assert.equal(isFitsName('a.fit.gz'), false);
  assert.equal(isFitsName('._a.fits'), false);
  assert.equal(isFitsName('.fits'), false); // empty stem
  assert.equal(isFitsName(''), false);
});

// ---------------------------------------------------------------------
// collectEntries
// ---------------------------------------------------------------------

test('collectEntries handles Chromium-style readEntries() batching (100 at a time)', async () => {
  const batch1 = Array.from({ length: 100 }, (_, i) =>
    fakeFile(`img${String(i).padStart(3, '0')}.fits`, `/roll/img${String(i).padStart(3, '0')}.fits`, i)
  );
  const batch2 = Array.from({ length: 100 }, (_, i) => {
    const n = i + 100;
    return fakeFile(`img${n}.fits`, `/roll/img${n}.fits`, n);
  });
  const dir = fakeDir('roll', '/roll', [batch1, batch2]);

  const found = await collectEntries([dir]);

  assert.equal(found.length, 200);
  assert.equal(dir._state.readEntriesCalls, 3, 'must poll until an empty batch is returned');
  assert.equal(dir._state.createReaderCalls, 1, 'must reuse the same reader across calls');
});

test('collectEntries recurses into nested directories and finds every leaf file', async () => {
  const leafA = fakeFile('a.fits', '/root/sub1/a.fits');
  const leafB = fakeFile('b.fit', '/root/sub1/sub2/b.fit');
  const leafC = fakeFile('c.fts', '/root/c.fts');

  const sub2 = fakeDir('sub2', '/root/sub1/sub2', [[leafB]]);
  const sub1 = fakeDir('sub1', '/root/sub1', [[leafA, sub2]]);
  const root = fakeDir('root', '/root', [[sub1, leafC]]);

  const found = await collectEntries([root]);
  const paths = found.map((f) => f.path);

  assert.deepEqual(paths, ['root/c.fts', 'root/sub1/a.fits', 'root/sub1/sub2/b.fit']);
});

test('collectEntries filters out non-FITS files but still recurses into non-FITS-named directories', async () => {
  const keep = fakeFile('keeper.fits', '/data/keeper.fits');
  const skip1 = fakeFile('notes.txt', '/data/notes.txt');
  const skip2 = fakeFile('.DS_Store', '/data/.DS_Store');
  const nested = fakeFile('nested.fit', '/data/misc/nested.fit');
  const miscDir = fakeDir('misc', '/data/misc', [[nested]]); // directory name has no FITS extension

  const dataDir = fakeDir('data', '/data', [[keep, skip1, skip2, miscDir]]);

  const found = await collectEntries([dataDir]);
  const paths = found.map((f) => f.path).sort();

  assert.deepEqual(paths, ['data/keeper.fits', 'data/misc/nested.fit']);
});

test('collectEntries gives dropped loose files bare one-segment paths', async () => {
  // Files dragged in on their own sit at the drop root, fullPath "/b.fits".
  const b = fakeFile('b.fits', '/b.fits', 100);
  const a = fakeFile('a.fit', '/a.fit', 100);
  const notes = fakeFile('notes.txt', '/notes.txt', 100);

  const found = await collectEntries([b, notes, a]);

  assert.deepEqual(found.map((f) => f.path), ['a.fit', 'b.fits']);
  assert.equal(validateFound(found).ok, true);
});

test('collectEntries sorts the result by path regardless of traversal order', async () => {
  const z = fakeFile('z.fits', '/root/z.fits');
  const a = fakeFile('a.fits', '/root/a.fits');
  const m = fakeFile('m.fits', '/root/sub/m.fits');
  const sub = fakeDir('sub', '/root/sub', [[m]]);
  // Deliberately return entries out of alphabetical order within the batch.
  const root = fakeDir('root', '/root', [[z, sub, a]]);

  const found = await collectEntries([root]);

  assert.deepEqual(
    found.map((f) => f.path),
    ['root/a.fits', 'root/sub/m.fits', 'root/z.fits']
  );
});

test('collectEntries rejects when a file entry error callback fires', async () => {
  const bad = fakeFileError('broken.fits', '/root/broken.fits', new Error('read failed'));
  const root = fakeDir('root', '/root', [[bad]]);

  await assert.rejects(() => collectEntries([root]), /read failed/);
});

// ---------------------------------------------------------------------
// byPath
// ---------------------------------------------------------------------

test('byPath sorts by path lexicographically, independent of input order', () => {
  const entries = [{ path: 'roll/z.fits' }, { path: 'roll/a.fits' }, { path: 'roll/m.fits' }];

  entries.sort(byPath);

  assert.deepEqual(
    entries.map((e) => e.path),
    ['roll/a.fits', 'roll/m.fits', 'roll/z.fits']
  );
});

// ---------------------------------------------------------------------
// sliceChunks
// ---------------------------------------------------------------------

test('sliceChunks returns a single empty chunk for a 0-byte file', () => {
  assert.deepEqual(sliceChunks(0, 1 << 20), [{ index: 0, start: 0, end: 0 }]);
});

test('sliceChunks returns one chunk covering a file exactly chunkBytes long', () => {
  const chunkBytes = 1 << 20;
  assert.deepEqual(sliceChunks(chunkBytes, chunkBytes), [
    { index: 0, start: 0, end: chunkBytes },
  ]);
});

test('sliceChunks splits a larger file into contiguous, non-overlapping chunks', () => {
  const size = 4_150_000;
  const chunkBytes = 1 << 20; // 1048576
  const chunks = sliceChunks(size, chunkBytes);

  assert.equal(chunks.length, 4);
  assert.deepEqual(chunks[3], { index: 3, start: 3145728, end: 4150000 });

  // Tile [0, size) with no gaps or overlaps.
  assert.equal(chunks[0].start, 0);
  for (let i = 1; i < chunks.length; i++) {
    assert.equal(chunks[i].start, chunks[i - 1].end);
  }
  assert.equal(chunks[chunks.length - 1].end, size);
  for (const c of chunks) {
    assert.ok(c.end - c.start <= chunkBytes);
  }
});

test('sliceChunks throws RangeError for non-positive chunkBytes', () => {
  assert.throws(() => sliceChunks(100, 0), RangeError);
  assert.throws(() => sliceChunks(100, -1), RangeError);
});

// ---------------------------------------------------------------------
// validateFound
// ---------------------------------------------------------------------
//
// Plain { path, file: { size } } objects -- validateFound only ever reads
// f.path and f.file.size, so no DOM/FileSystemEntry fakes are needed here.

test('validateFound passes a flat folder (path has exactly 2 segments) through unchanged', () => {
  const found = [
    { path: 'roll/a.fits', file: { size: 100 } },
    { path: 'roll/b.fits', file: { size: 200 } },
  ];

  const result = validateFound(found);

  assert.deepEqual(result, { ok: true, files: found, emptyCount: 0 });
});

test('validateFound rejects a nested path and names the offending path in the message', () => {
  const found = [
    { path: 'roll/a.fits', file: { size: 100 } },
    { path: 'roll/sub/b.fits', file: { size: 200 } },
  ];

  const result = validateFound(found);

  assert.equal(result.ok, false);
  assert.match(result.message, /roll\/sub\/b\.fits/);
});

test('validateFound filters out 0-byte files and reports the correct emptyCount', () => {
  const found = [
    { path: 'roll/a.fits', file: { size: 0 } },
    { path: 'roll/b.fits', file: { size: 100 } },
    { path: 'roll/c.fits', file: { size: 0 } },
  ];

  const result = validateFound(found);

  assert.equal(result.ok, true);
  assert.deepEqual(
    result.files.map((f) => f.path),
    ['roll/b.fits']
  );
  assert.equal(result.emptyCount, 2);
});

test('validateFound rejects a folder where every FITS file is 0 bytes', () => {
  const found = [
    { path: 'roll/a.fits', file: { size: 0 } },
    { path: 'roll/b.fits', file: { size: 0 } },
  ];

  const result = validateFound(found);

  assert.deepEqual(result, {
    ok: false,
    message: 'All the FITS files you chose are empty (0 bytes).',
  });
});

test('validateFound passes loose files (one path segment) through unchanged', () => {
  // The files picker and a drag of loose files both give bare names.
  const found = [
    { path: 'a.fits', file: { size: 100 } },
    { path: 'b.fit', file: { size: 200 } },
  ];

  const result = validateFound(found);

  assert.deepEqual(result, { ok: true, files: found, emptyCount: 0 });
});

test('validateFound rejects loose files mixed with a folder', () => {
  const found = [
    { path: 'a.fits', file: { size: 100 } },
    { path: 'roll/b.fits', file: { size: 200 } },
  ];

  const result = validateFound(found);

  assert.deepEqual(result, {
    ok: false,
    message: 'Drop one folder at a time, or only files.',
  });
});

test('validateFound refuses two chosen files that would produce the same results file', () => {
  // A Finder search or the Recents view can return files of the same name
  // from different folders; a.fit beside a.fits collides the same way.
  const same = validateFound([
    { path: 'a.fits', file: { size: 100 } },
    { path: 'a.fits', file: { size: 200 } },
  ]);
  assert.equal(same.ok, false);
  assert.match(same.message, /two files named a\.fits/);

  const ext = validateFound([
    { path: 'a.fit', file: { size: 100 } },
    { path: 'a.fits', file: { size: 200 } },
  ]);
  assert.equal(ext.ok, false);
  assert.match(ext.message, /a\.fit and a\.fits/);

  // An empty copy is dropped before the check, so it does not count.
  const empty = validateFound([
    { path: 'a.fits', file: { size: 0 } },
    { path: 'a.fits', file: { size: 200 } },
  ]);
  assert.equal(empty.ok, true);
  assert.equal(empty.files.length, 1);
});

test('manifestFolder names a folder pick after the folder and loose files after the first file', () => {
  assert.equal(
    manifestFolder([{ path: 'roll/a.fits' }, { path: 'roll/b.fits' }]),
    'roll'
  );
  assert.equal(
    manifestFolder([
      { path: 'Light_T CrB_10.0s_IRCUT_20250818-205901.fit' },
      { path: 'Light_T CrB_10.0s_IRCUT_20250818-205911.fit' },
    ]),
    'Light_T CrB_10.0s_IRCUT_20250818-205901'
  );
  assert.equal(manifestFolder([{ path: 'b.FITS' }]), 'b');
  assert.equal(manifestFolder([]), undefined);
});

test('validateFound passes a single folder with multiple files through unchanged', () => {
  const found = [
    { path: 'roll/a.fits', file: { size: 100 } },
    { path: 'roll/b.fits', file: { size: 200 } },
    { path: 'roll/c.fits', file: { size: 300 } },
  ];

  const result = validateFound(found);

  assert.deepEqual(result, { ok: true, files: found, emptyCount: 0 });
});

test('validateFound rejects files from two different top-level folders', () => {
  const found = [
    { path: 'a/x.fits', file: { size: 100 } },
    { path: 'b/y.fits', file: { size: 200 } },
  ];

  const result = validateFound(found);

  assert.equal(result.ok, false);
  assert.match(result.message, /one folder at a time/);
});

test('validateFound treats an empty input array as trivially valid with nothing to upload', () => {
  // Callers are responsible for the "no FITS files found" status before
  // calling validateFound; on its own, an empty array is vacuously a valid
  // (empty) flat folder with nothing empty to skip.
  const result = validateFound([]);

  assert.deepEqual(result, { ok: true, files: [], emptyCount: 0 });
});

test('pickRun follows the newest run when the previous value was only a default', () => {
  // The regression from the first browser check: after run 1 the hidden
  // select already carried "qatar8" (assigned, never chosen), so a
  // keep-if-still-present rule pinned the chooser to night 1 forever and the
  // download button kept serving the first run's zip.
  const picked = pickRun(['qatar8', 'qatar8 (1)'], 'qatar8', false);

  assert.equal(picked, 'qatar8 (1)');
});

test('pickRun keeps a run the user actually picked', () => {
  const picked = pickRun(['a', 'b', 'c'], 'a', true);

  assert.equal(picked, 'a');
});

test('pickRun falls back to the newest run when a user pick is no longer listed', () => {
  const picked = pickRun(['b', 'c'], 'a', true);

  assert.equal(picked, 'c');
});

test('pickRun returns the empty string for an empty runs list', () => {
  assert.equal(pickRun([], '', false), '');
});

test('makeErrorLatch lets only the first error through', () => {
  // The regression from the second browser check: a refused manifest was
  // followed by "no active run to receive chunks" echoes from the chunks
  // already on the wire, and the last echo overwrote the real refusal in
  // the status line.
  const latch = makeErrorLatch();

  assert.equal(latch.trip(), true);
  assert.equal(latch.trip(), false);
  assert.equal(latch.trip(), false);
});

test('makeErrorLatch re-arms for the next run', () => {
  const latch = makeErrorLatch();
  latch.trip();

  latch.arm();

  assert.equal(latch.trip(), true);
  assert.equal(latch.trip(), false);
});

test('makeErrorLatch starts armed', () => {
  // An error arriving before any upload (nothing has armed the latch yet)
  // must still be shown.
  assert.equal(makeErrorLatch().trip(), true);
});

test('makeErrorLatch keeps the first error for the upload loop', () => {
  // Issue #11: a manifest refused while the loop is still reading its
  // first chunk finds no waiter to reject, so the loop's rethrow() has to
  // get the refusal from the latch itself -- and the refusal, not the
  // "no active run" echo that follows it.
  const latch = makeErrorLatch();
  assert.equal(latch.error(), null);

  const refusal = new Error('a: output name collides with a.fits');
  const echo = new Error('a: no active run to receive chunks');
  assert.equal(latch.trip(refusal), true);
  assert.equal(latch.trip(echo), false);

  assert.equal(latch.error(), refusal);
});

test('makeErrorLatch drops the kept error when re-armed', () => {
  // The next run's manifest must not be unwound by the previous run's
  // refusal.
  const latch = makeErrorLatch();
  latch.trip(new Error('refused'));

  latch.arm();

  assert.equal(latch.error(), null);
});

test('makeErrorLatch tripped without an error keeps none', () => {
  const latch = makeErrorLatch();
  latch.trip();
  assert.equal(latch.error(), null);
});

// ---------------------------------------------------------------------
// makeRunFailure
// ---------------------------------------------------------------------
//
// The loop-facing half of the issue #11 fix: rethrow() must surface a
// kernel error that tripped the latch while nothing was guarded, not only
// one that came back through a rejected waiter.

test('makeRunFailure rethrows a latched error nobody was waiting for', () => {
  const latch = makeErrorLatch();
  const run = makeRunFailure(latch);
  run.rethrow(); // nothing has happened yet

  const refusal = new Error('a: output name collides with a.fits');
  latch.trip(refusal);

  assert.throws(() => run.rethrow(), (err) => err === refusal);
});

test('makeRunFailure records the first guarded rejection and swallows the rest', async () => {
  const latch = makeErrorLatch();
  const run = makeRunFailure(latch);
  const first = new Error('ack: kernel not responding');
  const second = new Error('file_done: kernel not responding');

  // guard() never rejects, so awaiting it directly is the loop's own use.
  await run.guard(Promise.reject(first));
  await run.guard(Promise.reject(second));
  await run.guard(Promise.resolve('ok'));

  assert.throws(() => run.rethrow(), (err) => err === first);
});

test('makeRunFailure prefers the guarded failure over the latch', async () => {
  // When a waiter was pending, the same kernel error rejects it and sits
  // in the latch; either way one error is thrown. A local failure that
  // happened first must not be replaced by a later kernel error.
  const latch = makeErrorLatch();
  const run = makeRunFailure(latch);
  const local = new Error('NotReadableError');
  await run.guard(Promise.reject(local));
  latch.trip(new Error('later kernel error'));

  assert.throws(() => run.rethrow(), (err) => err === local);
});

test('makeRunFailure for the next run does not see the previous refusal', () => {
  const latch = makeErrorLatch();
  latch.trip(new Error('refused'));
  makeRunFailure(latch); // run N's slot

  latch.arm(); // startUpload re-arms before making run N+1's slot
  const next = makeRunFailure(latch);

  next.rethrow();
});

// ---------------------------------------------------------------------
// makeTabWatch
// ---------------------------------------------------------------------
//
// Times are plain numbers standing in for Date.now() readings, so every
// interval below is exact and no fake clock is needed.

test('makeTabWatch ignores hide, show and pointerLeft before any run has started', () => {
  // Nothing may fire when no run is active (issue #9): a tab switch while
  // the user is still filling in the form is none of our business.
  const watch = makeTabWatch();

  assert.equal(watch.hide(1000), false);
  assert.equal(watch.show(4000), null);
  assert.equal(watch.pointerLeft(), false);
});

test('makeTabWatch reports how long the tab was hidden when it returns mid-run', () => {
  const watch = makeTabWatch();
  watch.start(0, false);

  assert.equal(watch.hide(1000), true);
  assert.deepEqual(watch.show(4000), { hiddenMs: 3000, frames: 0 });
});

test('makeTabWatch keeps the first hide time when hide repeats', () => {
  // visibilitychange can be followed by a second hidden signal (e.g. the
  // window is minimized after the tab was already switched away); the
  // episode began at the first one.
  const watch = makeTabWatch();
  watch.start(0, false);
  watch.hide(1000);

  assert.equal(watch.hide(2000), false);
  assert.deepEqual(watch.show(4000), { hiddenMs: 3000, frames: 0 });
});

test('makeTabWatch returns null from show when the tab was never hidden', () => {
  const watch = makeTabWatch();
  watch.start(0, false);

  assert.equal(watch.show(4000), null);
});

test('makeTabWatch clears the episode once show has reported it', () => {
  const watch = makeTabWatch();
  watch.start(0, false);
  watch.hide(1000);
  watch.show(4000);

  assert.equal(watch.show(5000), null);
});

test('makeTabWatch opens the interval at start when the run begins with the tab already hidden', () => {
  // The user can confirm the dialog and switch away before the manifest
  // goes out; no visibilitychange will ever fire for that hide.
  const watch = makeTabWatch();

  assert.equal(watch.start(500, true), true);
  assert.deepEqual(watch.show(3500), { hiddenMs: 3000, frames: 0 });
});

test('makeTabWatch start returns false when the tab is visible', () => {
  assert.equal(makeTabWatch().start(0, false), false);
});

test('makeTabWatch caps the hidden interval at run end and still reports it on return', () => {
  // The run usually finishes while the user is away. The slowdown stopped
  // when the run did, so the time after that is not the user's cost -- but
  // the episode must still be reported when they come back.
  const watch = makeTabWatch();
  watch.start(0, false);
  watch.hide(1000);
  watch.stop(5000);

  assert.deepEqual(watch.show(60000), { hiddenMs: 4000, frames: 0 });
});

test('makeTabWatch ignores a hide after the run ended', () => {
  const watch = makeTabWatch();
  watch.start(0, false);
  watch.stop(1000);

  assert.equal(watch.hide(2000), false);
  assert.equal(watch.show(5000), null);
});

test('makeTabWatch discard forgets an interval opened during a run the kernel refused', () => {
  // The watch starts when the manifest is sent, before the kernel has
  // accepted it. Time hidden during a refused drop (a stem collision, say)
  // must not come back as an episode on the previous run's banner.
  const watch = makeTabWatch();
  watch.start(0, false);
  watch.hide(1000);
  watch.fileDone();
  watch.discard();

  assert.equal(watch.show(5000), null);
  assert.equal(watch.hide(6000), false);
  assert.equal(watch.pointerLeft(), false);
});

test('makeTabWatch discard also drops an interval that was open from the start', () => {
  const watch = makeTabWatch();
  watch.start(0, true);
  watch.discard();

  assert.equal(watch.show(5000), null);
});

test('makeTabWatch is reusable for a new run after a discard', () => {
  const watch = makeTabWatch();
  watch.start(0, false);
  watch.hide(1000);
  watch.discard();

  watch.start(10000, false);
  watch.hide(11000);
  assert.deepEqual(watch.show(14000), { hiddenMs: 3000, frames: 0 });
});

test('makeTabWatch counts file_done messages received while hidden, not before or after', () => {
  const watch = makeTabWatch();
  watch.start(0, false);
  watch.fileDone(); // visible: not counted
  watch.hide(1000);
  watch.fileDone();
  watch.fileDone();
  watch.fileDone();

  assert.deepEqual(watch.show(4000), { hiddenMs: 3000, frames: 3 });

  watch.fileDone(); // visible again: not counted
  watch.hide(5000);

  assert.deepEqual(watch.show(6000), { hiddenMs: 1000, frames: 0 });
});

test('makeTabWatch does not count file_done after the run ended, even while still hidden', () => {
  const watch = makeTabWatch();
  watch.start(0, false);
  watch.hide(1000);
  watch.fileDone();
  watch.stop(2000);
  watch.fileDone();

  assert.deepEqual(watch.show(9000), { hiddenMs: 1000, frames: 1 });
});

test('makeTabWatch resets the frame count on a new start', () => {
  const watch = makeTabWatch();
  watch.start(0, false);
  watch.hide(1000);
  watch.fileDone();
  watch.stop(2000);

  watch.start(3000, true);

  assert.deepEqual(watch.show(4000), { hiddenMs: 1000, frames: 0 });
});

test('makeTabWatch nudges on pointer exit once per run, and again after a new start', () => {
  // The toast is a one-time hint; a second one every time the pointer
  // wanders off the page would be nagging.
  const watch = makeTabWatch();
  watch.start(0, false);

  assert.equal(watch.pointerLeft(), true);
  assert.equal(watch.pointerLeft(), false);

  watch.stop(1000);
  assert.equal(watch.pointerLeft(), false); // no run active

  watch.start(2000, false);
  assert.equal(watch.pointerLeft(), true);
});

test('makeTabWatch never nudges on pointer exit while the tab is hidden', () => {
  const watch = makeTabWatch();
  watch.start(0, false);
  watch.hide(1000);

  assert.equal(watch.pointerLeft(), false);

  watch.show(2000);
  assert.equal(watch.pointerLeft(), true); // the nudge was not used up while hidden
});

test('makeTabWatch never reports a negative duration when the clock goes backwards', () => {
  // Date.now() is wall-clock time and can step backwards (NTP, a manual
  // clock change); a negative hidden_ms would be refused by the kernel.
  const watch = makeTabWatch();
  watch.start(0, false);
  watch.hide(5000);

  assert.deepEqual(watch.show(1000), { hiddenMs: 0, frames: 0 });
});

// ---------------------------------------------------------------------
// Tab-warning text, dialog result, pointer exit
// ---------------------------------------------------------------------

test('hiddenTitle prefixes the warning and keeps the original title', () => {
  const title = hiddenTitle('photometry_dashboard', 7);

  assert.match(title, /^⚠ /);
  assert.match(title, /~7×/);
  assert.ok(title.endsWith(' · photometry_dashboard'));
});

test('hiddenTitle leaves no dangling separator when the original title is empty', () => {
  const title = hiddenTitle('', 7);

  assert.match(title, /~7×/);
  assert.ok(!title.includes('·'));
  assert.equal(title, title.trim());
});

test('tabWarningText and hiddenTitle quote the factor they are given', () => {
  // The factor is a synced trait with one Python constant behind it; no
  // copy in the front end may hard-code 7.
  assert.match(tabWarningText(5), /~5×/);
  assert.doesNotMatch(tabWarningText(5), /7/);
  assert.match(hiddenTitle('x', 5), /~5×/);
  assert.doesNotMatch(hiddenTitle('x', 5), /7/);
});

test('tabWarningText asks for the tab to stay visible', () => {
  assert.match(tabWarningText(7), /visible/);
  assert.match(tabWarningText(7), /~7×/);
});

test('consentGiven is true only for the accept button: decline, Esc and no value are no', () => {
  assert.equal(consentGiven('accept'), true);
  assert.equal(consentGiven('decline'), false);
  assert.equal(consentGiven(''), false);
  assert.equal(consentGiven(undefined), false);
  assert.equal(consentGiven('start'), false);
  assert.equal(consentGiven('Accept'), false);
});

test('dialogChoseStart is true only for exactly "start"', () => {
  // MDN does not define returnValue after Esc, so anything but the start
  // button's own value must count as "not started".
  assert.equal(dialogChoseStart('start'), true);
  assert.equal(dialogChoseStart(''), false);
  assert.equal(dialogChoseStart('cancel'), false);
  assert.equal(dialogChoseStart(undefined), false);
  assert.equal(dialogChoseStart('Start'), false);
});

test('isViewportExit is true only when the pointer left for nothing', () => {
  assert.equal(isViewportExit({ relatedTarget: null }), true);
  assert.equal(isViewportExit({}), true); // undefined relatedTarget
  assert.equal(isViewportExit({ relatedTarget: { tagName: 'DIV' } }), false);
  assert.equal(isViewportExit(null), false);
  assert.equal(isViewportExit(undefined), false);
});

// ---------------------------------------------------------------------
// readSkipTabWarning / writeSkipTabWarning
// ---------------------------------------------------------------------

function fakeStorage() {
  const map = new Map();
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    _map: map,
  };
}

function throwingStorage() {
  // What localStorage does with site data blocked: every access throws a
  // SecurityError.
  const boom = () => {
    throw new Error('SecurityError');
  };
  return { getItem: boom, setItem: boom, removeItem: boom };
}

test('readSkipTabWarning is false for missing storage, an unset key, and a throwing getItem', () => {
  assert.equal(readSkipTabWarning(null), false);
  assert.equal(readSkipTabWarning(undefined), false);
  assert.equal(readSkipTabWarning(fakeStorage()), false);
  assert.equal(readSkipTabWarning(throwingStorage()), false);
});

test('writeSkipTabWarning round-trips through readSkipTabWarning under the versioned key', () => {
  const storage = fakeStorage();

  assert.equal(writeSkipTabWarning(storage, true), true);

  assert.equal(readSkipTabWarning(storage), true);
  assert.ok(storage._map.has(SKIP_TAB_WARNING_KEY));
  assert.match(SKIP_TAB_WARNING_KEY, /^browser-photom:/);
});

test('writeSkipTabWarning false clears a saved skip', () => {
  const storage = fakeStorage();
  writeSkipTabWarning(storage, true);

  assert.equal(writeSkipTabWarning(storage, false), true);

  assert.equal(readSkipTabWarning(storage), false);
  assert.equal(storage._map.has(SKIP_TAB_WARNING_KEY), false);
});

test('writeSkipTabWarning returns false when storage is missing or setItem throws', () => {
  assert.equal(writeSkipTabWarning(null, true), false);
  assert.equal(writeSkipTabWarning(throwingStorage(), true), false);
});

// Issue #19: every cancel the upload loop sends says why, in the words the
// status line shows after "Error: ", for the tester report's run.failure.
test('cancelMessage carries the reason and the status-line text', () => {
  assert.deepEqual(cancelMessage('timeout', 'ack: kernel not responding — reload the page to recover'), {
    type: 'cancel', reason: 'timeout', message: 'ack: kernel not responding — reload the page to recover',
  });
  assert.deepEqual(cancelMessage('error', 'manifest refused'),
    { type: 'cancel', reason: 'error', message: 'manifest refused' });
  // Nothing known is an empty message, never a missing one.
  assert.equal(cancelMessage('upload', undefined).message, '');
  assert.equal(cancelMessage('upload', null).message, '');
  assert.equal(cancelMessage('upload', 42).message, '42');
});

test('errorText is what the status line shows for a caught failure', () => {
  assert.equal(errorText(new Error('NotReadableError: the file moved')), 'NotReadableError: the file moved');
  assert.equal(errorText('a bare string'), 'a bare string');
  assert.equal(errorText(new Error('')), 'Error');
  assert.equal(errorText(undefined), 'undefined');
});

test('every cancel the loop sends goes through cancelMessage', () => {
  // The loop is DOM-bound; check its source so a new cancel site cannot
  // drop the message again.
  const src = readFileSync(new URL('../../content/dropzone.js', import.meta.url), 'utf8');
  const sends = src.match(/model\.send\([^;]*type: 'cancel'[^;]*;/g) || [];
  assert.deepEqual(sends, []);
  for (const reason of ['timeout', 'error']) {
    assert.ok(src.includes(`model.send(cancelMessage('${reason}', `), reason);
  }
  // The loop's own catch labels a kernel error that unwound it with no
  // waiter pending as "error", not "upload" (the kernel's death is what
  // run.failure is meant to record).
  assert.ok(src.includes("cancelMessage(err && err.fromKernel ? 'error' : 'upload', text)"));
  assert.ok(src.includes("{ fromKernel: true }"));
});

// ---------------------------------------------------------------------
// readScopeSettings / writeScopeSettings (the telescope chooser's memory)
// ---------------------------------------------------------------------

test('readScopeSettings is {} for missing storage, nothing saved, and a throwing getItem', () => {
  assert.deepEqual(readScopeSettings(null), {});
  assert.deepEqual(readScopeSettings(fakeStorage()), {});
  assert.deepEqual(readScopeSettings(throwingStorage()), {});
});

test('readScopeSettings is {} when what is saved is not a JSON object', () => {
  for (const raw of ['{broken', '[1,2]', '"text"', 'null', '42']) {
    const storage = fakeStorage();
    storage.setItem(SCOPE_SETTINGS_KEY, raw);
    assert.deepEqual(readScopeSettings(storage), {}, raw);
  }
});

test('writeScopeSettings round-trips through readScopeSettings under the versioned key', () => {
  const storage = fakeStorage();
  const settings = {
    telescope: 'Seestar50',
    observer: 'XXXX',
    scopes: { Seestar50: { site_elev: '1675' } },
  };
  assert.equal(writeScopeSettings(storage, settings), true);
  assert.deepEqual(readScopeSettings(storage), settings);
  assert.match(SCOPE_SETTINGS_KEY, /^browser-photom:/);
});

test('writeScopeSettings reports failure for missing or throwing storage', () => {
  assert.equal(writeScopeSettings(null, {}), false);
  assert.equal(writeScopeSettings(throwingStorage(), {}), false);
});
