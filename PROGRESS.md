# Progress: PLAN.md implementation (2026-07-19)

All three steps of PLAN.md are implemented and build-verified. Browser tests are
partially done; remaining checks listed at the bottom.

## 1. Trimmed WASM environment — done

- `environment.yml`: `astropy` → `astropy-base` (full astropy, no "recommended" extras).
- Result: **136 → 89 packages, 156 MB → 60 MB** (89 includes astroquery + its deps;
  before astroquery it was 64 packages / 57 MB).
- pandas is still present: it is a hard dependency of bqplot, not astropy.
- Regression check in browser (demo.ipynb widget renders): confirmed working via the
  local-drive notebook testing below.

## 2. Local file access (jupyterlab-filesystem-access) — done, with caveats

- Added `jupyterlab-filesystem-access` to `pixi.toml` `[dependencies]`;
  `jupyter lite build` auto-bundles it into `dist/extensions/`.
- **How kernel access actually works** (undocumented upstream; confirmed by Martin Renou
  in jupyterlab-filesystem-access issue #64): each xeus kernel mounts exactly *one*
  contents drive at `/drive` — the drive its notebook lives in. So:
  - A notebook in the default (IndexedDB) drive can **never** reach the mounted folder;
    paths like `/drive/FileSystemAccess:file.fit` cannot work (the kernel's leading
    slash defeats JupyterLab's drive-name parsing).
  - **Workflow**: copy the notebook (and `proxy_setup.py` if needed) into the local
    folder on disk, then open it *from the local-filesystem sidebar panel*. Bare
    relative filenames (`imw.load_image('file.fit')`) then work.
  - The mount must be re-granted every browser session; grant read-write.
  - Chromium-only. A kernel bound to the local folder cannot see default-drive files.
- **Upstream bug found + patched locally**: the extension reads a file as *text* unless
  the browser reports a known-binary MIME type. `.fit`/`.fits` have an empty MIME type →
  bytes mangled by UTF-8 decoding → astropy floods "improper header keyword" warnings.
  `scripts/patch_filesystem_access.py` rewrites the minified bundle so empty-MIME files
  default to base64 unless the extension is on a text whitelist (ipynb/py/md/csv/ecsv/...).
  It runs automatically at the end of `pixi run build` and errors loudly if upstream
  code changes. Worth filing upstream (fix belongs in `getFileModel`, `src/drive.ts`);
  this is a *separate* bug from issue #64.
- Test data staged: `~/Downloads/ey_uma/` (EY UMa FITS + copies of demo.ipynb and
  proxy_setup.py).

## 3. astroquery + CORS proxy — done, notebook test pending

- `astroquery` added to `environment.yml` (deps incl. pyvo, requests, keyring resolved
  by conda; `pyodide-http` was already in the env).
- `scripts/cors_proxy.py` (`pixi run proxy`, port 8001): stdlib-only threading proxy;
  forwards `http://localhost:8001/<full-url>`, adds CORS headers, handles OPTIONS
  preflight, GET+POST, follows redirects server-side. **Verified against live SIMBAD
  TAP**: GET capabilities, POST ADQL query (returned M 31), preflight — all correct.
- `content/proxy_setup.py`: `import proxy_setup; proxy_setup.use_proxy()` in a notebook.
  astroquery 0.4.11 hard-codes `"https://" + <bare-hostname conf>`, so conf values alone
  can't point at the proxy; instead the helper replaces the `SimbadClass.tap` property
  and wraps `VizierClass._server_to_url` (idempotent). Also forces the null keyring
  backend and calls `pyodide_http.patch_all()`.
- Caveat (also in docs/notebooks.md, formerly the README): the proxy is local-only; a static deployment (GitHub Pages)
  would need a hosted CORS proxy.

## Remaining browser checks

1. Hard-refresh the JupyterLite tab (Cmd+Shift+R) so Chrome drops the pre-patch
   extension chunk; re-grant `ey_uma` in the local-filesystem panel; open demo.ipynb
   from that panel; `imw.load_image('ey-uma-S001-R001-C001-rp.fit')` should now load
   cleanly (header-keyword spam gone).
2. astroquery proof of concept: with `pixi run serve` + `pixi run proxy` running,
   `proxy_setup.use_proxy()` then `Simbad.query_object("M31")` returns a table.
   (Both servers were stopped at end of session — restart them first.)

## Possible follow-ups

- File the MIME-type/binary bug upstream at jupyterlab-contrib/jupyterlab-filesystem-access
  (issue or small PR to `src/drive.ts`); drop the local patch once released.
- Extend `proxy_setup.use_proxy()` to more services (Gaia TAP, MAST) as needed.
- `photutils` has an emscripten-forge build when photometry work starts.

# Update: local helper replaces filesystem-access + cors_proxy (2026-07-27)

Both local-access workarounds above are superseded by one process,
`scripts/local_helper.py` (`pixi run helper DIR`, port 8001):

- Serves a local image directory at `/list` + `/files/<name>` (CORS for the
  site origin, HTTP Range support) — replaces the jupyterlab-filesystem-access
  workflow of section 2 entirely. The extension and
  `scripts/patch_filesystem_access.py` are removed; what the exploration
  taught us is recorded in `docs/filesystem-access-notes.md`.
- Absorbs `scripts/cors_proxy.py` (deleted) under `/proxy/<full-url>`, now
  with an origin allowlist instead of `Access-Control-Allow-Origin: *`.
- `content/proxy_setup.py` is now `content/helper.py`: same `use_proxy()`
  plus `list_images()` / `open_fits()` / `fetch()`. New demo notebook:
  `content/local_images.ipynb`.

The "Remaining browser checks" above are superseded: verify instead by
running `local_images.ipynb` top to bottom (ideally in Firefox, which the
old extension could not support) with `pixi run serve` + `pixi run helper
~/Downloads/ey_uma`. The copies of demo.ipynb / proxy_setup.py staged in
`~/Downloads/ey_uma/` are obsolete — the notebook no longer needs to live
in the image folder.

# Drag-and-drop watch loop (2026-07-27)

Alternative to the helper with **no background service**: drop FITS files into
the file browser; a running notebook (`content/watch_uploads.ipynb`) polls the
`content/incoming/` folder, processes each file as its upload completes, and
deletes it immediately so browser storage holds only a file or two at a time.
PoC "processing" = print filename + header cards + 1 s simulated photometry.

Why this should work (from reading JupyterLite 0.8.x source):

- Uploads land in IndexedDB (disk-backed) via `BrowserStorageDrive`, chunked
  in 1 MiB pieces. Files inside a dropped **folder** upload sequentially;
  loose files dropped together upload in parallel (`Promise.all`) — hence the
  docs say "drop a folder".
- The kernel's mounted contents drive hits the live contents manager on every
  listing/stat, so polling `os.listdir()` sees uploads immediately, and
  `os.remove()` is a real `contentsManager.delete()` that frees IndexedDB.
  (Verified upstream for the *pyodide* kernel's DriveFS; xeus-lite mounts
  contents the same way but this is the key thing the browser check must
  confirm — fallback is adding `jupyterlite-pyodide-kernel` to `pixi.toml`,
  which coexists with xeus.)
- Files ≤ 15 MiB avoid JupyterLab's per-file large-file confirmation dialog.
- Known upstream wart: chunk accumulation in `BrowserStorageDrive.save()` is
  O(n²) per file (fix pending in jupyterlite PR #1920). Tolerable at 4 MB.

Partial-upload guard (a chunked file is visible and growing mid-upload):
process only when size is nonzero, unchanged across two ~1 s polls, *and* a
multiple of 2880 (partial chunk sizes are 1 MiB multiples, which only
coincide with FITS blocks at 45 MiB multiples); `fits.open` retry (5×) as
backstop, and unreadable files are left in place, never deleted. Loop exits:
`STOP` file created in `incoming/` via the file browser (works even if kernel
interrupt doesn't), idle timeout (120 s default), KeyboardInterrupt.

Folder-only drop guard (added after the first browser runs succeeded): the
kernel worker has no DOM access, but JupyterLab executes
`application/javascript` outputs on the main thread, so a notebook cell
installs a capture-phase `drop` listener on `document` that runs before the
`DirListing` handler. It inspects `dataTransfer.items` via
`webkitGetAsEntry()` (only possible during `drop`, not `dragover`) and
rejects any file-browser drop that isn't purely folders, with a toast.
All-or-nothing policy for mixed drops. Only active once the cell has run.

**Host-side harness passed**: the notebook's watcher cell run against a local
directory with a thread mimicking the chunked folder-drop (1 MiB appends,
0.4 s cadence) using 4 real Qatar-8 Seestar frames (4 MB each, filenames
containing spaces) — every file processed exactly once and only at full size,
emptied subfolder pruned, `STOP` exit clean.

## astroquery without any proxy (2026-07-27)

Probed the live services with a browser-style `Origin:` header — several now
send CORS headers, so much of astroquery needs **no proxy at all**:

- **CORS enabled** (`Access-Control-Allow-Origin: *`): SIMBAD TAP (GET and
  the POST sync query astroquery uses), VizieR (TAP and classic votable),
  MAST `invoke`, AAVSO VSX (final response only — see redirect caveat).
- **No CORS**: ESA Gaia TAP (`gea.esac.esa.int`) — still needs a proxy
  (hosted, e.g. a Cloudflare Worker, for a static deployment).
- Caveat: browsers require CORS approval on *every* redirect hop; the AAVSO
  URL 301-redirects without CORS on the hop, so use post-redirect URLs.

The only astroquery call in the bandaid pipeline is a Gaia DR2 cone search
*via VizieR* (`Vizier(columns=["+Gmag", ...], row_limit=N).query_region(...,
catalog="I/345/gaia2")` in `catalog.cached_gaia_radecs`) — i.e. it gets Gaia
data from a CORS-enabled service. `watch_uploads.ipynb` now has a cell
replicating that exact query (Qatar-8 field, no proxy) as the in-browser
test; HTTP-level check via curl with an `Origin:` header already returns
rows. `helper.use_proxy()` remains only for services without CORS.

## HuggingFace weights download without a proxy (2026-07-28)

The bandaid pipeline's only other network call is eloy's Ballet centroider
downloading its CNN weights on first use:
`hf_hub_download(repo_id="lgrcia/ballet", filename="centroid_15x15.npz")`
(`eloy/ballet/model.py`, ~39 MB). Probed with curl + `Origin:` header: **both
hops are CORS-clean**, so no proxy (and no bundling) should be needed —

- `huggingface.co/.../resolve/main/...` → 302 with
  `Access-Control-Allow-Origin` echoing the Origin and
  `Access-Control-Expose-Headers` including `ETag`, `X-Linked-ETag`,
  `X-Repo-Commit` (the headers `hf_hub_download` reads);
- the CDN target (`us.aws.cdn.hf.co`) → 200 with
  `Access-Control-Allow-Origin: *`. Every redirect hop passes, unlike AAVSO.

`watch_uploads.ipynb` now has a cell testing the download in-browser with
plain `requests` (loads the fetched bytes with `np.load` to prove they are
the weights), and additionally tries the real `hf_hub_download` if
`huggingface_hub` is importable — it is not in `environment.yml` yet.
**Browser-confirmed (2026-07-28, xeus kernel): the plain-requests download
works — 39.2 MB fetched, npz opens, all 12 Ballet layer arrays present.** No
proxy, no bundling needed for the weights. If we
bundle the library later, it must be the requests-based **0.x series**:
huggingface_hub ≥ 1.0 switched to httpx, which pyodide-http does not patch.
Bundling the weights file itself in the JupyterLite build remains a fallback
(and an offline option) but looks unnecessary for the network case.

On the httpx question, there is a young patch package —
[`pyodide-httpx`](https://github.com/CNSeniorious000/pyodide-httpx) (PyPI;
extracted from Hood Chatham's shim for Cloudflare's Python Workers, see
[pyodide discussion #4999](https://github.com/pyodide/pyodide/discussions/4999)).
It builds an httpx transport on the pyodide JS bridge (`pyodide.http.pyfetch`
+ `pyodide.ffi.run_sync`, the latter needing JSPI in the browser), so whether
it works on the **xeus-python** kernel (not the pyodide kernel) is an open
question. It was answered with a staged probe cell in `watch_uploads.ipynb`
(removed 2026-07-29 along with the probe-only env packages, once conclusive)
that reported the first missing piece:
runtime install → pyodide bridge import → `patch_httpx()` → sync `httpx.head`
through both HF redirect hops (HEAD on both hops verified CORS-clean via
curl). All stages passing would mean huggingface_hub ≥ 1.0 is viable
in-browser; the 0.x/requests plan does not depend on this.

Probe results (browser, 2026-07-28), run in two rounds:

- Stage 1: **xeus-python has no runtime pip** — `%pip install` raises
  `OSError('Not available')` — so `httpx` and `pyodide-httpx` were added to
  the pip section of `environment.yml` for the second round (and removed
  again with the probe cell once the question was settled).
- Stage 2, after the rebuild: **FAIL, and it's the conclusive one** —
  `ModuleNotFoundError("No module named 'pyodide.http'; 'pyodide' is not a
  package")`. Note the wording: xeus does ship *something* importable called
  `pyodide` (a single-file compat shim, presumably how pyodide-http runs
  here), but not the real package, so `pyodide.http.pyfetch` /
  `pyodide.ffi.run_sync` don't exist and `patch_httpx()` has nothing to
  build on.

**Verdict: httpx cannot be shimmed on the xeus-python kernel with existing
packages, so huggingface_hub must stay < 1.0 (requests-based) in-browser** —
or skip the library entirely: fetch the resolve URL with requests and pass
the bytes to `Ballet(model_file=...)`. The weights download itself needs no
proxy either way (confirmed above).

## Browser verification (2026-07-27/28)

Test data: `~/Dropbox/MSUM/Research/photometry-transform-stuff/eloy/stwg/Qatar-8 FITS`
(352 × 4 MB frames).

**Confirmed working in the browser:**

- The gating check passed: xeus-python sees file-browser uploads via
  `os.listdir()` live, and `os.remove()` really deletes from the file
  browser/IndexedDB — the whole approach is viable on the xeus kernel, no
  pyodide-kernel fallback needed.
- Folder drop + watch loop works, including the full **352-frame (~1.4 GB)**
  endurance run.
- The direct astroquery cell works: the bandaid-style Gaia-DR2-via-VizieR
  cone search succeeds in the browser with **no proxy and no helper** — the
  full bandaid astroquery surface is serverless-compatible.

**Gotcha found while iterating:** once a notebook has been opened in the
browser, JupyterLite stores its working copy in IndexedDB, which *shadows*
the server copy in `dist/`. After a rebuild that changes a notebook: delete
it in the JupyterLite file browser, then reload the page to get the fresh
`dist/` copy.

**Not yet verified in the browser** (`watch_uploads.ipynb` is now 5 cells):

1. The folder-only drop guard cell (cell 4): run it, then a loose-file drop
   on the file browser should be rejected with a toast (proves JupyterLab
   executes the kernel's `application/javascript` output; if the print
   appears but drops are not blocked, fall back to a small frontend
   extension). A folder drop must still upload normally.

## Real bandaid photometry in the watch loop (2026-07-29)

The simulated-photometry watch loop is now duplicated as
`content/watch_photometry.ipynb`, running the **actual bandaid pipeline**
in-browser. `watch_uploads.ipynb` stays as the plumbing testbed (its two
network *test* cells are superseded by the real pipeline; their conclusions
are recorded above).

**Environment/build changes** (build-verified: `pixi run build` succeeds, env
solves, all three pip wheels build):

- `pixi.toml`: `fetch-bandaid` (branch `numpy-ballet` = tip of bandaid
  PR #94, whose `NumpyBallet` removes jax/flax from runtime — the one dep
  with no WASM path), `fetch-eloy` (pinned to `a056c91`, the commit bandaid's
  pyproject pins), `fetch-starlist-schema`; all three in `build`'s
  `depends-on` and `.gitignore`.
- `environment.yml`: conda adds `scipy`, `photutils`, `scikit-image`,
  `pydantic`, `python-dateutil`; pip adds `twirl` + the three local clones.
  The feared pydantic/pydantic-core cross-channel pin did **not** bite.
  jupyterlite-xeus pip's no-dependency-resolution is what keeps
  huggingface_hub, click, jax, and twirl's `numpy<2` pin out of the env.

**Notebook structure** (`watch_photometry.ipynb`, 9 cells): intro; drive
smoke test and folder-only drop guard carried verbatim from
`watch_uploads.ipynb`; setup (null keyring, `pyodide_http.patch_all()`, IERS
auto-download off + degraded accuracy ignored, so the airmass `AltAz`
transform never fetches IERS-A); weights (pinned-revision resolve URL fetched
with plain requests, cached as `ballet_weights.npz` in the drive root —
IndexedDB persists it across sessions; huggingface_hub never needed since
`NumpyBallet(model_file=...)` takes a local path); config (`USER_META` from
the reference run's `personal.json`, default `PhotometryConfig()`, `TARGET` =
Qatar-8 at ICRS 157.41294, +70.52712 per SIMBAD); watch loop; light curve.

Watch-loop mapping onto the bandaid API (all signatures verified against
`origin/numpy-ballet`): first completed upload →
`prepare_batch(path, cnn=cnn, config=config)` (`BatchPrepError` leaves prep
unset so the next file retries; the first file is then photometered like any
other); per frame → `check_frame_consistency(path, header, prep)` →
`process_one_image(path, USER_META, prep.radecs, prep.cnn, prep.bayer_masks,
config=prep.config, input_photometry_coords=prep.photometry_coords)` →
`write_starlist_set(by_filter, results/<stem>.star)` → delete from
`incoming/`. `FrameError` subclasses (incl. `NoUsableStarsError` at write
time) print a skip line and the file is still deleted. Per-frame print:
elapsed, star count, `meta["fwhm"]`, target `tot_count`/`snr` in L4. No
qa_manifest (single-frame calls would clobber it). Light-curve cell: target =
nearest row of `prep.photometry_coords` (row order identical across frames),
median-normalized `tot_count` vs `time` for L4 + TG.

**Browser-verified (2026-07-29, 9-frame Qatar-8 drop)**: imports, weights
download, and the full pipeline all work; every frame photometered, `.star`
files written, target found 1.2 arcsec from the Qatar-8 coords. Correctness
is exact: frame `...203212` matches the host reference run to the displayed
digits (`tot_count` 24812 vs 24812.61, snr 82.2 vs 82.2, fwhm 2.62 vs
2.6198). bandaid's internal `fits.open(memmap=...)` just warns and falls
back on the contents drive — harmless.

**Performance found and (partially) addressed**: ~26 s/frame in WASM vs
~1.0 s native. In-browser cProfile: 21.8 s of 26.3 s is the Ballet CNN
forward pass (`NumpyBallet._forward`) — ~120× native — because
emscripten-forge's numpy links **no BLAS** (repodata: numpy depends only on
emscripten-abi/python_abi), so `@`/einsum run scalar loops at ~0.35 GFLOP/s.
scipy there links wasm openblas: in-browser benchmark at the Dense_0 shape
showed `scipy.linalg.blas.sgemm` at 8.3 GFLOP/s, **24× faster**. The
notebook's weights cell now defines `SgemmBallet` (NumpyBallet subclass
routing convs via im2col + sgemm and dense layers via sgemm) — verified
output-identical natively (max centroid diff 9.5e-07 px, native speed
neutral) — projected ~26 s → ~8–10 s/frame. Everything else is a normal
~4× WASM multiplier (photutils annulus stats: 1.9 s browser vs 0.44 s
native). Upstream issues filed: mwcraig/bandaid#103 (vectorize per-star
annulus stats — ~30–40% of *native* frame time; corrected there that it is
not the WASM driver) and mwcraig/bandaid#104 (adopt the sgemm path in
`ballet_numpy`).

**SgemmBallet browser-verified (2026-07-29, same 9-frame Qatar-8 drop)**:
~26 s → **~4.6–5.3 s/frame** steady state (first frame 7.4 s while things
warm up; prep 2.7 s) — better than the ~8–10 s projection, a ~5× speedup
overall. Results unchanged vs the NumpyBallet browser run: 388 stars every
frame, frame `...203212` again gives tot_count 24813 / snr 82.2 / fwhm
2.62. The CNN is no longer the dominant cost; what's left is roughly the
generic ~4× WASM multiplier (per-star annulus stats etc. — bandaid#103
territory).

**Post-sgemm in-browser profile (2026-07-29, one frame, 6.1 s under
cProfile vs ~5 s wall)**: three comparable sinks remain. (1) CNN
`SgemmBallet._forward` 2.09 s cum (34%) — 0.98 s in the im2col conv sgemm,
~1.0 s self (unprofiled elementwise ufuncs: relu/bias/pool), so "under a
second" was optimistic; it's BLAS-bound now, little left to gain. (2)
photutils annulus sigma-clip stats ~1.8 s cum (29%): 804
`_sigmaclip_noaxis` calls at 1.03 s plus `_make_aperture_cutouts` 1.15 s —
exactly bandaid#103. (3) Contents-drive filesystem: 63 `posix.stat` calls
= 0.71 s (11 ms each!) + `_io.open` 0.34 s — IndexedDB drive syscall
overhead, not compute.

**Filesystem sink diagnosed and fixed (2026-07-29, browser-verified)**. Two causes,
found interactively with paste-in cells (a stat-caller profile, an os.stat
path spy, an `__import__` spy): (a) the opens were astropy reading the
frame off the drive — fixed by copying each frame to `/tmp` (MEMFS) in
`process_one` and photometering the copy, one drive read per frame; (b)
the stats were **failed optional-dependency imports**: astropy/photutils
probe `gwcs`, `bottleneck`, `regions` at call time, Python never caches a
failed import, so every frame re-scanned sys.path (60 stats/frame) — fixed
by negative-caching them (`sys.modules[name] = None`) in the setup cell.
Profiled stepwise on one frame: 6.15 s → 5.87 s (/tmp copy) → 5.22 s
(import cache); `posix.stat` went from 0.72 s to off the chart.
Browser-verified via the watch loop on the 9-frame Qatar-8 drop:
**3.3–3.5 s/frame** steady state (first frame 4.9 s; prep 2.8 s) — the
profiler overhead was bigger than the assumed ~20%. All outputs identical
to prior runs. Full day's arc: ~26 s → ~3.4 s/frame (**7.6×**). Remaining
sinks are genuinely compute: the CNN (~1.5 s wall, now BLAS-bound) and
photutils annulus stats (~1 s wall, bandaid#103).

**Endurance run passed (2026-07-29, full 350-frame Qatar-8 folder)**:
350/350 photometered, 0 skipped, 0 unreadable; storage stayed bounded and
the loop exited on the 120 s idle timeout. Two timing signatures vs the
9-frame run's 3.4 s/frame: (a) steady state was ~6.6 s/frame — suspected
contention with the concurrent upload stream (~3.5 GB through the main
thread into IndexedDB for much of the run) plus file-browser churn on a
300-entry directory; unconfirmed — next run, watch when
`navigator.storage.estimate()` plateaus (uploads done) and see if [done]
drops to ~3.4 s. (b) A handful of 17–53 s outliers that coincide with the
tab being hidden: Chrome throttles the main thread of hidden tabs, and all
contents-drive I/O is brokered there, so the (unthrottled) kernel worker
stalls on drive round-trips. Mitigation: keep the tab in its own *visible*
window — visibility, not focus, is what matters.

**Throttle-test run (2026-07-29, full 350-frame folder; cell output and
8.5 h console log analyzed 2026-07-30)**. Protocol: drop the folder,
wait for `navigator.storage.estimate()` to plateau, only then start the
watch loop — monitored with this DevTools snippet (paste in the page
context, not a worker; re-paste after any reload):

```js
(() => {
  const mb = (b) => (b / 1048576).toFixed(1) + ' MB';
  const t0 = performance.now();
  window._memWatch = setInterval(async () => {
    const est = await navigator.storage.estimate();
    const heap = performance.memory ? mb(performance.memory.usedJSHeapSize) : 'n/a';
    console.log(`[${String(Math.round((performance.now() - t0) / 1000)).padStart(5)}s] storage: ${mb(est.usage)} of ${mb(est.quota)} | main-thread heap: ${heap}`);
  }, 5000);
  console.log('watching every 5 s — clearInterval(window._memWatch) to stop');
})();
```

Results:

- **Upload contention refuted.** Uploads finished at ~13 min (storage
  peaked at 946.7 MB and never rose again); the loop started at ~27 min,
  so upload and processing had zero overlap — and visible-tab steady
  state was **still ~6.5 s/frame**, not 3.4. (Correction to the
  endurance-run note: the folder is 1.4 GB at 4.15 MB/frame, not
  ~3.5 GB.) Directory size is also exonerated: frames ran the same
  ~6.5 s with ~350 entries in `incoming` as with ~180.
- **Hidden-tab throttling confirmed as the slow-frame cause, with a
  fingerprint.** The watcher is a main-thread 5 s `setInterval`, so
  Chrome's background clamp shows in its tick spacing: 411 gaps of
  exactly 5 s vs 478 of exactly 60 s. The visible/hidden windows align
  exactly with the fast/slow phases in the cell output: ~140 frames at
  ~6.5 s (visible), ~30 at 35–57 s (hidden), ~25 at ~6.4 s (visible),
  ~155 at 37–57 s (hidden). Sustained hiding costs ~7× — keeping the
  tab visible is load-bearing, not a nicety.
- **Health clean over 8.5 h.** 350/350 photometered, zero kernel
  exceptions in the log. Heap spiked to ~3.8 GB at the end of the
  upload phase but fully recovered; session ends at baseline (89.5 MB
  storage, 93 MB heap). No leak.
- **The per-frame stderr warning identified**: `FutureWarning` from
  `eloy/detection.py:70` — skimage's `binary_opening` is deprecated in
  0.26 (removal 0.28; use `skimage.morphology.opening`). Every
  occurrence also makes JupyterLab's renderer attempt (and fail) to
  resolve the source path with a ~170-line async stack — 60k of the
  62k console-log lines, all on the same main thread that brokers the
  contents drive.

**Newer performance work lives in `docs/speedup-plan-2026-08.md`** — the
per-stage profile (2026-08-04), the offset-coherence experiment, and the
plan for the next optimization. The items below are superseded where they
overlap.

**Still open / next steps (as of 2026-07-30, item 1 resolved 2026-08-10):**

1. ~~Explain the remaining 6.5 vs 3.4 s/frame gap between the full-folder
   and 9-frame runs.~~ **Resolved 2026-08-10: it is the file browser.**
   6.5 s/frame is with the dropped FITS folder *open* in the sidebar;
   3.4 s/frame is with it closed. An open directory listing makes
   JupyterLab re-poll the contents drive, and every one of those polls is
   an IndexedDB round trip brokered on the main thread — the same
   mechanism as the hidden-tab throttling, and the reason upload
   contention and directory size both came back refuted: the variable was
   never the files, it was whether anything was watching them. The
   output-rendering-churn theory (per-frame `FutureWarning`) was in the
   right family but was not the cause; the filter added in `fc87557` is
   still worth keeping for log readability.
2. Optional upstream: report/fix the `binary_opening` deprecation in
   eloy (detection.py:70) before skimage 0.28 removes it.
3. Operational rules (both confirmed): run the tab in its own *visible*
   window, and keep the watched folder *closed* in the file browser.
   Sustained backgrounding is ~7× slower; an open listing is ~1.9×.

# Voici dashboard for non-Jupyter users (2026-08-11)

Built a Voici dashboard (`content/photometry_dashboard.ipynb`) that a
non-Jupyter user can drive directly: instructions + metadata form + folder
drop zone → live progress → a button that downloads a zip of the `.star`
starlists. The dashboard work itself left `watch_photometry.ipynb` alone,
and it stays as the developer/debug path. (Not untouched on this branch,
though: the 2026-08-10 fast-centroid work had already added the notebook's
implementation and validation cells — recorded in the 2026-08-18 second-batch
entry, since nothing logged that notebook change at the time.)

Instead of the file browser uploading images to the JupyterLite contents
drive, a custom `anywidget` drop zone (`content/dropzone.py` +
`content/dropzone.js`) enumerates the dropped folder in JS and streams each
image over the widget comm in 1 MiB chunks straight into the kernel's own
MEMFS at `/tmp`. Images therefore never touch the contents drive; only the
`.star` outputs still go there, in `results/`. This removes the "keep the
dropped folder closed in the file browser" rule from the section above —
there is no contents-drive listing to re-poll — but the visible-tab rule
(sustained backgrounding ~7× slower) still applies, since the browser main
thread still brokers whatever IndexedDB reads/writes JupyterLite itself
does.

New files: `content/photom_dashboard.py` (kernel logic — metadata
validation, run state, chunk assembly into MEMFS, per-frame processing, zip
building, the message handler, and `make_bandaid_processor()` which lazily
builds the real bandaid pipeline so the page renders before the 39 MB CNN
weights download starts), `content/dashboard_view.py` (the ipywidgets shell:
three panels — setup/running/done — in one `VBox`, shown and hidden rather
than swapped so the drop zone's front end is never torn down mid-upload),
`content/dropzone.py` + `content/dropzone.js` (the two anywidgets and their
shared ESM front end), `content/fast_centroid.py` (the `FAST_CENTROID` code
from `docs/speedup-plan-2026-08.md` §5, lifted verbatim out of
`watch_photometry.ipynb` cell 5 so both paths share it),
`content/spike_comm.ipynb` (times binary comm buffers in both directions so
`CHUNK_BYTES` can be set from data), `docs/dashboard.md` (architecture +
protocol + known limits), `pytest.ini`, `tests/` (80 Python tests in 5
files) and `tests/js/dropzone.test.mjs` (11 tests, `node --test`, no npm
deps).

Config: `pixi.toml` gained `anywidget==0.11.0`, `pytest` and `nodejs` in
`[dependencies]`, `test`/`test-js` tasks, and a separate `dash` feature
environment carrying `voici` — `voici 0.10.0` pins `jupyterlite-core
>=0.7,<0.8` while the default env resolves `0.8.1`, so putting voici in the
default environment would silently downgrade the JupyterLab dev site.
`environment.yml` gained `anywidget==0.11.0` in the conda `dependencies:`
block (noarch, as are its three deps) pinned to match — a version mismatch
between the two fails silently, because `jupyter lite build` copies the
prebuilt front end out of the host env while the kernel imports the other
one. `.gitignore` gained `dist-dash/`.

**What the tests cover, and what they deliberately don't.** The 80 Python
tests (`tests/test_chunk_assembly.py`, `test_dashboard_flow.py`,
`test_metadata.py`, `test_run_state.py`, `test_zip.py`) exercise
`content/photom_dashboard.py` end to end against a `FakeWidget` standing in
for anywidget's comm and an injected `process_frame` callable standing in
for bandaid — metadata validation, out-of-order/duplicate/malformed chunk
handling, the manifest→chunk→ack→file_done→run_done message sequence,
cancel, and zip building. They deliberately do **not** touch
`content/dashboard_view.py` (the ipywidgets shell — untestable without a
running front end and explicitly out of scope per its own module
docstring), the real bandaid pipeline (`make_bandaid_processor`, which
imports numpy/astropy/bandaid and is only reachable in the browser), or
anything that needs an actual browser (anywidget's JS side, MEMFS, comm
buffers). The 11 JS tests (`tests/js/dropzone.test.mjs`, Node's built-in
`node --test`) cover `content/dropzone.js`'s pure functions —
`isFitsName`, `collectEntries` (including Chromium's 100-entries-per-call
`readEntries()` batching), `sliceChunks` — against faked
`FileSystemEntry`/`DataTransferItem` objects, not a real drag-and-drop or a
real anywidget model.

**Verified on this machine**: `pixi run test` → 80 passed; `pixi run
test-js` → 11 passed. The two pixi environments resolve as designed:
default resolves `jupyterlite-core 0.8.1` + `anywidget 0.11.0`; the `dash`
environment resolves `jupyterlite-core 0.7.6` + `voici 0.10.0` +
`voici_core 0.10.0` + `anywidget 0.11.0`. **The build gate passed**:
`dist-dash/` exists (`pixi run build-dash` has been run), including
`dist-dash/voici/render/photometry_dashboard.html` and
`dist-dash/files/photometry_dashboard.ipynb` — this proves `anywidget`
resolves in both the host build env (`dash`) and the emscripten kernel env
(`environment.yml`) at the same pinned version, the exact failure mode the
version-pin comments above are guarding against.

**Browser status** — (b) was settled in the browser on 2026-08-11 and (a)
was half settled the same day; (c) and (d) are still open. Nothing in the
host verification above touches a real browser, so these are the items
that matter:

(a) That a 4 MB binary comm buffer round-trips on xeus-wasm under Voici at
    all, and at what throughput. **The "at all" half is resolved
    2026-08-11, in the browser: it does.** `content/spike_comm.ipynb` was
    run at all five sizes (64 KiB, 256 KiB, 1 MiB, 4 MiB, 4,150,000 B — a
    real Seestar frame) in both directions and every one reported
    `ok=True`, i.e. received length matched requested length, including a
    single 4 MiB buffer. Binary comm does not truncate or wedge here, so
    the documented base64-over-JSON fallback (~33% overhead) is not
    needed.

    **The throughput half is still open, because a stale `dist/` was
    served, and the notebook's own printed verdict on it is wrong.** It
    concluded "4 MiB is meaningfully cheaper per byte — raising
    `CHUNK_BYTES` would pay off"; that does not follow from the run. The
    driver cell in `content/` keeps one transfer in flight at a time
    (`_pump`/`_QUEUE`) specifically so each row is an independent round
    trip — its comment spells out that firing all ten at once makes every
    trip after the first include the cost of draining the earlier
    payloads. That pacing was added to `content/spike_comm.ipynb` at
    10:22:19; the `dist/` that `pixi run serve` was serving had been built
    at 10:19:31, so the browser got a pre-pacing copy that fires all ten
    requests in one burst (the executed notebook's code cells are
    byte-identical to `dist/files/spike_comm.ipynb`; `dist-dash/` was
    current and would have been fine). The output shows the consequence:
    all ten round trips took 0.038–0.053 s, a 1.4× spread across a 64×
    range of sizes, i.e. ten timestamps from one queue draining in a
    single ~50 ms window rather than ten measurements. The `MB/s` column
    is just `nbytes / 0.045 s`, and the "3.98× cheaper per byte at 4 MiB"
    figure is that fixed divisor restated.

    So MB/s in each direction is still unmeasured and still needs to be
    recorded here. `CHUNK_BYTES` stays at `1 << 20` — not shown optimal,
    just unchallenged. To settle it: **`pixi run build` first**, then
    `pixi run serve` → `localhost:8000` → run the cells in order. The
    per-size `seconds` column is the output that matters, not `MB/s`, and
    it should climb with transfer size; flat ~45 ms across all five sizes
    means the served build is stale again.
(b) ~~That anywidget custom comm messages behave identically under Voici as
    under plain JupyterLab.~~ **Resolved 2026-08-11, in the browser.** The
    dashboard rendered at `/voici/render/photometry_dashboard.html`, the
    metadata form armed the drop zone, a dropped folder uploaded over the
    comm, and the pipeline ran: weights downloaded (39.2 MB), fast
    centroiding installed, batch prep produced 388 photometry stars, and
    the one-shot ordering check reported `194/388 stars on-frame, CNN on
    100`. That on-frame count matches the native measurement in
    `docs/speedup-plan-2026-08.md` §3 exactly, so the WCS projection and
    the 8 px margin behave the same in the browser as natively. This was
    the largest single unknown in the design — anywidget under JupyterLite
    is documented to work only when installed in the distribution, and
    Voici adds Voilà's rendering layer on top of that; both hold.
(c) The acceptance criterion for correctness: unzip the downloaded
    starlists and `diff -r` against `results/*.star` from a
    `watch_photometry.ipynb` run on the same Qatar-8 folder with the same
    metadata, expecting byte-identical output. Not yet run.
(d) The per-frame time, which is the whole performance premise for this
    dashboard: it should beat 3.4 s/frame (the notebook path's
    filesystem-sink-fixed steady state, PROGRESS.md 2026-07-29) if taking
    images off the contents drive entirely is the free speedup it looks
    like on paper. Not yet measured; the number belongs here once it is.
    **The first browser run could not answer this**: the dashboard logged
    only skips, so successful frames left no trace but an advancing
    counter. Fixed in `9132dc6` — `PhotometryDashboard` now times each
    frame around `FrameProcessor.run`, `RunState` keeps the times and
    exposes a median (median, not mean: browser stalls throw multi-second
    outliers, one 9.1 s frame in the 67-frame profile), the progress line
    shows `median N.N s/frame`, and `make_bandaid_processor` logs the
    per-frame detail line the watch notebook printed (index, seconds,
    name, star count, FWHM). `dist-dash/` was rebuilt against this, so the
    next run reports its own timing. Note frame 1 carries batch prep and
    the Gaia cone search and will be far slower than the steady state.

**Known accepted regressions** relative to the watch-loop notebooks:

- **No resume across a page reload.** `watch_uploads.ipynb`/
  `watch_photometry.ipynb` process files already sitting in the contents
  drive's `incoming/`, backed by IndexedDB, so a reload just restarts
  polling against whatever's still there. The dashboard's drop is a
  one-shot JS enumeration streamed straight into MEMFS; a reload loses the
  in-flight run with no way to pick back up mid-folder.
- **Cancel lands at frame granularity (~3.4 s).** A frame runs synchronously
  inside a single comm message handler (`PhotometryDashboard._on_chunk`),
  and the kernel only processes comm messages while idle, so a `cancel`
  message sent mid-frame is not observed until that frame's handler
  returns.

# PR #2 review fixes: the agreed six-item batch (2026-08-18)

The critical-review pass on PR #2 (Copilot's 9 comments + the multi-agent
review's 13, all replied to on GitHub) converged on a six-item fix batch;
this lands all of it. One design question was settled along the way: rather
than *detecting* duplicate basenames across subfolders, the front end now
refuses anything but a **single flat folder** (one folder per drop, FITS
files directly inside it), which makes the collision structurally
impossible; `_on_manifest` refuses duplicate-basename manifests as a
backstop for any other front end.

1. **Per-drop state reset.** `make_bandaid_processor` returns a
   `process_frame` with a `reset()` hook (clears the cached batch prep,
   re-arms `fast_centroid`'s one-shot check); `DashboardView._on_new_run`
   calls it on every manifest, so a second folder re-preps from its own
   first frame instead of running against the previous folder's catalog.
   The same hook clears a new pipeline-setup-failure latch: the first setup
   exception (weights download, bandaid import) logs loudly and every later
   frame in that run skips immediately with "pipeline setup failed
   earlier", so a 350-frame folder drains in seconds instead of retrying a
   39 MB download per frame. Re-dropping retries setup exactly once.
2. **Collision-proof uploads.** The flat-folder rule above, plus a
   `completed` set in `ChunkAssembler`: a chunk stream restarting at index
   0 for an already-finished name raises `ProtocolError` instead of
   double-counting (which could flip the run to "done" with a manifest
   entry still un-uploaded).
3. **`results/` lifecycle.** Cleared once per kernel session, on the first
   manifest; drops within a session stay additive, and the done panel now
   states how many `.star` files the zip will actually contain, so the
   counters and the zip can no longer silently disagree.
4. **Drop-zone guards.** Empty drops, loose files (`some(isFile)` — a
   folder-plus-stray drop is now rejected, not silently partially
   uploaded), multi-folder drops, and 0-byte files are all handled
   client-side with specific messages; `_on_manifest` refuses empty
   manifests (previously wedged the state machine at "running" forever)
   and immediately skips 0-size entries; both kernel waits have timeouts
   (ack 60 s, file_done 10 min — the first frame legitimately takes
   minutes) that cancel the run and say to reload; and a keyboard-
   accessible "choose a folder" button (`webkitdirectory`) feeds the same
   upload path.
5. **`fast_centroid` consolidation.** `watch_photometry.ipynb` now imports
   `content/fast_centroid.py` (the inline cell-5 copy, already diverged, is
   gone — README's "one implementation" claim is now true), the
   `fast_centroid=False` toggle is actually wired (install always, sync the
   module flag; the wrapper delegates to stock when False), edge-band stars
   are plane-corrected instead of left at their projected position (the
   stock path returns garbage in that band — measured, notebook validation
   cell), the sparse-fit fallback keeps the bright CNN centroids and
   re-runs the original only on the faint rows, and
   `tests/test_fast_centroid.py` (22 tests) covers the numerics — numpy is
   now a host pixi dependency for exactly that file.
6. **Small stuff.** Chunk payloads are written as memoryviews (no
   `.tobytes()` copy); the weights download writes to a temp name and
   `os.replace`s into place, with the URL built from `bandaid.ballet`'s own
   pinned repo/revision constants; the setup form is shown whenever a run
   is not active (metadata editable between folders, as designed);
   `spike_comm.ipynb` now crc32-verifies payloads on both receivers (the
   2026-08-11 "intact" was length-only; the planned throughput rerun will
   earn the word); docs de-numbered the test counts and rewrote the §9
   open-questions list down to what is actually open (comm throughput,
   end-to-end per-frame time).

Suite after the batch: 122 pytest + 16 JS tests, all passing natively.
Still open, unchanged by this batch: the spike throughput rerun (rebuild
first) and reading a real median s/frame off a browser run.
# PR #2 review fixes: the second batch (2026-08-18)

The remaining review threads — the second critical review's five inline
comments and Copilot's second review, including its five suppressed
low-confidence comments — were answered on GitHub and, on approval, land
here. First step was merging the diverged remote head `c35caa7`, whose
upload-loop cancel-on-error, `handle_message` guard, and claim-before-
enumeration drop-handler fix came in with the merge.

1. **Windowed upload.** The upload loop no longer serializes upload against
   photometry: the sender runs up to one file ahead of the kernel
   (`DONE_LOOKAHEAD = 2` outstanding `file_done`s), reading and queueing the
   next file while the current frame computes; `ack`s are collected
   asynchronously and serve as wedge detection. (Merely dropping the
   `file_done` barrier would have gained almost nothing — acks are sent
   before processing, so only one chunk can queue behind a compute.) Two
   consequences, documented in docs/dashboard.md §3: a single 10-minute
   timeout tier for both waits, since an ack now legitimately arrives a
   whole frame's compute after its chunk; and a kernel comm backlog bounded
   at about one file's bytes — the price of the overlap.
2. **Kernel guards.** `_on_cancel` is a no-op unless a run is active, so a
   queued cancel arriving after `run_done` no longer relabels a finished
   run Stopped; `handle_message` parses inside its `try`, so a non-mapping
   message becomes an error reply instead of an `AttributeError` out of the
   comm handler; chunks are refused when no run is active and when their
   name is not in the accepted manifest (count-based `finished` could
   otherwise complete with an announced file silently missing from the
   zip); and every protocol name flows through one backslash-tolerant
   `protocol_name`, so manifest, chunks, `RunState`, and assembler agree
   even on Windows-style relative paths from a foreign front end.
3. **Skip-line reset.** The view zeroes `_seen_skips` in its new-run hook
   instead of inferring a reset from a shrinking skip list — the heuristic
   never fired when a new run's first `_changed` already carried as many
   skips as the last run ended with, which the manifest's zero-byte-skip
   path can produce.
4. **Empty `bright_idx` guard.** A frame whose aligned stars are all
   off-frame or inside the margin band gets its projected positions back
   instead of handing the stock centroider a shape-(0, 2) array it crashes
   on (empty zip → 1-D array → `AxisError`); covered in
   `tests/test_fast_centroid.py`.
5. **`ballet_sgemm.py`.** The Ballet CNN loader (weights download/cache
   plus the sgemm-routed `SgemmBallet`) is extracted out of
   `photom_dashboard.py` into a module both front ends import; the
   notebook's weights cell — the older, already-drifted copy (hardcoded
   URL, non-atomic write) — now imports it too, closing the last inline
   duplicate.

Also recorded, belatedly: the 2026-08-10 fast-centroid work added the
implementation and validation cells to `watch_photometry.ipynb`, and no
entry logged that notebook change at the time — docs/dashboard.md and the
2026-08-11 entry above both claimed the notebook untouched, and both are
now corrected.

Suite after the batch: 142 pytest + 16 JS tests, all passing natively.
# PR #2 review fixes: the third batch (2026-08-19)

Backfilled: this round landed as `3e19b64` without an entry. The ten
thumbs-up'd fixes from the third critical review, in brief:

1. **`ballet_sgemm` vs the pinned bandaid branch.** NumpyBallet and the
   pooling helper are imported from `bandaid.ballet` (the branch renamed
   `ballet_numpy` with no shim), the notebook's cell-2 import gets the same
   fix, and the cached weights `.npz` is validated before it is trusted —
   corrupt caches are deleted and re-downloaded. A new AST-based
   `tests/test_bandaid_api.py` pins the imported names to bandaid's source.
2. **Ack batching.** `dropzone.js` drains acks per file as the
   `DONE_LOOKAHEAD` window advances, bounding the kernel comm backlog to the
   window; validate-then-upload deduplicated into `validateAndUpload`;
   `byPath` hoisted, exported, and tested.
3. **`env_setup.py`.** The five environment knobs extracted into one home
   shared by the dashboard and the notebook's cell 2.
4. **`LazyProcessor`.** The pipeline-setup-failure latch moved out of the
   untested view into `photom_dashboard.py`, with six new tests.
5. **Dispatch table.** One `_HANDLERS` table consulted by both
   `handle_message` and `_report_failure`, so a message kind's error channel
   cannot drift from its handler; `zip_widget` is required and the dead
   defensive branches are gone.

Suite after the batch: 149 pytest + 17 JS tests, all passing natively.
# Per-run results isolation (2026-08-19)

The three remaining review threads on PR #2 were one design decision —
`results/` accumulated across drops, so a second dropped folder could
silently overwrite or shadow the first's starlists — settled with Matt on
the `:485` thread: each accepted manifest now writes into its own
subdirectory of `results/`, named after the dropped folder, and each run
downloads as its own zip.

1. **Per-run directories.** The manifest gains a `folder` field
   (`dropzone.js` sends the dropped folder's name; `validateFound` now also
   refuses a picker selection spanning two top-level folders, closing the
   one path the drop handler's one-folder rule did not cover). The kernel
   sanitizes `folder` through `protocol_name` as untrusted input (fallback
   `run`) and disambiguates `foo`, `foo (1)`, `foo (2)` via `_run_dir_name`;
   `make_bandaid_processor` accepts a callable `results_dir` so the
   once-per-session processor writes each frame into the current run's
   directory. Session-start clearing now prunes the previous session's
   emptied run dirs too, so a fresh `foo` is not pushed to `foo (1)` by a
   husk.
2. **Validate-first manifest handling.** `_on_manifest` parses names,
   sizes, and `folder` into locals before touching disk or state, so a
   malformed size is an `error` reply with the previous results intact —
   previously it could clear `results/` and half-seed `RunState` on the
   way to raising. `RunState.seed(names, sizes)` takes the pre-parsed
   lists and no longer parses anything itself.
3. **Stem-keyed collision check.** The duplicate check is keyed on the
   output stem rather than the raw basename, so `a.fit` + `a.fits` — which
   would both write `a.star` — are refused with a message naming every
   colliding group. Within-run stem uniqueness is what makes
   `build_results_zip`'s flatten-to-basenames behavior (unchanged) correct
   per run.
4. **Per-run downloads.** `zip_request` gains an optional `run`
   (membership in the session's own run list is the traversal guard;
   omitted means most recent), the zip is named `<run>-starlists.zip`, and
   `ZipDownload` gains a synced `runs` trait (most-recent-last) feeding a
   chooser `<select>` that stays hidden below two runs. Runs with no
   `.star` files are not offered. The done panel reports the current run's
   zip count plus the session's night count.

Suite after the batch: 163 pytest + 19 JS tests, all passing natively.
# Browser-verification fixes: chooser default + bandaid fetch (2026-08-19)

Two fixes out of the first end-to-end browser check of the per-run batch:

1. **Chooser pinned to night 1.** The run chooser kept "the current
   selection if still present" -- but the hidden single-run select already
   carried a default-assigned value, so after a second run the chooser (and
   the download) stayed on the first run forever. Selection policy is now
   the exported, tested `pickRun(runs, previous, userPicked)`: a run the
   *user* picked sticks; anything else follows the newest run. Verified in
   the browser: default download is the newest run's zip, manually choosing
   the first run downloads that one.
2. **`fetch-bandaid` chased a deleted branch.** bandaid PR #94 merged
   `numpy-ballet` into main and the branch is gone, so the clone fallback
   died. The task now tracks `main`; d1de73f (the reviewed pin) is an
   ancestor, ballet.py is untouched since, the eloy pin is unchanged, and
   the AST guard in tests/test_bandaid_api.py now runs for real against
   main's ballet.py (it had nothing to check before the clone existed).

Suite after the batch: 163 pytest + 23 JS tests, all passing natively.
# Browser verification complete + the leftover agreed batch (2026-08-19)

The second browser round finished every remaining check on the per-run
batch: a differently-named third folder (chooser lists runs by name,
defaults to newest, night count increments), a two-folder Finder drag
refused with "Drop one folder at a time.", the duplicate-stem folder
refused with the collision message, flat per-run zips, and the first real
per-frame numbers off the dashboard: ~1.7 s/frame (small FWHM) to
~2.0 s/frame (larger FWHM) on Qatar-8.

That round also caught one new bug, fixed as its own commit: the kernel's
manifest refusal was being overwritten in the status line by the "no
active run to receive chunks" echoes from chunks the windowed sender had
already fired behind the refused manifest. First error now wins per
upload (exported `makeErrorLatch`, re-armed per manifest, 3 JS tests).

The rest of this batch clears every agreed-but-unscheduled item from the
PR #2 review summary:

1. **Dropzone watchdog hardening.** The upload loop's catch path now
   drains all abandoned waiters (settling clears their 10-minute
   watchdog timers), a per-upload `runCounter` keeps any stale watchdog
   that fires anyway from cancelling a healthy later run, and the
   watchdog's own `cancel` send is wrapped in try/catch so a dead comm
   can't leave the awaited promise pending forever.
2. **`_escape` is `html.escape`.** `dashboard_view._escape` was exactly
   `html.escape(quote=False)`'s three replacements; it now calls it.
3. **`_fc_peak3x3` reuse.** On the frame that runs the one-shot
   catalog-order check, the rank-by-image fallback reuses the peaks the
   check just computed instead of recomputing them over the same rows.
4. **spike_comm CRC out of the timed window.** The down direction now
   sends a pre-CRC `down_arrived` (stops the Python round-trip clock)
   followed by the post-CRC `down_done` verdict; previously the O(size)
   JS crc32 sat inside the measured window, asymmetrically between the
   1 MiB and 4 MiB cases the notebook exists to compare. The results
   cell treats a timed-but-unverdicted row as not yet arrived. The
   throughput rerun itself is still pending (rebuild `dist/` first).
5. **Doc anchors.** `docs/dashboard.md`'s exact line-range citations are
   replaced with function/class-name anchors (`PhotometryDashboard._on_manifest`
   style) so the map can't rot the way three review rounds caught it
   rotting; same for the stale `dropzone.js` range in
   `PhotometryDashboard`'s docstring and the `eloy/centroid.py:80` ref in
   `fast_centroid.py`. The measured s/frame numbers and the
   now-seven-strong JS pure-function list landed in the doc too.

Suite after the batch: 163 pytest + 26 JS tests, all passing natively.

# spike_comm wedge diagnosed: first message raced the widget render (2026-08-22)

The throughput rerun (fresh incognito window, dist rebuilt 2026-08-21)
wedged with every row at "(no reply yet)": the driver cell reported all
ten transfers queued, and not one reply ever arrived. The executed
notebook Matt saved shows why. The driver cell called `display(widget)`
and then `_pump()` — putting the first 64 KiB `down` on the wire — in the
same cell, milliseconds apart. On the front end, the `msg:custom` handler
only exists once `render()` has run (display_data processed, anywidget's
ESM dynamically imported, view attached), and a custom message that
reaches the model before then is dropped with no error on either side.
With exactly one transfer in flight and each started by the reply to the
previous, losing the first message wedges the entire queue forever.

The cold-cache incognito window (recommended to dodge the 2026-08-11
service-worker/IndexedDB staleness trap) is what flipped the race: view
setup is much slower on a cold profile, so the `down` reliably arrived
before the handler existed. The warm-profile 2026-08-11 run won the same
race by luck. Staleness itself is ruled out this time — the notebook Matt
executed is byte-identical to `content/spike_comm.ipynb` and to the baked
`dist/files/` copy, and the widget/driver protocol is self-contained in
the notebook anyway.

Fix (notebook only, no dashboard code involved — the dashboard never hits
this because its first kernel→JS custom message is always a reaction to a
user action long after render):

- **`ready` handshake.** JS sends `{type:'ready'}` from `render()`,
  strictly after registering `onCustomMessage`; the driver cell no longer
  calls `_pump()` directly, and `_on_msg` starts the queue on the first
  `ready` (a `_STARTED` guard ignores duplicates from re-rendered views).
- **Results cell distinguishes the three stall states.** "(no reply
  yet)" (transfer lost), "(CRC verdict pending)" with the measured time
  (`down_arrived` landed, `down_done` didn't), and a banner when `ready`
  itself never arrived (view never rendered — check the browser console).
  Previously all three printed identically, which is why the wedge gave
  no clue about where it broke.

`docs/dashboard.md` §8 records the handshake. The rerun itself is still
pending; `dist/` rebuilt with the fixed notebook.

# spike_comm throughput measured for real (2026-08-22)

With the `ready` handshake in place, a clean run finally happened — served
from a **fresh port** (new browser origin), which turned out to be the
missing trick: Matt's first post-fix attempt on :8000 still executed the
pre-fix notebook because Chrome's incognito storage is shared across all
incognito windows until the last one closes, so the IndexedDB drive copy
from the wedged morning run shadowed the rebuilt build. A new port
sidesteps every layer of that (service worker, drive copy) by
construction; worth remembering for any future "did my rebuild take?"
doubt.

The numbers (all rows `ok=True`, crc32-verified content both directions;
full table in `docs/dashboard.md` §8 and the notebook's fill-in cell):
~0.007 s per round trip at 64 KiB rising to ~0.02 s at 4 MiB; 1 MiB moves
at 184/94 MB/s (down/up), 4 MiB at 234/181, the real 4,150,000-byte frame
size at 221/194. Per-byte ratio 1 MiB vs 4 MiB = 1.64×, above the verdict
cell's 1.2× threshold — but the table's shape shows that is a ~6–7 ms
fixed per-message overhead amortizing, not a serialization cliff, and in
absolute terms comm is ~44 ms of a ~1.7–2.0 s frame (~1%). Recommendation
recorded in the doc: **keep `CHUNK_BYTES = 1 << 20`**; the ~3 MiB of extra
peak wasm-heap memory a 4 MiB chunk would pin is not worth ~20 ms/frame.

This closes the last open item from the PR #2 era backlog. (The 4 MiB
"survives the trip" question, half-settled length-only on 2026-08-11, is
now fully settled with content verification.)

# bandaid's position policy replaces fast_centroid (2026-10-07)

Issue #6 found the dashboard and the bandaid CLI disagreeing on 8–15 % of
star-list rows, all traced to this repo's `fast_centroid` monkeypatch of
`bandaid.photometry.centroid_stars`. A follow-up showed the plane-fit
positions were the more accurate ones, so the policy moved into bandaid
itself (bandaid PR #147, merge `33bebf5`): `CentroidConfig.model_faint_positions`,
on by default, keeps CNN centroids for the brightest ~30 catalog stars by
Gaia G (batch-fixed `g_cut`) plus forced targets and gives every other star
its WCS-projected position plus a per-frame offset plane. bandaid PR #146
added `PhotometryConfig.edge_margin_px` (10 px), dropping catalog stars near
or off a frame edge before centroiding. Validation on six fields is in
bandaid's `centroid_policy_validation/PR3b_validation.md`; design notes in
bandaid's `docs/measured_vs_modelled_positions.md`.

Changes here:

1. **bandaid pinned.** `pixi.toml`'s `fetch-bandaid` checks out `33bebf5`
   (detached HEAD) instead of tracking `main`.
2. **`gaia_g`/`g_cut` threaded.** `make_bandaid_processor` passes
   `input_gaia_g=prep.gaia_g, g_cut=prep.g_cut` to `process_one_image`,
   exactly as the CLI does; bandaid raises `ValueError` without them while
   the policy is on.
3. **`fast_centroid` removed.** `content/fast_centroid.py`,
   `tests/test_fast_centroid.py`, and the `fast_centroid=` parameter on
   `make_bandaid_processor`, `run_dashboard` and `DashboardView` are gone,
   and with them the host `numpy` pixi dependency. Dashboard and CLI now
   run the same centroid policy.

Result of rerunning the issue #6 comparison on the 155-frame LS Psc subset
with both routes at `33bebf5` (`docs/issue6-recheck-2026-10-07.md`): unmatched
rows fell from 2.7–6.5 % per filter to ≤ 0.05 % (4–7 rows per filter), and
swapping the dashboard's `SgemmBallet` for bandaid's numpy `Ballet` makes all
155 `.star` files byte-identical to the CLI's. The residual is float32
round-off between the two CNN backends (≤ 1.4e-6 px), which moves the fitted
FWHM, and so the aperture, on most frames by ~1e-5 relative and on one frame
by 2.5 %. Whether to make the dashboard use bandaid's own `Ballet`, or to pin
`SgemmBallet` bit-for-bit to it, is issue #8; `docs/dashboard.md` is the one
place the residual is described.

PR #7 review fixes (Copilot plus an adversarial pass):

1. **Watch notebook target lookup.** bandaid at `33bebf5` drops catalog
   stars within the edge margin, or off frame, *per frame*
   (`_drop_edge_catalog_stars` in `prepare_image`), so a row index found at
   batch prep no longer points at the same star in every frame; the old
   `l4[target_idx]` could print another star's counts, or raise `IndexError`
   after the `.star` was written and get the frame retried five times as
   "unreadable". The notebook now keeps the catalog star's own coordinates
   from prep and matches them in each frame's `ra`/`dec` columns (which
   bandaid copies through unchanged, so a 0.01 arcsec tolerance is float
   slack, the same rule bandaid's `n_forced_measured` uses), recording
   `None` for frames where bandaid dropped the target; the light curve
   skips those frames.
2. **One bandaid call site.** `make_bandaid_processor` grew `cnn=` and
   `on_result=` keyword arguments and the notebook builds its processor
   from it instead of carrying its own copy of the
   `prepare_batch` → `check_frame_consistency` → `process_one_image` →
   `write_starlist_set` sequence, so the next bandaid signature change has
   one call to update.
3. **`fetch-*` pixi tasks** clone only when the checkout is missing instead
   of `cmd 2>/dev/null || git clone`, which hid the real error and then
   failed on "destination path already exists".
4. **Stale text**: "agree by construction" / "row for row" softened to
   "same centroid policy" in README, this file, `docs/dashboard.md` and the
   processor comment; "fast-centroid one-shot" comments in
   `dashboard_view.py` and `LazyProcessor.reset` trimmed; the notebook's
   row-order guarantee, `numpy-ballet` intro and "CNN centroiding of all
   stars" timer label corrected.
5. **Stage timer follow-ups** (Copilot's second pass on PR #7): the
   notebook's `centroid` stage now wraps `centroid_with_catalog_model`,
   the whole position policy, rather than `centroid_stars` alone, which
   had charged the offset-plane fit to "other" since the pin; and
   `make_bandaid_processor` grew an `on_prep(prep)` hook, called right
   after `prepare_batch` succeeds, where the notebook fixes the target
   star and restarts its stage clock, so the first frame's sample no
   longer carries batch prep's calib/detect/fwhm/cnn time and the Gaia
   lookup. (Moving prep inside `process_frame` in item 2 had removed the
   old reset point.)

# Tab-visibility warnings for the dashboard (2026-10-10)

Issue #9: a dashboard run slows ~7× while its tab is hidden, because Chrome
throttles a background tab's main thread and every widget-comm message
passes through it. The only hint was one sentence in the setup
instructions, and those are hidden for the whole running phase, which is
exactly when it matters. Five layered warnings now cover it, all scoped to a
run (nothing fires in setup or between runs). Branch
`feature/tab-visibility-warnings`; details in `docs/dashboard.md` §3, §4,
§9 and §10.

1. **One number.** `SLOWDOWN_FACTOR = 7` in `photom_dashboard.py` (with
   `HIDDEN_NOTICE_MIN_MS = 2000`) is the only place the factor lives. It
   reaches the front end as a synced `DropZone.slowdown_factor` trait that
   `attach()` pushes, like `chunk_bytes`, so the JS copy and the Python copy
   cannot drift. The 7 was measured on the notebook path, not the
   dashboard; this is where to change it once the dashboard is measured.
2. **Pre-run dialog.** A `<dialog>` opened from `validateAndUpload`, so the
   drop and picker paths both get it; only the start button starts the run.
   "Don't show this again" is kept in `localStorage` under a versioned key
   (`browser-photom:dashboard:skip-tab-warning:v1`) so reworded copy can be
   shown again, and every storage access is wrapped because it can throw.
   The picker's `change` handler now claims `uploading` around the await,
   as the drop handler did, so a drop behind the open dialog can't start a
   second run.
3. **Run-panel notice and on-return banner, painted by Python.** Python
   hides the drop-zone widget for the whole run, so anything shown during
   or after the run can't live in it. The notice shows only while running;
   the banner (how long hidden, how many frames finished meanwhile, totalled
   per run, with Dismiss) persists into the done panel until dismissed or
   the next drop, because the run usually finishes while the user is away.
4. **`hidden_episode` message.** The front end sends `{type:
   'hidden_episode', hidden_ms, frames}` whenever a hidden interval that
   began during a run ends, including after the run finished; the kernel
   accepts it in any phase. Its failure reply is `hidden_episode_error`,
   not `error`, because the front end treats `error` as fatal and would
   cancel a live run over a banner; malformed payloads are dropped
   silently, and episodes under 2 s with no frames finished are not
   reported. The frame count is taken in JS from `file_done` arrivals while
   hidden, so it can be off by a frame or two.
5. **Toast and tab title.** A one-time toast on `document.body` when the
   pointer leaves the page mid-run (document `mouseout` with a null
   `relatedTarget` — a heuristic MDN does not document, so it only drives a
   hint, auto-dismissed after 15 s), and a `⚠ Slowed ~7× – switch back`
   title prefix while hidden mid-run, restored on return or at run end, and
   only if the title is still the one we set.
6. **Teardown.** Every document listener hangs off one `AbortController`
   chained to anywidget's render `signal`; aborting it closes an open
   dialog, restores the title and removes the toast, so a re-rendered view
   leaves nothing behind.

Tests: 25 new JS tests for the DOM-free helpers (`makeTabWatch`,
`hiddenTitle`, `tabWarningText`, `dialogChoseStart`, `isViewportExit`,
`readSkipTabWarning`/`writeSkipTabWarning`); a tab-visibility section in
`tests/test_dashboard_flow.py`; and two new files, `tests/test_tab_visibility.py`
(text builders) and `tests/test_dashboard_view.py`, the first tests of
`DashboardView` itself, built headlessly with messages injected through the
drop zone's comm handler (needs ipywidgets/anywidget, which the default pixi
env has). `pixi run test-js` (51) and `pixi run test` (198) pass.

Known limits: a keyboard tab switch gives no early nudge (the dialog,
notice, title and banner still cover it); Chrome's occlusion tracking on
macOS and Windows can treat a fully covered window as hidden; and timers
under throttling, including the 10-minute watchdog, fire late, never early.

**Verified in a browser (2026-10-10).** Matt ran the plan's hand checks
against `pixi run build-dash && pixi run serve-dash` and found the wiring
working: the dialog on both paths with Esc and Cancel leaving the zone
armed, the skip flag surviving a reload, the one-time toast, the title
change and restore, and the banner on return, on the done panel and
cleared by the next drop. One finding: a tab in its own window is also
throttled when other windows cover it completely, which is Chrome's
occlusion tracking (`docs/dashboard.md` §9). "Leave that window open" was
therefore the wrong advice; the setup instructions, the running notice and
the README now say to keep at least part of the window uncovered, as the
dialog already did.

**Review fixes (2026-10-12).** PR #10's review (four findings from an
adversarial pass, two from Copilot) led to six small changes, all approved on
GitHub first: the tab watch is discarded instead of capped when the kernel
refuses the manifest (first `ack`/`file_done` marks acceptance), so time
hidden during a refused drop no longer lands on the previous run's banner;
the banner drops "keep this tab visible until the run finishes" once the
phase is done or cancelled; the dialog's cause list now includes a covered
window like the other three copies; a "Show the tab warning again" button
under the drop zone undoes "Don't show this again"; the dialog is named for
screen readers via `aria-labelledby`/`aria-describedby`; and a nonpositive
`slowdown_factor` raises `ValueError` rather than letting the JS fallback and
the Python copy quote different numbers. `pixi run test-js` (54) and
`pixi run test` (205) pass.

# Refused manifest no longer locks the drop zone for ten minutes (2026-10-12)

Issue #11, found while verifying the refused-manifest finding on PR #10.
A kernel `error` unwinds the upload loop by rejecting the pending waiters,
but the refusal can land during the loop's *first* chunk read, before any
waiter has been registered. The error latch then latched it and painted
the status line, but the loop's failure slot stayed empty: it sent chunk 0
for a run the kernel never seeded, the "no active run to receive chunks"
echoes were swallowed by the latch, no ack ever came, and only the
600 s `KERNEL_TIMEOUT_MS` watchdog released the zone -- overwriting the
real reason with "kernel not responding -- reload the page", which was
wrong. Rare (the reply has to beat one `arrayBuffer()` read of at most
1 MiB), but a ten-minute lockout with misleading advice when it hits.

Fix: `makeErrorLatch` now keeps the first error of the run (`trip(err)`
stores it, `error()` returns it, `arm()` clears it) and the loop's
`rethrow()` throws `failure || errorLatch.error()`. The `rethrow()`
straight after each chunk read therefore does what its comment always
promised, and the loop's existing catch sends the `cancel` and releases
the zone. No new state in `renderDropZone`: the issue's proposed
`kernelFailure` slot is the latch's stored error, which also keeps the
testable part in the exported helper. Three JS tests cover keeping the
first error over its echoes, clearing it on re-arm, and `trip()` with no
error. `docs/dashboard.md` §3 explains why the watchdog is the last
resort rather than the refused-manifest path. Matt's hand check with an
`a.fit`/`a.fits` folder passed, though as the review below notes it
exercised the ordinary unwind path, not the race.

**Adversarial review (2026-10-12).** A fresh subagent reviewed PR #12 and
posted on GitHub. Its first finding was applied: the three latch tests
pinned the helper only, so deleting the latch lookup from `rethrow()`
left every test green. The failure slot (`guard`/`rethrow`) is now the
exported `makeRunFailure(latch)`, made fresh per run by `startUpload`,
with four tests: a latched error nobody was waiting for is rethrown, the
first guarded rejection wins and later ones are swallowed, a guarded
failure takes precedence over the latch, and a re-armed latch gives the
next run a clean slot. Two findings left as notes: the hand check does
not reach the first-read window without a forced delay, and a kernel
error from run N arriving in run N+1's first-read window (errors carry no
run id) would now unwind N+1 where before it only painted the status
line; a real fix needs run-scoped kernel errors.

# bandaid pin moved to b7fb737 (2026-10-13)

The dashboard's bandaid pin moves from 33bebf5 (the PR #147 merge) to
b7fb737, the PR #154 merge, eleven commits later. What comes with it:

- **PR #154, stable FWHM fit (bandaid #150).** The Gaussian fit of the
  stacked PSF now runs to floating-point noise and lives in bandaid
  (`_gaussian_fwhm`). This was the amplifier behind issue #8's worst case:
  float32 round-off between the CNN backends is at most 1.4e-6 px, but
  the old fit turned it into a 2.5 % FWHM change on one LS Psc frame. With
  the fit stable, the residual between the dashboard and the CLI should
  collapse to the handful of rows per filter that sit on the SNR cut.
- **PR #153, `CentroidPlaneError`.** A frame whose offset plane fits its
  own CNN stars with rms above `CentroidConfig.max_plane_rms_pix` (1.0) is
  skipped instead of photometered at poorly modelled positions. It is a
  `FrameError` subclass, so `make_bandaid_processor`'s existing
  `except FrameError` reports it as that frame's skip reason with no code
  change here.
- **PRs #151 and #152.** Quieter command-line warnings and `-v`/`-vv`
  frame logging; CLI-only, nothing the dashboard calls.

No signature this repo calls changed (`process_one_image`,
`prepare_batch`, `write_starlist_set`, `check_frame_consistency`,
`PhotometryConfig`), and `tests/test_bandaid_api.py` still finds every
name `ballet_sgemm.py` imports. `pixi run test` passes (205). The
provenance tag embedded in every starlist name picks the new SHA up from
`build-info` automatically.

Still owed: a rerun of the 155-frame LS Psc comparison at b7fb737 to
confirm the 2.5 % outlier is gone, which decides issue #8. The numpy-2
float32 centroid rounding found in the 2026-10-08 browser check is filed
as bandaid #155 and is not in this pin.

# bandaid pin moved to d6ba44a; `make_bandaid_processor` on `process_frame` (2026-10-15)

The dashboard's bandaid pin moves from b7fb737 (the PR #154 merge) to
d6ba44a, the merge of bandaid PR #159, which lifts the per-frame body of
`process_batch` into a public `process_frame(file, prep, *,
user_specific_metadata, label, fail_fast) -> FrameResult` and makes the QA
record builders public. `make_bandaid_processor` is rewritten on it:

- One bandaid call per frame instead of three. `check_frame_consistency`
  and `process_one_image` are no longer imported here; `process_frame`
  runs them, threads `prep.gaia_g`/`prep.g_cut` itself, applies the
  no-usable-stars check before returning, and hands back the tables, the
  error and the frame's QA row (`FrameResult.qa`, keyed by
  `QA_MANIFEST_COLUMNS`, plain Python values). `label=name` keeps the
  dropped name in messages and the row. `astropy.io.fits` is gone from the
  processor (bandaid loads the frame).
- `fail_fast=False`: an unexpected error inside bandaid's step is an
  `error` result with a QA row, returned as the skip string
  `<Type>: <message>`, which is exactly what `FrameProcessor` printed when
  the same exception propagated, so the dashboard's counters and reasons
  are unchanged. A failed write that is not a `FrameError`, or a raising
  hook, still propagates as before.
- A `FrameError` raised by the writer after photometry
  (`StarListValidationError`) is skipped with its row rebuilt by
  `qa_record_skipped(name, exc, pointing_offset=result.pointing_offset)`,
  as bandaid's own `process_batch` does.
- New hook `on_qa(name, qa)`, called once per frame that reached the
  per-frame step (ok, skipped, error, write-time skip) with the final row.
  Nothing consumes it yet; it is the payload for the planned tester
  feedback report (the sender maps `inf`/NaN to null itself; `g_cut` is
  `inf` on sparse frames, `fwhm`/`solve_offset_deg` can be NaN). A batch
  prep failure has no row (bandaid has none for it either).
- `write_starlist_set` is looked up on the `bandaid` module at call time,
  so the notebook's stage timer wrapping it works whether or not the cell
  ran before the processor was built. The timer's
  `check_frame_consistency` wrap still takes effect: `process_frame`
  resolves it as a `bandaid.scripts` global.
- Also in the pin: PR #156, an opt-in `photutils-dev` extra for native
  installs; the browser build stays on released photutils.

Checks: `pixi run test` 205 passed with the checkout at d6ba44a
(`tests/test_bandaid_api.py` still finds every name `ballet_sgemm.py`
imports). Native smoke run of the rewritten processor in the eloy env with
`bandaid-src/src` (d6ba44a) on `PYTHONPATH`, five LS Psc frames: all five
measured, `on_result` and `on_qa` fired with `status: ok` rows, a
non-FITS file came back as the skip string `OSError: No SIMPLE card ...`
with an `error: OSError` row. The five `.star` files against the native
b7fb737 reference (`~/Downloads/ls_psc_reference_star_b7fb737/`): every
row matched, max `fwhm` difference 1.6e-7 relative, max `x`/`y` 9.5e-7 px,
max `tot_count` 4.8e-7 relative -- the SgemmBallet-versus-numpy round-off
of issue #8, nothing from the refactor. Docs, README, `pixi.toml` and the
watch notebook's comments updated. Still owed: a browser run at the new
pin (the smoke run exercised the processor natively, not under Pyodide).

# Opt-in tester reports (2026-10-16)

Testers recruited at the November talk can opt in to sending diagnostic
reports from their dashboard runs. Design: `docs/dashboard.md` §11;
standing up the backend: `docs/feedback-deploy.md`.

- Contract: `feedback/report.schema.json`. It is strict on purpose: no blob
  fields, short printable strings only, no URLs in free text, and a 64 KB
  body cap. The dashboard tests build chunks against it, and the worker
  imports the same file.
- Kernel (`content/feedback_report.py`, `dashboard_view.py`): an opt-in
  checkbox (off by default) with consent text naming the observer code and
  the 1-degree position. A comment box: a comment with a link is blanked
  with a warning, and the rows are still sent. "Preview report" shows the
  exact JSON. Rows are bandaid's own QA record via `on_qa`, cleaned (NaN/inf
  to null, whitelist, caps). The site position comes from the resolved
  frame metadata, falling back to the form.
- Page (`dropzone.js`): owns the buffer and does all the sending. A
  keepalive POST goes every 25 rows, a final chunk at done or cancel, and a
  `sendBeacon` on `pagehide` mid-run. A crashed kernel still reports.
  Reporting failures never touch the run.
- `feedback-worker/`: a Cloudflare Worker. It validates with
  `@cfworker/json-schema`, rate-limits each IP to 60/min, accepts only the
  Pages origin, and stores `{received_at, country, report}` in R2. The IP
  is never stored. A 30-day lifecycle rule handles expiry.
- `scripts/pull_feedback.py`: local review. It mirrors R2, merges each
  report's chunks into JSON + CSV, and re-validates. It never posts
  anything.
- The endpoint is a build-time setting: `BROWSER_PHOTOM_FEEDBACK_URL`, set
  from the `FEEDBACK_URL` repository variable in `pages.yml`. Empty means
  reporting is off.

Checks: 336 pytest, 84 node, 56 worker (vitest). Python- and JS-built
chunks from hostile input all validated with the worker's own validator,
including size-split bodies. The worker is deployed at
`browser-photom-feedback.mwcraig2.workers.dev`. The curl smoke tests gave
204 / 400 for a link / 403 for a foreign origin / 405 for GET. Browser end
to end: a local `build-dash` run of the 155-frame LS Psc set landed 7
chunks (6 x 25 rows plus a final 5, outcome `done`), all schema-valid,
with 155 `ok` rows and no gaps.

Review fixes on PR #16 (Copilot plus a `/code-review` pass): the CSV export
neutralises formula-leading cells; the pull script survives a flagged chunk
whose `rows` or `run` has the wrong type, does not call unknown-then-known
header fields a conflict, and `--since` selects whole reports (a run that
crossed UTC midnight is no longer cut in two); the schema's no-links
patterns are case-insensitive like the Python cleaners; the view resets the
QA schema version and the once-per-run failure log at each run, repaints an
open preview when a run finishes, closes the page's report (as `cancelled`)
when its own reporting fails mid-run, and the preview's `final` matches the
page at exactly 25 frames; the page restarts its sent/failed counts per run
and treats a `pagehide` with `persisted` (back/forward cache) as a flush,
not a close; the rate limit is 60/min (a setup-failed run drains in
seconds). Consent and docs now say the server adds the inferred country,
that the 30 days is server-side with downloaded copies kept for the testing
period, and that the free-text fields are bounded but not markup-free.

Second Copilot round (4 findings, all taken): the header-conflict check no
longer does a set lookup on a value a flagged chunk could make unhashable;
the status line is cleared before `_report_start` decides whether to report
(an unreported run no longer inherits "3 reports sent"); `_report_id` is
cleared only after `report_end` is sent, so a raising send still gets the
guard's fallback close; and the page flushes by bytes while buffering, so a
pagehide flush is always a single beacon (beacons and keepalive fetches
share one 64 KB in-flight budget, and a second queued body would be lost).

Third round, five independent adversarial reviews (kernel, page, worker
security, pull script/contract, mechanical sweep): the schema's text fields
now refuse unpaired surrogates and zero-width/bidi format characters (a lone
surrogate passed the worker's `u`-flag regexes, was stored escaped, and made
the pull script's CSV write raise -- one such object, under a report_id that
sorts first, blocked every later pull); `user_agent` is gone from the schema
(nothing filled it, and it was the one string without a link rule); the
kernel's pattern guards use `fullmatch` (Python's `$` matches before a
trailing newline, JavaScript's does not, so a `match` guard passed values
the worker refused), and a new cross-validation test runs real producer
output through the worker's validator under node; the guard closes the
page's report as `report_error`, not `cancelled`; a late `report_status`
during an unreported run is ignored; the preview after an unreported run
says nothing was sent; the page's byte-aware flush is sized for the beacon
it protects (final, `page_closed`, 10-digit `hidden_ms`), bodies past the
`seq` ceiling count as failed, `hidden_ms` is clamped, and model disposal
closes an open report; the build requires an https endpoint (or localhost
http); the pull script writes CSV as UTF-8 with escapes, isolates each
report's merge, mirrors files atomically, survives a failing get, ranks an
unreadable duplicate last, flags `final-not-last`, and validates `--since`
as a date; `[observability] enabled = false` is explicit. Documented, not
changed: the free-text budget (~25-35 KB of arbitrary characters per chunk)
and the per-IP limit's limits (one address can use most of the free daily
request cap). Tests: 336 pytest, 84 node, 56 worker (vitest).

Fourth round (three more fresh reviewers -- a single-value end-to-end trace,
the worker and deploy path, the run lifecycle and consent -- plus Copilot's
third pass). Page: each body is capped at 32,000 bytes (half the 64 KiB
keepalive budget) and a POST that would leave less than one body's worth of
that budget goes out without keepalive, so a POST in flight at `pagehide`
can no longer starve the beacon (Copilot's point; the earlier "no fix
page-side" answer was wrong); hiding the tab POSTs the buffered rows (a
background tab can be frozen or discarded with no `pagehide`); the
sent/failed counts are per run, so a late settle of the previous run counts
for nobody; the byte-aware check sizes for the longest outcome. Kernel: the
obscode and form site are snapshotted at the reported run's start and the
preview of a finished run shows the header the final chunk carried; the
front end's error-path cancels carry a `reason` and the report ends as
`failed` (new enum value) rather than reading as the tester pressing Stop;
the pre-run preview explains a null site; the consent text now names the
run counters/outcome/hidden time/build and the server timestamp, and says
a skip reason can quote the header value that caused it (bandaid's
`FrameMetadataError` messages carry `obs_time`/`ra`/`dec` with `!r`).
Worker: the rate limit keys an IPv6 client by its /64 (a host with a /64
could otherwise rotate past the limit); limiter and R2 failures are caught
and answered 503 with CORS headers; the head-then-put race is described
honestly (not atomic; only a client's own report is affected). Pull script:
the whole bucket is listed and `--since` selects whole reports by id (the
day-before lookback is gone; a run spanning three UTC days is not a real
case, the selection just no longer depends on a window); the header comes
from the last *readable* chunk; objects older than 31 days produce a
lifecycle WARNING. Build: `write_build_info` refuses control characters
and, under `GITHUB_ACTIONS`, anything but https. Tests: 355 pytest
(incl. new `tests/test_write_build_info.py`), 89 node, 61 worker (vitest).
Not changed: the preview cannot show the counters as they stood when the
first chunk really went out (documented).

Fifth round (three fresh reviewers: content injection into reports and
its sinks, regressions from the fourth round, worker/operator abuse).
Page: a keepalive POST the browser refused and that was retried released
its in-flight bytes twice, wiping out another POST's share and letting a
later one past the beacon reserve -- released once now; while the tab is
hidden the buffer is flushed every 5 rows, not 25 (hide() alone only
covered the rows buffered at the moment the tab went dark). Kernel: the
preview masks `report_id` (it is what lets anyone post chunks under a run's
report, and previews get screenshotted); a run that died before any frame
is captioned as such and a guard-closed report previews as `report_error`,
not `done`; there is no Stop button, so comments, docs and consent no
longer describe one (`cancelled` = the page closed the report itself).
Schema: the refused-character class gains C1 controls (U+009B is CSI to a
UTF-8 terminal), soft hyphen, Arabic letter mark, U+180E, U+FFF9-FFFB,
U+FFFE/FFFF and the tag block, written as literal code points because
`\udb40\udc00` means two lone surrogates to Python and one code point to
JavaScript; `elapsed_s` has a lower bound of 0. Worker: a body stream that
fails mid-read is a 400 with CORS, not the runtime's 500; `preview_urls =
false`; the report_id comment is honest (random, not secret). Pull
script: CSV cells and column names escape non-printable characters;
duplicate copies of one seq with different bodies are flagged
`DUP-DIFFERS`; the missing-seq list is capped; the header is taken from
the last chunk that has one; the stale-object date is UTC;
`--max-objects` (default 20,000) refuses a flood and `--report-id` pulls
known runs out of one. Docs: the Workers Free daily cap is account-wide
and counts refused requests (Matt's call: lockout with a bounded bill on
Free, or no lockout and an open bill on Paid; set an R2 billing alert
either way); real cost of one key at the limit; a reversible pause and a
purge that works at flood scale; obscode is a claim; free text is
untrusted input to an LLM; `wrangler logout`; deploy order. Tests: 372
pytest, 91 node, 69 worker.

Copilot's 2026-10-18 pass (on 6c56a6d) had two items: the double release,
already fixed in cdebf91, and a real ordering gap in the status line. The
kernel marks the new run and clears the line before the page has processed
its `report_start`, so a POST of the previous run settling in that gap
wrote stale counts into the new run's line. Every `report_status` now
carries the `report_id` its counts belong to and the kernel shows only the
current run's. The same message carries `last_http`, the HTTP status of
the last refused POST (null when the last failure got no answer), and the
status line, Matt's ask, now tells a tester whose reports are being
refused what happened and that the photometry is fine: "Diagnostic
reports: none delivered so far, the report server refused them (HTTP
503). Your photometry is unaffected; thank you for trying to send
feedback." in amber; a mixed run reads "2 reports sent; 1 report could not
be delivered, …". Tests: 374 pytest, 92 node, 69 worker.

Sixth round (three fresh reviewers on the streaming mechanics only: the
page-side reporter, the worker and merge, the kernel-side producer).
Nothing high. Fixed: while hidden, the 5-row flushes are now at least 2 s
apart (`REPORT_HIDDEN_FLUSH_MIN_MS`), because a run whose frames all fail
at once in a hidden tab sent ~70 POSTs in under a minute and the worker's
60-a-minute limit would have dropped the rest for good, which was exactly
the run a report is most wanted from (30 short chunks a minute at most now,
and the 25-row cap above that; no worker change); a `pagehide` with
`persisted` and nothing buffered no longer beacons an empty chunk per
back/forward-cache entry; the merge gains cross-chunk consistency checks
(`INCONSISTENT final-not-terminal / terminal-before-final /
counts-decrease / rows!=counts`), which is the only thing that can catch a
chunk swapped in under a known report_id on the *same* UTC day (the
worker's head-then-put keeps the first copy of a key and answers 204 to
the second, so `DUP-DIFFERS` only ever fires across midnight; comment and
docs corrected); the dashboard calls the end hook before `_push_runs` in
both `_finish_if_done` and `_on_cancel`, so a raise in the glob cannot
leave a report open with no `report_end`; the view's run-scoped report
reset runs before the processor reset; rows after a guard-closed report
stay out of the preview (its caption now says reporting stopped); the
`fits()` test now sits the cap between the plain and the beacon size of
two rows so it fails if the worst-case sizing is lost; the earliest-copy
rule is pinned with the later copy listed first; the once-per-run log
latch is exercised with a row that fails every frame; and an end-to-end
test chunks a real run's rows as the page does and merges them clean.
Documented, not changed: a Cloudflare-generated refusal (Free-plan lockout,
error 1101) has no CORS headers, so the page sees a rejected fetch, retries
once and reports "could not be reached" rather than the status; the
keepalive budget is tracked per drop-zone model, not per page (two
reporting models on one page is not a supported case); a manifest accepted
mid-run (only a twice-rendered widget racing the hide) gives a second
`report_start`, which the page resolves by closing the first report as
`cancelled`; `no-final` has several causes besides a dead tab, now listed.
Copilot's pass on 6924242 (16:14Z) found the same hidden-tab rate problem
(already fixed above) and one real miss: `write_build_info.py`'s control
class stayed at C0+DEL when the kernel's grew to C1 in the fifth round, so
a URL with U+009B built fine and was silently disabled by the kernel.
Aligned, with a parity test over the whole class on both sides.

Seventh round (two fresh reviewers on the diff since 6924242 only). One
likely bug in the pull script: a kept chunk whose body could not be read (a
truncated mirror file whose key still parses, or a flagged chunk with
something other than a list under `rows`) counted as zero rows, so an
otherwise complete report was flagged `INCONSISTENT rows!=counts`, which
§9 says to read as a substitution. `rows!=counts` is now checked only when
every kept chunk's rows were readable; the unreadable chunk already has its
own `INVALID` flag. Three comments overclaimed and were reworded: the
hidden-flush spacing bounds the 5-row chunks to 30 a minute but the 25-row
cap is not spaced, so only a burst above 25 rows a second (a manifest of
unreadable files failing in one go) could still exceed 60 POSTs a minute;
the worker's "a same-day second body is never stored" ignored the
head-then-put window it describes four lines earlier, where the last put
lands; and the guard-closed preview keeps the rows as sent but builds its
header live, so its counts keep following the run while the page's final
chunk carries the last header it was sent. Tests: the `chunk()` fixture's
default run only matches one row per chunk and the "honest" case in the
final-not-last test was not honest (passed because it asserted another
flag), fixed; each of the four consistency flags is now exercised alone;
unreadable and non-list rows are shown not to trip `rows!=counts`; eight
malformed `run` headers (string, int, null, list, bool/str/float counts, empty)
are shown to flag or skip without raising. Not changed: a single row over
the body cap is dropped and its empty chunk still consumes a seq, which
would read as `rows!=counts`; the schema bounds every row field, so no
real row reaches the cap.

Eighth round (two fresh reviewers on the round-7 diff). No code bug. One
over-suppression: an unreadable chunk can only lose rows, so it explains a
shortfall but not a surplus, and `rows!=counts` now still fires when the
rows exceed the final counts whatever the chunks' state. The test
fixture's default header was still only consistent for one row in every
chunk, so `chunk(N, [], final=True)` was inconsistent and the "quiet
byte-identical retry" case was in fact `INCONSISTENT`; the default now
counts one row per earlier chunk plus this one's, and the quiet case
asserts no inconsistencies. The malformed-header test pins the exact flags
per case (a final with no terminal outcome is `final-not-terminal`, as it
should be) and that each is `INVALID`. Wording: the burst that could pass
60 POSTs a minute needs a run doing no work per frame in a visible tab,
since every row's file is uploaded first and the page filters 0-byte files
(the kernel's manifest-time rows are for other front ends); a hidden
350-frame run takes over an hour at background rates, not 20 minutes;
the worst-case row is ~3 KB, not ~2 KB; §9 says what a surplus does.

Ninth round (two fresh reviewers on the round-8 diff). No code bug; a
plugin that logged every `merge_report` call's flags across the suite
found none that a test does not assert. Added: an honest report with
several rows per chunk and an empty final merges clean. Wording: the
burst that could pass 60 POSTs a minute is over 1,500 rows in one minute
(61 full chunks), so a 350-frame run cannot reach it hidden or visible;
the earlier "hidden throttling keeps it under" claimed a mechanism the
code does not have (the ~7x is Chrome's, measured on real frames; the
`SLOWDOWN_FACTOR` constants only feed the banner text). §9 now says that
a surplus, like a shortfall, is checked only with the final last and no
seq missing. Worst-case row measured at 3,107 bytes.

Copilot's pass on 12a42a1 (17:25Z) found three real things, none of them
seen by the nine rounds. (1) `--since 20261018` passed `date.fromisoformat`
(which also takes compact and ISO-week forms) and was then compared as a
string with the keys' `2026-10-18`, excluding every report; the value is
now normalised to `YYYY-MM-DD` first. (2) The endpoint checks' host class
`[^\s/@]+` let `https://?x`, `https://[broken/report` and
`https://host:invalid/report` build, and the kernel enabled reporting on
them, though `new URL()` throws on each and every send would have failed;
both sides now require letters, digits, dots and hyphens with an optional
numeric port, with the three cases (and ports, bare hosts) in the parity
tests. (3) The persisted-pagehide flush went out as a beacon, which the
reporter's own quota accounting cannot see: a page back from the
back/forward cache while that beacon was still pending could start a
keepalive POST beside it and leave the real `pagehide` beacon less than one
body of quota, losing the final chunk. It now goes as a keepalive POST,
like `hide()`'s flush, counted in `inflight`; a test holds the persisted
POST pending, brings the page back, and shows the next POST yielding the
reserve and the closing beacon going out.

Tenth round, whole PR with two narrow lenses after Copilot's finds all
turned out to be "a validator accepts more than its consumer" (none of
them in a recent diff). Lens one, validator versus consumer, found six
more. The endpoint check, tightened an hour earlier, still let through
ports above 65535, Unicode digits in the port (Python's `\d`), hosts whose
last label is numeric or hex (parsed as IPv4 and refused unless a dotted
quad), invalid punycode, and any path at all, though the worker answers
404 to everything but `/report`; both sides now share one
`usable_endpoint` rule, and a test runs the accepted and refused lists
through node's own URL parser. `site_lat`/`site_lon` were re-read from
every frame's meta, so a position straddling a whole degree flagged an
honest report `conflict site_lat`; the first position found is now held
for the run. `--max-objects -1` read as a flood with nothing selected;
`GITHUB_ACTIONS=false` counted as an Actions build. Test gaps closed: the
page's constants are pinned to the schema file rather than restated, the
Python and JS chunk sizes are compared, and a worker test posts bodies
built by `dropzone.js`'s own `buildReportChunk`/`reportBodies` (a split
run and its final) instead of hand-written ones. Lens two, browser
lifecycle, found no bugs: `pagehide`/`persisted`, hide-before-pagehide,
keepalive rejection shape, beacon byte counting, comm ordering and the
no-timer design all hold. Taken as hardening: a Chrome `freeze` listener
runs the hide flush (a frozen tab can be discarded with no event, and up
to 24 rows can sit inside the 2 s gate), and `pageshow` with the page
visible resets the hidden clock. Documented: keepalive outliving the page
needs Firefox 133+; a `persisted` pagehide is not a promise the page is
kept; mobile tab closes fire no `pagehide` and end `no-final`.
Tests: 504 pytest, 96 node, 70 worker.

Copilot's ninth pass (on 69317f7) found one more of the same shape: the
endpoint rule took any port in 0-65535, but the Fetch standard blocks a
list of ports (0, 25, 6000, 10080 and some eighty others) that `new URL()`
parses and every fetch and sendBeacon then refuses before any connection,
keepalive retry included, so a build with one would have shipped with
reporting that never sends. Both copies of `usable_endpoint` now refuse
the standard's list; port 0 moved from the accepted to the refused test
cases. A test pins the list to node's fetch, which reports `bad port` as
the cause for every entry but 0 (undici omits 0; Chromium and Firefox
block it), and tries the neighbours (24, 26, 443, 5999, 6001, ...) on the
loopback address to show they fail some other way.
Tests: 515 pytest, 96 node, 70 worker.

PR #16 merged 2026-10-18 as 2f8c107 after Copilot's tenth pass came back
clean; the Pages build on the merge enabled reporting against the worker
URL (the build log's `tester reports ->` line).

Consent dialog (feature/consent-dialog, Matt's first change on seeing the
deployed page): the consent text is no longer on the form. The opt-in box
is now a third anywidget, `ConsentCheckbox` (`_role` "consent"), rendered
by `renderConsent` in dropzone.js: ticking it opens a modal `<dialog>`
(same `.bp-dialog` styling as the pre-run warning, neutral top border)
carrying `REPORT_CONSENT` as its body, "Yes, send reports" / "No, don't
send"; the synced `value` turns True only on yes (`consentGiven`, keyed on
the accept button's `returnValue` like `dialogChoseStart`), decline and
Esc put the box back unticked without touching the model, unticking asks
nothing, and a browser without `<dialog>` gets the text in its own confirm
box. The view observes `value`/`disabled` exactly as it did the ipywidgets
Checkbox, so nothing downstream changed; the no-endpoint build shows a
`report_unavailable` note under the disabled box instead. Not exercised in
a real browser from here: the dialog itself (node has no DOM; the pure
decision helper is tested), so a local `build-dash` run should tick, decline,
tick, accept, and untick once before merge.
After Matt tried it locally: the consent text is now three bullet lists
(every report includes / the server adds / not sent, not kept) under one
opening sentence, and the comment box is shown only while the opt-in is
ticked (its text survives an untick; its link warning is only shown then).
Tests: 518 pytest, 97 node, 70 worker.

Done 2026-10-18: the `FEEDBACK_URL` repository variable is set, the worker
is redeployed (again after e862930, though that commit changed nothing the
worker runs), the account stays on Workers Free for now, the R2 billing
notification was set up when the bucket was created, and `wrangler r2
bucket lifecycle list` shows `expire-30d` (enabled, prefix `reports/`,
expire after 30 days) next to the default 7-day multipart abort rule, so
the 30-day deletion promise in the consent text is backed.

Still owed on the backend: nothing. The worker, bucket, lifecycle rule,
billing notification and repository variable are all in place; merging
the PR is what turns reporting on for testers.
Untested: the `pagehide` beacon path in a real browser. Wrangler bumped to
4.151.1 on 2026-10-18 (the two-week wait was caution, not a requirement);
the audit's remaining lines are the vitest pool's nested wrangler and
miniflare, which only a new pool release clears.

# bandaid pin moved to 1775df7 (2026-10-19)

PR #165 (sigma-clipped annulus mean for the per-star background; moves
every `bkgd_count`, flux and `sky` by a fraction of an ADU per pixel) and
PR #163 (Seestar50 `egain` 0.046 e-/ADU; lower `snr` on that instrument).
No change to `process_frame`, `FrameResult`, `qa_record_skipped` or the QA
columns, so `make_bandaid_processor` and the feedback rows are untouched.
`pixi run pytest` against the new checkout (the QA_COLUMNS test reads the
pinned bandaid-src). Not done: a browser-versus-native rerun at this pin.
Measured in the bandaid session (SS Leo set): the mean background raises
`bkgd_count` by 2.3-3.9 ADU/px by channel, makes bright stars 0.4-0.6 mmag
fainter, and drops the faint-row count 0.5-1.2 % at `min_snr=2`, with no
frame changing status; the egain change lowers Seestar50 SNR by ~4 % at
SNR 2-5, ~15 % at 10-20, ~25 % at 20-50 and about half above 100, so
`.star` files from before e1919e3 are not comparable to new ones (the
egain is in each file's metadata; err_new^2 = err_old^2 +
tot_count*(1/0.046 - 1/0.3116) corrects the gain in place, nothing
corrects the background).

# bandaid pin moved to 0378410 (2026-10-27)

PR #170 (closes bandaid #169): the Gaia query is DR3 (VizieR
`I/355/gaiadr3`, epoch J2016.0) instead of DR2, column names unchanged; it
tries CDS, then the CfA and IDIA mirrors (10 s to connect, 60 s per read),
logs a warning per skipped server, evicts error answers from
astroquery's cache, and raises the new `GaiaQueryError` when every server
fails. `prepare_batch` wraps that in `BatchPrepError` ("could not query Gaia
for the field at (ra, dec): <cause>"), which `make_bandaid_processor`
already catches, so no code change here. No change to `process_frame`,
`FrameResult`, `qa_record_skipped` or the QA columns; eloy stays a056c91.
The catalog switch can move star lists and the `g_cut` set at the
DR2-to-DR3 level. `pixi run test` (530) and `pixi run test-js` (97) pass
against the new checkout; neither imports bandaid, so only a browser run
exercises the fallback. Two browser caveats, reasoned from the pyjs and
pyodide_http sources, not yet seen in a run: pyodide_http folds the
(10, 60) tuple into one 70 s XHR timeout per server, and a timed-out or
CORS-blocked request surfaces as pyjs's `JsGenericError`, whose text is
probably `{}`, so the skip reason may not say timeout versus CORS. A
curl probe on 2026-10-27 had CfA answer 504 after 60 s with no CORS
header (CDS and IDIA fine), so a CDS outage costs about two minutes
before IDIA is tried; a bandaid follow-up (reorder or drop CfA). Not
done: a browser-versus-native rerun at this pin.
Still open: the dashboard retries prep on every frame after a failure, so
during an outage each frame can wait through all three servers (the
follow-up noted in bandaid #169).

# LS Psc browser-versus-native rerun at 0378410, and the twirl 0.6.0 pin (2026-10-27)

Run by a subagent for PR #22. Native: bandaid CLI at 0378410 in the eloy env
(numpy 1.26.4, `BANDAID_BALLET_BACKEND=numpy`, bandaid-src on PYTHONPATH,
observer WCR, site_elev 300.0): 155/155 in 73.7 s, prep 793 photometry
targets, g_cut 12.2515 (was 12.2629 at b7fb737), no Gaia fallback warning
(CDS answered, or the astroquery cache did). Output kept as
`~/Downloads/ls_psc_reference_star_0378410/`. Browser: `pixi run build-dash`
at fd5b647, driven with Playwright through the installed Chrome (headful,
folder fed to the hidden webkitdirectory input with `setInputFiles`, consent
box disabled because FEEDBACK_URL was unset): 155/155 in 147 s, median
0.8 s/frame, tab visible throughout. Zip kept as
`~/Downloads/ls_psc_subset155-starlists.bandaid-0378410.browser-photom-fd5b647-dirty.twirl-0.5.2.zip`.

Browser vs native at 0378410 (`ls_psc_compare_star.py`, ra/dec at 6 dp):
unmatched rows 0 in TR/TB/L4 and 1 browser-only in TG (of 13101; SNR 2.006,
the min_snr edge); max |dx| 6.44e-5, |dy| 6.29e-5 px (bandaid #155 float32,
17961/45889 browser rows float32-exact vs 324 native); fwhm max 1.98e-5
relative (012806), none above 1e-3; tot_count max 8.8e-3 (TB 035213), p999
under 3.5e-3; count_err max 1.76e-2 (TR 012806, the only row over 1 %);
bkgd_count max 1.2e-3; peak_count identical; no header mismatches (the
schema_version strings differ by source clone only). As good as or better
than the b7fb737 result. Native 0378410 vs native b7fb737 and browser
0378410 vs browser 1775df7 both show the DR2-to-DR3 catalog change (about
400 fewer rows per filter, roughly 70 new and 15 dropped stars per filter
within 1 arcsec, seed positions moving up to 0.6 px) plus, native-only, the
1775df7 background and egain shifts; fwhm identical on all 620 frame-filters
in both.

The surprise: the fresh build pulled twirl 0.6.0 (PyPI 2026-10-26), and with
it every frame was skipped with `TypeError: Cannot cast array data from
dtype('int64') to dtype('int32') according to the rule 'safe'` from
`twirl.match.find_transform` (match.py:153, `np.repeat` of an int64 arange
by int64 lengths; np.intp is int32 on wasm32), reached from
`photometry._solve_wcs` -> `twirl.compute_wcs`. Batch prep still succeeded.
The numbers above come from a scratch build with `twirl==0.5.2`, otherwise
identical; environment.yml now pins that, since the Pages deploy re-solves
the env on every merge. The eloy env still has 0.5.2, so native is unaffected
until it is upgraded. Not filed upstream yet.

# Forced Gaia failures in the browser at 0378410 (2026-10-27)

Four runs of five LS Psc frames in the twirl-0.5.2 build at this pin, Chrome
launched with `--host-resolver-rules` so the kernel worker's XHR to a VizieR
host is refused (127.0.0.1) or hangs (10.255.255.1); the worker's POSTs to
`/viz-bin/votable` show in Playwright's request log, so each block was
verified. A: CDS refused -> CfA fails after 62 s (504, no CORS header,
`ERR_INCOMPLETE_CHUNKED_ENCODING`) -> IDIA 200 in 4 s; 5/5 ok, first
outcome 75 s after the drop. C: CDS hung -> `ERR_TIMED_OUT` at exactly 70.0 s
(pyodide_http folds (10, 60) into one XHR timeout) -> CfA 60 s -> IDIA; 5/5
ok, first outcome 142 s. B: all three refused -> 5/5 skipped, prep retried
on every frame but refused connections fail at once (~0.3 s per frame). D:
CDS and IDIA refused, CfA live -> 5/5 skipped at ~60.5 s per frame (CfA's
dead time, paid on every retry): 5.2 min for five frames, so a 155-frame
night with Gaia down would spend ~2.6 h skipping. The page stayed responsive
throughout; nothing on screen explains the 66-133 s silence between
"Downloaded 39.2 MB." and "Batch prep done".

What a tester sees: bandaid's per-server `Gaia query to %s failed, skipping
it` warning appears nowhere (not the log panel, not the page, not the
console), so a fallback is silent and only the final error names a server,
and only the last one tried (IDIA), even when CfA was the one that burned
60 s. The skip reason is `batch prep failed: could not query Gaia for the
field at (26.0481, 12.7537): no Gaia server answered the query; tried
vizier.cds.unistra.fr, vizier.cfa.harvard.edu, vizier.idia.ac.za; last
error: JsGenericError: {"stack":"NetworkError: Failed to execute 'send' on
'XMLHttpRequest': Failed to load 'https://vizier.idia.ac.za/viz-bin/votable'.
\n at Module._apply_try_catch (...xpython.js:7:1950) ...` -- 1414 chars, a
JSON-wrapped JS stack with page-origin URLs, not the `{}` guessed earlier.
Refused, timed out, CORS-blocked and 504 all produce the same NetworkError
text; only the wall-clock time tells them apart. `feedback_report._reason`
keeps the first 300 chars, which does carry the NetworkError text but cuts
the `[url]` redaction marker to `[ur`. Follow-ups: surface the per-server
warnings (route bandaid's logger to the dashboard log), shorten the
JsException str in bandaid to the DOMException message, and cap or back off
the per-frame prep retry (the bandaid #169 follow-up). Captures are in the
session scratchpad (gaia_A..D, drive_gaia.mjs); none are committed.

# bandaid pin moved to 98183ca (2026-10-30)

98183ca is the merge of bandaid PR #172, on top of PRs #173 and #171. PR
#171: when every VizieR server fails, the GAVO Heidelberg TAP service
(`https://dc.g-vo.org/tap/sync`, `gaia.dr3lite`, DR3 at epoch 2016.0) is the
last resort; its answers are cached through astroquery and failed answers
evicted. bandaid now lists `requests` as a direct dependency; the kernel
already has it (requests 2.34.2 from conda-forge, via astroquery), so
environment.yml is unchanged. PR #172: the VizieR order is CDS, IDIA, CfA
(CfA last because it flaps), and in the browser a failed request is
described by the first line of its JavaScript error, in both the per-server
warning and the `GaiaQueryError` text; a hung host gives `TimeoutError` at
the 70 s cap. PR #173: the bundled Seestar50 profile has one `egain` per
Bayer channel (TR 0.046, TG 0.076, TB 0.078 e-/ADU), each list's `egain` is
its channel's, and L4 records the median per-star effective gain; fluxes are
unchanged, green, blue and L4 `count_err` shrink and `snr` grows, so rows can
cross `min_snr`. `build_photometry_table` now needs `filter_name=` for a
per-channel gain, but nothing here calls it (the watch notebook's stage timer
only wraps it with `*args, **kwargs`). `process_frame`, `prepare_batch`,
`BatchPrep`, `FrameResult`, `qa_record_skipped`, `write_starlist_set` and the
QA columns are unchanged (scripts.py and writers.py have no diff since
0378410); eloy stays a056c91, twirl stays 0.5.2. `pixi run test` 518 passed
(517 plus the cross-validate test, which needs `npm install` in
feedback-worker/), `pixi run test-js` 97 passed.

Browser run, `pixi run build-dash` with BROWSER_PHOTOM_FEEDBACK_URL unset
(consent box disabled), Playwright driving the installed Chrome headful, the
155-frame LS Psc subset, observer WCR, elevation 300.0: 155 ok, 0 skipped,
median 0.8 s/frame, 200-210 s from drop to done (the driver polls every
10 s). Prep took longer than at 0378410 because CDS was hanging that hour
(curl to `vizier.cds.unistra.fr` timed out at 75 s; IDIA, CfA and GAVO
answered in under 3 s): the kernel's CDS POST went out about 12 s after page load
and the IDIA POST exactly 70 s later, so the 70 s cap and the new order did
their job, silently, since this branch does not route bandaid's warnings to
the log panel (PR #23). Each star list carries its channel's gain: TR 0.046,
TG 0.076, TB 0.078, L4 0.0660 on the first frame. Zip kept as
`~/Downloads/ls_psc_subset155-starlists.bandaid-98183ca.browser-photom-b2e0da3-dirty.zip`.

Native CLI at 98183ca (eloy env, `BANDAID_BALLET_BACKEND=numpy`, bandaid
from a git worktree on PYTHONPATH, the same metadata) 155/155 ok in 68 s,
kept as `~/Downloads/ls_psc_reference_star_98183ca/`. Native 98183ca vs
native 0378410 isolates PR #173: `tot_count`, `fwhm`, x, y, `bkgd_count` and
`peak_count` are bit-identical on every matched row and TR is identical in
every field; TG, TB and L4 `count_err` shrink (median -2.3 %, -3.5 %, -1.4 %,
largest -21 % in TB on frame 012156) and `snr` grows to match; no row is
lost, and TG gains 109 rows, TB 156, L4 62, all with snr 2.00-2.05, just
above `min_snr`; the L4 `egain` header is 0.0649-0.0673 (155 distinct
values); `n_good_stars` rises by 1-2 on 53 frames and `n_snr20` by 1-5 on
79. Browser 98183ca vs native 98183ca (`ls_psc_compare_star.py` and the
scratchpad `compare_tol.py`, ra/dec at 6 dp) is the 0378410 picture for
rows, fwhm, positions and tot_count, with count_err a little wider: one unmatched TG row of 46k (browser only, at the SNR edge),
fwhm max 2.0e-5 relative (frame 012806; 0 of 620 above 1e-3), |dx|, |dy|
<= 6.4e-5 px (bandaid #155 float32), tot_count max 8.8e-3 (p99 under 5e-4),
count_err max 1.8e-2 with two rows above 1 % (one at 0378410; the new one
is TB on frame 041108), and the L4 `egain` header agrees to 2.5e-5 relative
or better, median 2e-7 (it is a median over float32-rounded counts). The browser
lists carry schema `0.1.dev73+gaddd8f13e` and the native ones
`0.1.dev71+g84a6539e1`, because the build pulls aavso-starlist-schema main
while the eloy env has an older install; the field set is the same.

Forced failures, five LS Psc frames, Chrome `--host-resolver-rules`. (a) The
three VizieR hosts mapped to 127.0.0.1: CDS, IDIA and CfA are refused within
the same 0.1 s and the kernel POSTs to `dc.g-vo.org/tap/sync`, which answers
(so it is CORS-clean); prep done 12 s after the drop with 793 photometry
stars, the same count as through VizieR; 5/5 ok in 18 s. The GAVO star lists
are not byte-identical to the VizieR ones: star-list ra/dec differ by at most
6.3e-6 arcsec, which nudges x/y and the counts in their last digits; row
counts and star sets are identical. (b) GAVO refused too: every frame is skipped
(prep retried each frame, about 0.3 s each, 5/5 skipped 9 s after the drop),
with the 331-character reason

    batch prep failed: could not query Gaia for the field at (26.0481, 12.7537): no Gaia server answered the query; tried vizier.cds.unistra.fr, vizier.idia.ac.za, vizier.cfa.harvard.edu, dc.g-vo.org; last error: JsGenericError: NetworkError: Failed to execute 'send' on 'XMLHttpRequest': Failed to load 'https://dc.g-vo.org/tap/sync'.

down from 1414 characters of JSON stack at 0378410. `feedback_report._reason`
redacts the URL and cuts at 300 characters, which now ends cleanly at
"Failed to load " instead of a broken `[ur`. Captures are in the session
scratchpad (browser_98183ca, gaia98_a, gaia98_b); none are committed.

# Gaia fallback made visible; prep retries back off after a slow Gaia failure (2026-10-27)

Two of the follow-ups from the forced-failure runs above, both in
`make_bandaid_processor`. bandaid's WARNING records now reach the dashboard
log: one handler on the `bandaid` logger (installed when the processor is
built, re-targeted rather than stacked on a rebuild) writes each as one
`bandaid: ...` line, first line only and cut to 160 characters, because the
pyodide error text is a ~1.2 kB one-line JSON stack. Records carrying
`exc_info` (bandaid's own per-frame skip and error logging) are left out,
since the view already logs those frames as `[skip]`, and outside
`bandaid.catalog` each message template is shown once per run (horizon,
catalog-margin and dropped-filter warnings can fire every frame). So a
fallback now says which server failed during what was 66-133 s of silence.
And a `BatchPrepError` caused by `GaiaQueryError` whose prep call took over
10 s (measured: ~0.3 s when every server refuses, 60-135 s when one hangs or
504s) no longer retries on the next frame: later frames are skipped at once
for 60 s, doubling per further slow Gaia failure to a 600 s cap, with the
short reason `batch prep not retried: Gaia failed <n>s ago (see the first
skipped frame), next retry in <m>s` and no QA row (as before for prep
failures). In a drop a skipped frame costs only its upload, so this means
at most one slow attempt per drop, and dropping the folder again (which
calls `reset()`) retries at once; the log line says so. Run D's ~60.5 s per
frame with only CfA live, ~2.6 h over a 155-frame night, becomes one ~60 s attempt.
Fast Gaia failures and every other prep failure (bad first frame, too few
stars, truncation, edge margin) still retry on the next frame, a non-Gaia
one resets the backoff step, and the first failure's reason keeps its
`batch prep failed: ` shape. Tests are host-only, against a stub bandaid
(`tests/test_bandaid_processor.py`); not yet seen in a browser run.

Browser check of 5822037 (PR #23), forced failures as above: the `bandaid:`
line for the CDS failure appeared 0.6 s after it, while CfA's request was
still open, so the panel does update mid-fallback. A hung CfA gave
`TimeoutError`, not `NetworkError`. A 20-frame drop with CDS and IDIA
refused and CfA hung made 3 POSTs and took 77.7 s (cooldown started after
71 s, frames 2-20 skipped within 0.2 s); all three refused made 15 POSTs in
11.8 s with no cooldown, as intended. One UX bug: the view logged a
`[skip]` line per cooldown frame, so within 0.3 s the 12-line panel held
only "not retried" lines and the cause, the cooldown line and the
`bandaid:` lines were gone. The view now collapses consecutive cooldown
skips into one counted line, rewritten in place.

Review changes (2026-10-30, after the rebase onto the 98183ca pin). A
non-Gaia prep failure no longer resets the backoff step: in bandaid the
instrument, too-few-stars and edge-margin failures are raised before the
catalog query, so they say nothing about Gaia, and resetting on one let a
single cloudy frame per window pin the backoff at 60 s. The cooldown log
line's parenthetical is now the caller's `retry_hint=`; the watch notebook,
which never calls `reset()`, says to re-run the cell, and a rebuilt
processor starts the once-per-run warning set over. The line cap is 200
characters, since at 98183ca bandaid already reduces a browser error to its
first line and its longest real per-server line is 198 characters, which
160 cut mid-URL; the tests use bandaid's real two-argument template. The
collapsed `[skip]` line carries the newest frame's `next retry in <m>s`.

Browser check of ebd2f6b at the 98183ca pin (build with the consent box
disabled, Playwright driving Chrome with `--host-resolver-rules`, LS Psc
frames). (a) The three VizieR hosts refused, 5 frames: three `bandaid:`
lines, each whole (198 characters for CfA, no ellipsis), then
`Batch prep done: 793 photometry stars.` 9 s after the drop with GAVO
answering; 5/5 ok in 15 s. (b) All four refused, 20 frames: every frame
retried prep and was skipped in ~0.3 s, no cooldown, the four per-server
`bandaid:` lines and the `[skip]` line per frame, as intended for a fast
failure. (c) CDS mapped to a black-hole address and the other three
refused, 20 frames: CDS gave `JsGenericError: TimeoutError` at the 70 s
cap, then three refusals in the same 0.1 s, `Gaia failed after 71 s; not
retrying batch prep for 60 s (drop the folder again to retry now).`, the
first frame's full `[skip]` reason, and one line `[skip] 19 frames not
retried: Gaia failed, batch prep cooldown, next retry in 60s (see the
first skipped frame above)` for the rest; done 78 s after the drop. The
status line's `median 0.0 s/frame` in (c) is the pre-existing
`RunState.frame_skipped` counting skip durations. Captures are in the
session scratchpad (pr23_a, pr23_b, pr23_c); none are committed.

Rebased onto main at the e29ed5c pin (2026-11-01, head afe2385 plus one
wording commit). Two conflicts, both textual: the batch-prep comment in
`make_bandaid_processor` (main's walk wording kept, the gaia_* sentences
appended) and this file. A review against bandaid e29ed5c found the
cooldown's detection intact (a Gaia failure is still a `BatchPrepError`
chained from `GaiaQueryError`; the walk's errors chain `TooFewStarsError` or
`PSFFitError`) and that none of PR #177's new walk warnings can fire in the
browser, which hands `prepare_batch` one frame per call; the per-frame
"skipping" warning carries `exc_info` and is dropped, so a skip is reported
once. Four wording fixes followed: the backoff step is cleared only by
`reset()`, "a bad first frame" is no longer listed among the retried prep
failures (at e29ed5c only too few stars or no usable PSF are wrapped; other
first-frame errors propagate), the docs use the code comment's "first
dropped frame that `prepare_batch` accepts", and the test stub's message
reads like bandaid's. Browser rerun of the three forced-failure scenarios on
a build of afe2385 (bandaid e29ed5c): CDS hung and the rest refused, 20
frames: one round of four Gaia POSTs, the CDS one timing out at 70 s, four
`bandaid:` lines, `Gaia failed after 71 s; not retrying batch prep for 60 s
...`, frame 1 `batch prep failed: could not query Gaia for the field at
(26.0481, 12.7537): no Gaia server answered the query; tried
vizier.cds.unistra.fr, vizier.idia.ac.za, vizier.cfa.harvard.edu,
dc.g-vo.org; last error: ...`, then `[skip] 19 frames not retried: Gaia
failed, batch prep cooldown, next retry in 60s (see the first skipped frame
above)`, 76.7 s drop to done. Three VizieR refused, 5 frames: three
`bandaid:` lines on the panel 3 s before `Batch prep done: 793 photometry
stars`, GAVO answered, 5 ok in 16 s. All four refused, 20 frames: 80 POSTs,
a `batch prep failed` line per frame, no cooldown, 13 s. No page errors. 540
pytest / 1 skipped, 97 node.

# bandaid pin moved to 66b4e03 (2026-11-01)

66b4e03 is the merge of bandaid PR #175, closing bandaid #174, filed
2026-10-31 by a tester whose native watcher was killed by the Linux OOM
killer. A Seestar frame partly occluded by a house fit an FWHM of 85.8 px
from the 50x50 stacked cutout (the near-flat stack leaves the Gaussian
width unconstrained, up to the fit's bound of about 118 px). Apertures and
annuli are sized in FWHM, so with the default `radii=(1,)`, `gap=4`,
`annulus_width=3` every star got an annulus of radius 687 px and photutils
built a 1374 px square float64 mask per star: 14 MB times 223 stars, 7.3 GB
resident. The fix: `calibration_sequence` raises `PSFFitError`, a new
`FrameError` exported from `bandaid`, when the fitted FWHM exceeds
`fwhm_cutout_half` (25 px for the Seestar50 profile); the frame is
`skipped: PSFFitError`, and on the first frame of a batch `prepare_batch`
wraps it in a `BatchPrepError` ("cannot measure an FWHM: ...") as it does
`TooFewStarsError`, which `make_bandaid_processor` catches and retries on
the next frame. Nothing else changed between 98183ca and 66b4e03:
`pyproject.toml`, `writers.py` and the QA columns have no diff, so
`process_frame`, `BatchPrep`, `FrameResult`, `qa_record_skipped` and the
report schema are untouched; eloy stays a056c91, twirl 0.5.2. `pixi run
test` 530 passed (518 plus the 12 uncommitted summary-viewer tests), `pixi
run test-js` 97 passed.

This is the browser side of issue #20. The per-frame `MemoryError` rows in
the tester reports are that same mask: "Unable to allocate 14.2 MiB for an
array with shape (1366, 1365)" is a mask for an FWHM of 85 px (16 times the
FWHM on a side), and the five reported shapes (742, 1366, 1387, 1421, 1441)
correspond to FWHMs of 46 to 90 px, the same range as the native report.
All five landed on the last frames of dawn runs, where the brightening sky
leaves no real star image, which is the occluded-frame case by another
route. The wasm heap simply refused the allocation where native Python kept
going. The "catalog-star pairwise matrix" reading in #20 was wrong, and so
were both heap hypotheses; per-frame time was flat because nothing
accumulated. What the pin does not do: the ceiling is the cutout half-width,
not a tunable, so a frame fitting 15 to 25 px would still pass and still
want 240 to 400 px masks per star, which a rich field would not fit in the
wasm heap. Across the 10,419 tester frames with a measured FWHM the maximum
is 7.2 px and none lies between 8 and 25 px, so the pin covers every case
seen; #20 stays open for that gap unless Matt decides otherwise.

Native CLI at 66b4e03 (eloy env, `BANDAID_BALLET_BACKEND=numpy`, bandaid
from a git worktree on PYTHONPATH with an import-path assert, the same
`{"observer": "WCR", "site_elev": 300.0}` metadata): 155/155 ok in 71.5 s,
no warnings or skips, kept as `~/Downloads/ls_psc_reference_star_66b4e03/`.
It is byte-identical to `ls_psc_reference_star_98183ca/`: `diff -rq` is
silent over all 155 `.star` files and `qa_manifest.csv`, and the comparison
script finds 46,216 matched rows with no field differing. Note the `.star`
files record neither the bandaid commit nor a timestamp, only the schema
string, so two pins that agree are indistinguishable from the files alone.

Browser run, `pixi run build-dash` with BROWSER_PHOTOM_FEEDBACK_URL unset
(consent box present, unchecked, disabled), Playwright 1.64.1 driving the
installed Chrome headful with the drive_98183ca.mjs driver unchanged, the
155-frame LS Psc subset, observer WCR, elevation 300.0: 155 ok, 0 skipped,
median 0.8 s/frame, 210 s from drop to done (98183ca: 210.2 s), no page
errors. CDS hung again: the CDS POST went out at 14.3 s and the IDIA POST
at 84.3 s, the 70 s cap, and IDIA answered. With the build stamps stripped
from the file names the zip is byte-identical to the 98183ca browser zip
(0 differing lines over 310 files; TG has 13,210 rows in both). Against
native 98183ca (and so native 66b4e03) the picture is exactly the last
bump's: one browser-only TG row (frame 004601, tot_count about 1,700, at
the SNR edge), fwhm max 2.0e-5 relative (frame 012806), |dx|, |dy| <=
6.4e-5 px (bandaid #155 float32), tot_count max 8.8e-3, count_err max
1.8e-2 with the same two rows above 1 % (TR 012806, TB 041108), and the L4
`egain` header differing in the 8th digit on every frame as before. Zip
kept as `~/Downloads/ls_psc_subset155-starlists.bandaid-66b4e03.browser-photom-537daab-dirty.zip`
(built before the commit, hence -dirty). No PSFFitError was exercised in the
browser: the LS Psc set has no washed-out frame, and the tester's
`Light_CzeV616_10.0s_IRCUT_20261030-215223.fit` was offered but not fetched.
The build still reports schema `0.1.dev73+gaddd8f13e`, unchanged by the pin.

# bandaid pin moved to e29ed5c (2026-11-01)

e29ed5c is the merge of bandaid PR #177, closing bandaid #176: `prepare_batch`
takes the batch's frame list (its first parameter is `files`, was
`first_file`; a single `str`/`Path` is still accepted as a one-frame batch,
so the positional call in `make_bandaid_processor` is unchanged) and
prepares the batch from the first frame, in batch order, that yields an
FWHM. Only `TooFewStarsError` and `PSFFitError` advance the walk; any other
`FrameError` on the first frame, and every Gaia, instrument-detection and
observation-time failure, stays fatal. Walked-past candidates get the
instrument-mixing guard when the instrument was auto-detected, they stay in
the batch and are skipped per frame with a `skipped:` QA row, `BatchPrep`
gains `prep_file`, and the `BatchPrepError` names the frame ("cannot measure
an FWHM on <file>: ..." for a one-frame batch, "tried all N frames; the
last, <file>, failed with: ..." otherwise). bandaid logs one WARNING per
passed-over frame and one line naming the prep frame. Nothing else changed
between 66b4e03 and e29ed5c: `pyproject.toml`, `photometry.py`, `writers.py`
and the QA columns have no diff; eloy stays a056c91, twirl 0.5.2.

In the browser the frames arrive one at a time, so `make_bandaid_processor`
still hands `prepare_batch` a single path and does the walk itself by
leaving prep unset after a `BatchPrepError` so the next dropped frame
retries, as it has since the dashboard was written. What this pin changes
for the dashboard is the skip text: "batch prep failed: cannot measure an
FWHM on /tmp/<name>: ..." now names the frame (the MEMFS copy
`ChunkAssembler` assembled, under `/tmp`). That text reaches the tester
reports as the frame's `reason`, where the name is already in the row.
Edits in this repo are the pin and its comment in `pixi.toml`, README (two
mentions), `docs/dashboard.md` (pin history paragraph) and the batch-prep
comment in `make_bandaid_processor`. `pixi run test` 530 passed, `pixi run
test-js` 97 passed.

Native CLI at e29ed5c (eloy env, `BANDAID_BALLET_BACKEND=numpy`, bandaid
from `bandaid-src/src` on PYTHONPATH with an import-path assert, the same
`{"observer": "WCR", "site_elev": 300.0}` metadata, Gaia from astroquery's
cache): the new "preparing the batch from <first frame>" INFO line, no
warnings, 155/155 ok in 65.7 s, kept as
`~/Downloads/ls_psc_reference_star_e29ed5c/`. It is byte-identical to
`ls_psc_reference_star_66b4e03/` (and so to 98183ca): `diff -rq` is silent
over all 155 `.star` files and `qa_manifest.csv`, and the comparison script
finds 46,216 matched rows with no field differing.

Browser run, `pixi run build-dash` with BROWSER_PHOTOM_FEEDBACK_URL unset
(consent box present, unchecked, disabled; build_info bandaid e29ed5c,
browser-photom e8d9cad-dirty), Playwright 1.64.1 driving the installed
Chrome headful with the drive_98183ca.mjs driver unchanged, the 155-frame
LS Psc subset, observer WCR, elevation 300.0: 155 ok, 0 skipped, median
0.8 s/frame, 210 s from drop to done (66b4e03: 210 s), no page errors. CDS
hung again: the CDS POST went out at 12.9 s and the IDIA POST at 82.9 s,
the 70 s cap, and IDIA answered; no GAVO request. With the build stamps
stripped from the file names the zip is byte-identical to the 66b4e03
browser zip (0 differing files over 155, 477,050 lines each). Against
native 66b4e03 (and so native e29ed5c) the picture is exactly the last two
bumps': one browser-only TG row (frame 004601), fwhm max 2.0e-5 relative
(frame 012806), |dx|, |dy| <= 6.4e-5 px (bandaid #155 float32), ra/dec to
1.4e-14, tot_count max 8.8e-3 (TB 035213), count_err max 1.8e-2 with the
same two rows above 1 % (TR 012806, TB 041108), and the L4 `egain` header
differing in the 8th digit on every frame. Zip kept as
`~/Downloads/ls_psc_subset155-starlists.bandaid-e29ed5c.browser-photom-e8d9cad-dirty.zip`.
The 155-frame runs do not exercise the walk: the LS Psc set's first frame
yields an FWHM, so natively the prep frame was frame 1 with nothing passed
over, and the browser never gives `prepare_batch` more than one frame. The
build reports schema `0.1.dev73+gaddd8f13e`, unchanged.

## The walk, forced with synthetic frames (2026-11-01, same evening)

Three six-frame folders in `~/Downloads`, each two synthetic frames made
from the first LS Psc frame's header (so the Seestar50 profile still
auto-detects; DATE-OBS set to 04:00:01 and 04:00:02 so they sort first)
followed by copies of the first four real frames; the same native CLI
invocation as above, then the same Playwright driver against the e29ed5c
`dist-dash`. Frame `000001` is sky noise only (the real median and MAD, no
stars) in all three.

`ls_psc_walk6_psferr/`, the intended case: `000002` is the real frame
blurred with a 14 px Gaussian, stretched 3x and given fresh sky noise;
`calibration_sequence` fits 36.9 px on it. Natively bandaid logged "no FWHM
from ...000001.fit (only 0 stars detected (need at least 3)); trying the
next frame", the same for `000002` ("no usable PSF: fitted FWHM 36.9 px
exceeds the 25 px cutout half-width"), then "preparing the batch from
...002201.fit after passing over 2 frame(s)"; 793 photometry targets as in
the clean run; QA rows `skipped: TooFewStarsError`, `skipped: PSFFitError`,
then four `ok`, and the four `.star` files are byte-identical to the
66b4e03 reference. In the browser the two frames are skipped with "batch
prep failed: cannot measure an FWHM on /tmp/...000001.fit: only 0 stars
detected (need at least 3)" and "... /tmp/...000002.fit: no usable PSF:
fitted FWHM 36.9 px exceeds the 25 px cutout half-width", then "Batch prep
done: 793 photometry stars" and 4 ok in 95 s (70 s of it the CDS hang, IDIA
answered); the zip's four star lists match native as the 155-frame run does
(same rows per filter, fwhm to 1e-5). Zip kept as
`~/Downloads/ls_psc_walk6_psferr-starlists.bandaid-e29ed5c.browser-photom-e8d9cad-dirty.zip`.

`ls_psc_walk6/` and `ls_psc_walk6_psf/` show the gap `docs/dashboard.md`
describes. Their `000002` frames (blur 20 px, and blur 14 px with a
different noise draw) fit 8.11 px and 24.75 px respectively, both under the
25 px ceiling, so prep accepted them as the prep frame after passing over
`000001`: the contamination flag, evaluated at that FWHM times 1.25, left
616 and 96 of the 793 photometry targets, and the four real frames then
measured 94/72/91/90 and 20/19/20/21 stars instead of 113/92/117/113. The
bad frame itself was skipped per frame a moment later, with
`WCSScaleError` (twirl solved 5.18 and 7 arcsec/px against 2.38), but prep
does not plate-solve, so it had no way to reject it. The browser did the
same on `ls_psc_walk6/` ("Batch prep done: 616 photometry stars", browser
and native star lists agree). The FWHM such a frame fits is a matter of
which noise peaks detection finds: the same 14 px blur gave 5.3, 24.8, 34.6
and 36.9 px across four noise seeds. None of this is new with e29ed5c (a
first frame like that always seeded prep); the walk just makes it reachable
from later frames too. Possible bandaid follow-up: have prep require more
than an FWHM of its candidate (a plate solve, or a sanity bound on the FWHM
well below the cutout half-width): filed as bandaid #178.

# The median s/frame covers photometered frames only (2026-11-02)

Issue #25. `RunState.frame_skipped` used to append a skipped frame's
duration to `frame_times`, so the status line's `median N s/frame` and the
`median_s` field in the tester report header mixed skips in with
measurements. Since PR #23's Gaia batch-prep cooldown, a stalled run is one
71 s prep failure followed by 19 cooldown skips of ~0 s each, and the
forced-failure run (c) above ended on
`20/20 uploaded · 0 photometered · 20 skipped · 0 remaining · median 0.0 s/frame`:
a run that measured nothing read as a fast one. A skip costs a different
amount than a measurement either way (~0 s in a cooldown, however far
bandaid got before raising otherwise), so no mix of the two describes
anything.

`frame_skipped` still takes `seconds` (the caller times every frame, and
the `on_frame` hook still gets the elapsed time) but no longer records it;
`median_seconds` is over photometered frames only, and the status line
shows no median until the first frame is photometered. The report schema
and worker are unchanged: `median_s` keeps its name, and its meaning
narrows to photometered frames. Reports from builds before this one are
therefore not comparable on `median_s` when the run had many skips; on a
run with few or no skips the two definitions agree closely.

# A failed run's report says why it failed (2026-11-02)

Issue #19. A run that died was reported as `run.outcome = "failed"` and
nothing else. Report `2fdf95f8` (2026-10-20, one tester, 466 CzeV616
frames) is the case that made the gap plain: 310 frames, every one `ok` at
~1.9 s/frame, final chunk present, no merge flags, and then the run ended
as failed. The tester's retry processed all 466 frames, so the frame after
the crash point was not a bad file. Whether it was the 10-minute watchdog,
a kernel error or the upload loop dying, the report could not say: the
front end's `cancel` carried a reason the kernel collapsed to "failed",
and the status-line text the tester saw was dropped.

The final chunk of a failed run now carries `run.failure`,
`{"reason", "message"}`: `reason` is the cancel's (`timeout`, `error`,
`upload`) and `message` the text the status line showed after `Error: `
(for `error`, the kernel's own exception text). The schema caps the
message at 300 characters with the comment's character rules and
`additionalProperties: false`; it is absent, not null, on every chunk but
a final `failed` one, so reports from older dashboards still validate.

It is built in the kernel, not the page. Every `cancel` now carries the
status-line text as `message` (`cancelMessage` in `dropzone.js`);
`PhotometryDashboard._on_cancel` hands reason and message to the `on_end`
hook as an optional third argument (failed runs only, so two-argument
hooks keep working for `done` and bare cancels); the view's
`build_header(failure=...)` cleans them with `clean_failure`, which reuses
the skip-reason cleaner (one line, URLs as `[url]`, 300 characters), and
the cleaned failure rides in the header of `report_end`. The page only has
to drop it from any chunk that is not the final `failed` one, which
`buildReportChunk` and `build_chunk` both do. Cleaning on the page instead
would have meant a second, JavaScript copy of the text rules; this way
there is one, the host tests validate it against the schema (and the
cross-validation test against the worker's own validator), and the
"Preview report" button shows it after a failed run. The consent text
says a failed run's report includes the error message.

`scripts/pull_feedback.py` adds `failure=<reason>: <message>` (message cut
to 80 characters) to a failed report's summary line, and copes with a
missing or malformed failure object. Deploy the worker before the Pages
build: until it is redeployed, the running worker refuses every failed
run's final chunk that carries the new field.

The tester-report review page, `scripts/feedback_summary.py` (previously
parked uncommitted), is committed in the same PR, and shows the failure too: a "Failed" row with reason and message in
each failed report's header, the reason next to the outcome pill in the
overview, and a `failed: <reason>: <message>` line in `--text`. It reads
the field through `pull_feedback.failure_text`, so a missing or malformed
failure shows nothing rather than raising. A run that photometered
nothing (`median_s` null since PR #28) now shows `median -` instead of
`median None`.

# bandaid pin moved to 9baaf7c (2026-11-05)

9baaf7c is bandaid main as of 2026-11-05 20:11 UTC, the merge of bandaid
PR #186 ("Require photutils >= 3.1.1 and re-lock"), after PR #157
("Require photutils >= 3.1", merged ad6b3fa) and PR #180 (merged 6f7f53a).
`pyproject.toml` now requires `photutils>=3.1.1`. photutils 3.1 is the
first release with the compiled sigma-clipped `ApertureStats` that bandaid
#103 / PR #156 wanted: bandaid expected about 26 % less time per frame
natively against photutils main, and this PR measured about 23 % against
the 3.1.1 release (A/B below), with output that differs only at the last
bit. So this is the
first pin since 98183ca whose photometry is expected to change relative to
the previous one, at the last bit.

PR #180 ("Check the prep frame can fill the output schema; drop Seestar
keys it never has"): `prepare_batch` gains the keyword
`user_specific_metadata=None` and, after parsing the observation time and
before the Gaia query, calls `_check_output_metadata({**metadata,
**(user_specific_metadata or {})}, prep_file)`. That raises
`FrameMetadataError` (a `FrameError`, not a `BatchPrepError`) naming every
StarList key that is missing or None (required keys) or absent (optional
keys, i.e. `stack`). The Seestar50 profile drops `"site_elev": "@SITEELEV"`
and `"observer": "@obscode"` (no real Seestar frame has either card) and
keeps `"stack": "@STACKCNT"`. That check is `photometry.py`'s only change;
`writers.py` has no diff. The rest of e29ed5c..9baaf7c is the
`pyproject.toml` changes (the photutils floor and the photutils-dev source
rev), docs (PRs #168, #179), README/CHANGELOG, the `__init__` docstring URL
and the cli.py `weights` help text. eloy stays a056c91, twirl 0.5.2.

For the dashboard: `make_bandaid_processor` called `prepare_batch(path,
cnn=cnn, config=config)` with no user metadata, so at 9baaf7c every prep
attempt would raise `FrameMetadataError` for `observer` and `site_elev`;
that propagates out of the processor's `process_frame`, `FrameProcessor.run`
reports it as "FrameMetadataError: ...", prep stays unset, and every frame
fails fast. The form already supplies both keys as `user_meta`, passed to
`bandaid.process_frame` as `user_specific_metadata=dict(user_meta)`; the
prep call now gets the same, read live per attempt:

    batch["prep"] = prepare_batch(
        path, cnn=cnn, config=config,
        user_specific_metadata=dict(user_meta),
    )

The fake `prepare_batch` in `tests/test_bandaid_processor.py` records what
it was given (and no longer defaults it, so every test fails if the
processor stops passing it), and a new test checks prep gets a copy of the
live form metadata (a later edit does not rewrite what one attempt saw, and
does reach the next attempt).

After review (second commit), `make_bandaid_processor` also catches a
`FrameMetadataError` from `prepare_batch` (a `FrameError`, so the
`BatchPrepError` clause missed it) and reports it as `batch prep failed:
<reason>`: prep stays unset, the next frame retries, the Gaia cooldown is
untouched, no QA row. The realistic trigger is blank form latitude or
longitude (the form calls them optional) on a frame without
`SITELAT`/`SITELONG`. The reason drops the MEMFS path, and bandaid's CLI
advice ("map them in the instrument profile's header_map or supply them
with --user-metadata") is replaced by "(the form or the frame header has to
supply them)". Uncaught, every frame of the folder failed through
`FrameProcessor.run` as "FrameMetadataError: /tmp/<name>: ...", and the
watch notebook would have retried each file five times. Each attempt still
pays the calibration either way (the check runs after detection, the FWHM
and the CNN); the catch buys the skip reason, not less work. The same clause now
covers a header keyword missing or unparsable on the prep frame (DATE-OBS,
pointing, gain, NAXIS), which used to propagate the same way; an
undetectable instrument never reaches it (bandaid's
`_resolve_batch_instrument` re-raises `InstrumentDetectionError` as
`BatchPrepError`). Review on PR #31 narrowed the hint: "(the form or the
frame header has to supply them)" only when every key bandaid names is in
`FORM_METADATA_KEYS` (observer, site_elev, site_lat, site_lon), "(the frame
header has to supply them)" otherwise.

The channel. emscripten-forge renamed its channel on 2026-11-05
(emscripten-forge/recipes PR #8266, merged 11:58 UTC): main-branch builds
now upload to `https://repo.prefix.dev/emscripten-forge/4x` (prefix.dev org
channel `@emscripten-forge/4x`). The old `https://prefix.dev/emscripten-forge-4x`
still serves but is frozen from before the rename and will never get
photutils 3.1.1. The new channel holds every package the old one had (3410
entries) plus photutils 3.1.1 (`photutils-3.1.1-np23py313h07ed413_0`, built
from emscripten-forge/recipes PR #7636, uploaded 15:54 UTC) and ujson
6.1.0. That is what made this bump possible the same day bandaid merged
#186. environment.yml now lists the new channel (with a comment on the
rename) and `photutils>=3.1.1`, so a solve against the frozen channel fails
instead of quietly building an older photutils. A `mamba create --dry-run
--platform emscripten-wasm32` of environment.yml (minus the pip block)
against the new channel resolves photutils 3.1.1, python 3.13.1, numpy
2.5.4, scipy 1.18.0, astropy-base 8.0.2, xeus-python 0.19.0: the versions
of the current dist-dash build apart from photutils. photutils 3.1.1's
floors (astropy>=7, numpy>=2, scipy>=1.15) are met, its recipe run deps
are unchanged (numpy, astropy, scipy, shapely), and the recipe's wasm smoke
test passed.

Edits in this repo: the pin and its comment in `pixi.toml`; environment.yml
(channel, photutils floor); the `prepare_batch` call and the
`make_bandaid_processor` docstring; the processor test; README (two
mentions); `docs/dashboard.md` (pin history paragraph, and the Metadata
section, which still quoted the two dropped profile mappings). `pixi run
test` 608 passed, `pixi run test-js` 105 passed (609 and 105 after the
review commit below).

Validation, native (2026-11-05, scratchpad pixi env: python 3.13.18, numpy
2.5.4, astropy 7.2.0, scipy 1.18.1, photutils 3.1.1, twirl 0.6.0, bandaid
9baaf7c on PYTHONPATH, BANDAID_BALLET_BACKEND=numpy): 155/155 frames in
78.1 s (65.7 s at e29ed5c in the eloy env). Against the native e29ed5c
reference (made in the eloy env: numpy 1.26.4, photutils 2.3.0) 0 of 155
.star files are byte-identical: ra, dec and peak_count identical; x/y
differ by up to 6.1e-5 px (the numpy-2 float32 centroid rounding, bandaid
#155, now on both sides of the browser comparison for the first time);
tot_count differs in 46163 of 46216 matched rows, median 1.9e-6, 99th
percentile 3.7e-5, max 8.8e-3 relative; count_err max 1.8e-2 relative;
bkgd_count max 1.2e-3; fwhm max 1.8e-5; one extra TG row (frame -004601,
SNR ~2) just above min_snr; egain header differs by up to 1.9e-4 (L4's
per-star median). The reference set for the next bump is
`~/Downloads/ls_psc_reference_star_9baaf7c/`.

photutils-only A/B, native (2026-11-05): bandaid 9baaf7c run twice in the
same scratchpad env with only photutils changed (3.0.0 from conda-forge
versus 3.1.1; numpy 2.5.4, astropy 7.2.0, scipy 1.18.1, twirl 0.6.0, eloy
a056c91 identical). Same prep frame, 793 targets; row sets identical in
every filter (TR 10062, TB 7763, TG 13210, L4 15182, the extra TG row in
both); x, y, fwhm, ra, dec and peak_count identical; tot_count, count_err,
bkgd_count and the egain header differ at the last bit only (max relative
2.3e-14, 6.7e-15, 4.7e-16 and 5.1e-15; 0 of 155 files byte-identical for
that reason). Wall time 101.5 s at 3.0.0 versus 78.1 s at 3.1.1 (user CPU
254 s versus 108 s). So the 0.9 % tot_count and 1.8 % count_err outliers
against the e29ed5c reference above come from the reference's older stack
(numpy 1.26.4, photutils 2.3.0, eloy env), not from photutils 3.1.1;
bandaid's "output differs only at the last bit" holds for the 3.0.0 ->
3.1.1 step. Scratchpad outputs: out_9baaf7c/ and out_9baaf7c_pu300/ under
this session's native-9baaf7c/.

Browser run at 9baaf7c (2026-11-05, dist-dash built from 8420560 against
the renamed channel; empack_env_meta.json lists
photutils-3.1.1-np23py313h07ed413_0, so the kernel loads 3.1.1; against the
manifest the deployed Pages build serves, the kernel differs in exactly
bandaid, photutils and five pure-Python conda-forge packages that move on
every rebuild, certifi, platformdirs, pyvo, soupsieve and typing-inspection,
while numpy, scipy, astropy, twirl and eloy are the same tarballs): 155/155
frames photometered, 0 skipped, no `[skip]` lines, about 165 s from drop to
done, median 0.6 s/frame on the status line (per-frame lines 0.4 to 0.5 s
with 158 to 175 stars). CDS hung and IDIA answered 70 s later, as on
2026-11-01. Star lists stamped `bandaid-9baaf7c.browser-photom-8420560`;
zip kept as
`~/Downloads/ls_psc_subset155-starlists.bandaid-9baaf7c.browser-photom-8420560.zip`.
Against native 9baaf7c (`~/Downloads/ls_psc_reference_star_9baaf7c/`):
same schema version, row counts identical in all four filters with no
one-sided rows, x float32-exact 17970 of 46217 on both sides, max |dx| and
|dy| 1.2e-4 px, fwhm max 2.2e-5 relative, tot_count max 6.1e-3 (TG
-045725), count_err max 1.1e-2 (TB -041108), bkgd_count max 1.0e-3, egain
header differs on every file at about 1e-7: the Ballet sgemm-versus-numpy
round-off of issue #8, the same picture as at e29ed5c. Against native
e29ed5c the browser shows exactly what native 9baaf7c shows (the numpy-2
float32-exact x/y, the extra TG row in -004601, tot_count up to 8.8e-3), so
the browser and native sides moved together. Playwright driver and compare
outputs in this session's scratchpad browser-9baaf7c/.

# bandaid pin moved to 1cf212a (2026-11-28)

The runs below were made with only the pin changed (`fetch-bandaid` at
1cf212a on branch `bump/bandaid-core-replaced`); the report-column changes
that complete the bump are listed at the end. 1cf212a is
bandaid main (merge of PR #196), 38 commits past 9baaf7c, and includes
PR #183 (`seestar_core_replaced` star flagger, on by default through the
Seestar50 profile; `FrameResult.schema_version` 2; QA column
`n_core_replaced`). The dashboard preps from one frame and passes no
`state_frames`, so the browser gets the exact per-frame test only, not the
static replacement map (bandaid #184 is still open).

Host tests at this pin: `pixi run test` 612 passed, 1 failed
(`test_qa_columns_match_the_pinned_bandaid`: `QA_COLUMNS` in
`content/feedback_report.py` and `feedback/report.schema.json` lack
`n_core_replaced`, so tester reports silently drop it). `pixi run test-js`
was not rerun (no JS change).

Native, 155 LS Psc frames, scratch pixi env as on 2026-11-05 (python 3.13,
numpy 2.5.4, astropy 7.2.0, scipy 1.18.1, photutils 3.1.1, twirl 0.6.0,
eloy a056c91, `BANDAID_BALLET_BACKEND=numpy`, bandaid CLI):

- Control, 9baaf7c: 155/155 `.star` files byte-identical to
  `~/Downloads/ls_psc_reference_star_9baaf7c/`.
- 1cf212a with `--no-instrument-flags`: 155/155 byte-identical to the same
  reference. Nothing else in the 38 commits changes LS Psc output.
- 1cf212a, flag on, static map (CLI default; map of 3087 pixels): 25 star
  rows dropped per filter (0.16 % of L4's 15182; 16 distinct stars, 20 of
  155 frames). Every surviving row is identical to the flag-off run.
- 1cf212a, flag on, exact test only (`_load_state_frames` patched to return
  nothing, which is what the dashboard does): 16 rows dropped per filter
  (0.11 % of L4; 10 distinct stars, 13 frames). The map accounts for the
  other 9.
- No star is dropped often: the worst is 4 of its 155 frames.
- Wall time 51 to 53 s against 65 s for the 9baaf7c control run just
  before (one run each, same machine).

Browser (dist-dash built from 58ed042 plus the pin change, feedback URL
unset, headless system Chrome driven by Playwright): 155/155 photometered,
0 skipped, median 0.6 s/frame, 184 s from drop to done (CDS refused at
once, IDIA hung about 60 s, CfA answered). Against the native exact-only
run: row counts identical in all four filters with no one-sided rows, so
the same 16 rows are dropped; max |dx|, |dy| 1.2e-4 px; fwhm max 2.2e-5
relative; tot_count max 6.1e-3 (TG -045725); count_err max 1.1e-2 (TB
-041108). These are the same figures as at 9baaf7c (issue #8 round-off).

Kept in `~/Downloads`: `ls_psc_reference_star_1cf212a_exact_only/`,
`ls_psc_reference_star_1cf212a_with_map/`, the browser zip
(`...bandaid-1cf212a.browser-photom-58ed042-dirty.zip`),
`ls_psc_drive_dashboard.mjs` (the Playwright driver),
`ls_psc_flag_drop_counts.py`, `ls_psc_native_runs_1cf212a.sh` and
`ls_psc_native_env_pixi.toml`.

Made into the pin bump the same day: `n_core_replaced` added to
`feedback_report.QA_COLUMNS` (a count column), to `qa_row` in
`feedback/report.schema.json` and to the review page's statistics table
(`scripts/feedback_summary.py`); the pin comment in `pixi.toml` and the pin
named in `docs/development.md`, `docs/notebooks.md` and `docs/dashboard.md`
updated. `pixi run test` 613 passed, `pixi run test-js` 105 passed, worker
tests 81 passed. The worker imports the schema and refuses unknown row
keys, so the deployed worker rejects chunks from this build until it is
redeployed: deploy the worker from this branch before merging. Still open
in issue #30: the static map for the browser, and what the log panel says
about it.

# Trial of bandaid PR #199 at 59a139d: Seestar static list built as frames arrive (2026-11-29)

A trial against an open bandaid pull request, on the local branch
`trial/bandaid-incremental-star-flags` (on top of the 1cf212a pin bump),
so that anything awkward in the API can still change before it merges.
Not for merging as is: the pin names a pull-request head.

bandaid PR #199 (closes bandaid #184, the part of issue #30 still open)
adds `prepare_batch(..., incremental_star_flags=True)`, `reflag_stars`
and `finish_star_flags`. The Seestar's static list of camera-replaced
pixels is then built inside `process_frame` at the 20th frame that reaches
the flagger; the frames before it are flagged with the exact per-frame
test only until the caller writes them again.

What changed here:

- `make_bandaid_processor(..., incremental_star_flags=False,
  on_reflag=None)`. On, it keeps each measured frame's `FrameResult` and
  `.star` path until `reflag_stars` returns True for it, then writes the
  file again and recomputes its QA record with `qa_record_ok`. The
  returned callable has `finish()` (calls `finish_star_flags`, then tries
  the kept frames once more). A rewrite that leaves no usable star removes
  the file and logs it. Nothing in the rewrite step can fail the frame
  whose call it runs inside. One log line when frames are rewritten:
  `Star flags settled at frame 20: 20 earlier starlist(s) written again in
  0.18 s (flagged stars in them 128 -> 131).`
- `LazyProcessor.finish()`, and `DashboardView._on_run_end` calls it from
  the dashboard's end hook, before the tester report is closed and before
  the run is offered for download. `dashboard_view.INCREMENTAL_STAR_FLAGS
  = True` turns it on for the dashboard.
- The watch notebook is unchanged and stays on the exact-only path: its
  retry loop can pass a frame to bandaid twice, and each call counts
  toward the 20 frames.
- Eight tests in `tests/test_bandaid_processor.py`. `pixi run test` 621
  passed, `pixi run test-js` passed.

Not done, and needed before this ships:

- The tester report's row for each of the first 19 frames is sent when the
  frame finishes, before it is re-flagged, so its QA values
  (`n_core_replaced`, star counts) are the first-pass ones. `on_reflag`
  hands the view the recomputed record, but nothing uses it yet. Either
  the first rows are held back until the list is settled, or a corrected
  row is sent (a report-schema and worker change).
- A frame whose rewrite removes its file was already counted as measured
  on the page.
- The notebook's retry.

Browser runs (headless system Chrome driven by Playwright, feedback URL
unset, the built page served locally; per-frame times read from the log
panel with the per-frame line patched to milliseconds in the served copy
only):

- SS Leo, first 40 frames (30 s exposures), three runs each way. Median
  time per frame, frames 2 to 19: 0.624, 0.624, 0.625 s on; 0.556, 0.548,
  0.549 s off, so about 75 ms (13 %) more per frame while the list is being
  built. Frame 20: 0.81 to 0.83 s on, 0.54 to 0.57 s off; 0.18 s of the
  difference is writing 20 files again. Frames 21 to 40: 0.546 to 0.554 s
  on, 0.546 to 0.558 s off.
- LS Psc, 155 frames, one run each way: frames 2 to 19 0.664 s on, 0.589 s
  off; frame 20 0.811 against 0.593 s; frames 21 to 155 0.535 against
  0.537 s. 155/155 photometered both ways.
- Memory, SS Leo 40 frames, one run each way with `tracemalloc` started at
  import and the WebAssembly heap top read with `sbrk(0)` (both only in
  the served copy; tracing roughly doubles the frame time, so these runs
  give no timings). Traced bytes in use after frame 1: 235.7 MB on, 220.0
  off (+15.7 MB, the builder). After frame 19: 239.1 against 221.4
  (+17.7 MB; the 19 kept frames add about 2 MB, 110 KB each). After frame
  20: 224.3 against 221.5 (+2.8 MB stays). Peak traced: 316.0 against
  298.4 MB (+17.6). Heap top: 536.7 against 521.0 MB through frame 20,
  544.6 against 521.0 MB from frame 21 on (+23.6 MB; the heap never
  shrinks). The renderer's resident size (1.2 to 1.9 GB peak) scatters by
  more than that from run to run and shows nothing.

Output:

- SS Leo, on against off: the on run loses 3 L4 rows in frames 1 to 19
  (frames 1, 4 and 15), 1 in frame 20 and 7 in frames 21 to 40; no row is
  added and every surviving row is identical. Frame
  `Light_SS Leo_30.0s_IRCUT_20260417-224021` loses the star at x=608.61,
  y=946.22 in all four filters, as bandaid's own run does. Two on runs are
  identical.
- SS Leo, first 17 frames only: the list is built at the end of the run
  (`Star flags settled at the end of the run: 17 earlier starlist(s)
  written again in 0.15 s`), and the 17 files are identical to the same
  frames of the 40-frame run.
- LS Psc 155: 15166 L4 rows off, 15157 on. These are the row counts of the
  native 1cf212a exact-only and with-map runs, and the on run matches the
  native with-map run row for row (the same 9 rows of 8 stars dropped,
  none in the first 19 frames).

Kept in `~/Downloads/browser_photom_trial_59a139d/`: the driver
(`drive_trial.mjs`), the server (`serve.py`; `python -m http.server`
drops connections when a Voici page opens a few hundred at once), the run
script, and each run's log lines, memory samples, page text and zip.
The kernel reads the dashboard's Python files from
`dist-dash/xeus/browser-photom/kernel_packages/mount_0.tar.gz`, not from
`dist-dash/files/`, so a patch to a built copy has to go into that archive.

# bandaid pin moved to 3ff5ac9; static list built as frames arrive (2026-11-30)

bandaid PR #199 merged as 3ff5ac9, 25 commits past 1cf212a (PR #198, the
streaming builder, then #199, the caller's API). `src/` is the same as at
59a139d, the commit the trial above ran, so its timing and memory numbers
stand; the merge changed only the API page's example, which now skips
frames with no tables (found in the trial). No requirement moved, so
`environment.yml` is unchanged. The trial branch became the pin bump:
branch `bump/bandaid-incremental-star-flags`, on top of the 1cf212a bump
(PR #39, not merged yet).

On top of the trial's code:

- The tester report waits for a frame's star flags. `_report_frame` now
  queues the row and `_flush_rows` sends queued rows from the front, up to
  the first frame the processor still lists in `pending()`; `_on_reflag`
  (the processor's `on_reflag` hook) replaces a queued row's QA record, and
  `_report_end` sends whatever is left once the processor has finished. So
  the first 19 measured frames' rows go out together when the list is
  built, in frame order, each describing its file as finally written. No
  change to the report schema, the page or the worker. The cost: a run
  that dies in its first 19 measured frames leaves a report with a header
  and no rows.
- `on_reflag(name, qa, schema_version, reason)`: on a rewrite that leaves
  no usable star the file is removed, `qa` is a skipped record and `reason`
  says why, and the row is reported as skipped. The page had already
  counted the frame as measured.
- `process_frame.pending()` and `LazyProcessor.pending()`.
- The watch notebook is not changed and leaves the option off (it is not
  in use; its retry could count a frame twice).
- Pin and its comment in `pixi.toml`; the pin named in
  `docs/development.md`, `docs/notebooks.md` and `docs/dashboard.md`, which
  also describes all of the above.

Tests: `pixi run test` 626 passed (13 new: 8 for the processor, 5 for the
report), `pixi run test-js` 105 passed, worker tests 81 passed.

LS Psc, 155 frames, at 3ff5ac9:

- Native (`bandaid process`, default flags, the scratch env of the
  1cf212a trial): 155/155 in 68 s. Row for row and value for value the
  same as the native 1cf212a run with the full list, in all four filters
  (15157 L4 rows). Kept as `~/Downloads/ls_psc_reference_star_3ff5ac9/`.
- Browser (dist-dash built from this branch, feedback URL unset, headless
  system Chrome driven by Playwright): 155/155 photometered, 0 skipped,
  median 0.5 s/frame, 105 s from drop to done. Log: `Star flags settled at
  frame 20: 20 earlier starlist(s) written again in 0.15 s (flagged stars
  in them 7 -> 7).` Against the native run: row counts identical in all
  four filters with no one-sided rows (10037 TR, 7738 TB, 13185 TG, 15157
  L4), so the browser now drops the same 25 L4 rows as native, 9 more than
  the exact test alone; max |dx|, |dy| 1.2e-4 px; fwhm max 2.2e-5 relative;
  tot_count max 6.1e-3 (TG -045725); count_err max 1.1e-2 (TB -041108).
  The same figures as at 1cf212a and 9baaf7c (issue #8 round-off). Zip
  kept in `~/Downloads`.
- SS Leo, first 40 frames, browser: identical to the trial's run at
  59a139d.

That covers what was still open in issue #30: the static list in the
browser, and what the log panel says about it (the `Star flags settled ...`
line; a run that ends with fewer than 15 counted frames gets bandaid's own
WARNING as a `bandaid: ...` line, which was not exercised in the browser).

# bandaid pin moved to 702c844; starlists in AAVSO schema 1.0.0 (2026-12-17)

bandaid PR #211 merged as 702c844, 38 commits past 3ff5ac9 (PR #200, a
skipped frame keeps its diagnostics; PR #205, the GAVO polygon and repeated
tries; then #211). bandaid now writes `.star` files to AAVSO starlist
schema 1.0.0 and takes the schema package from AAVSO/public-utils
(`schemas/starlist`) at the tag `aavso-starlist-schema-v1.0.0rc1`; the old
mwcraig/aavso-starlist-schema repository is archived. Branch
`bump/bandaid-starlist-schema-1-0`.

What changed here:

- `pixi.toml`: the pin and its comment. `fetch-starlist-schema` now clones
  AAVSO/public-utils into `aavso-public-utils-src/` and checks out the tag
  (a full clone with tags, because the package's version comes from
  hatch-vcs). `environment.yml` installs
  `./aavso-public-utils-src/schemas/starlist`; `.gitignore` covers the new
  clone. No other requirement of bandaid moved. The schema package now
  wants pydantic >= 2.11; the browser environment solved to pydantic 2.14.2
  with pydantic-core 2.50.2 from emscripten-forge. `environment.yml` now
  asks for `pydantic>=2.11`, because the pip block installs the package
  without its requirements and so does not carry that floor into the
  solve. The build made
  `aavso_starlist_schema-1.0.0rc1` and `bandaid-0.1.dev1046+g702c844fb`.
- `make_bandaid_processor`: when the writer rejects a frame's file
  (`StarListValidationError`), the QA row keeps the frame's measured
  numbers and only its status changes, as bandaid's `process_batch` does
  since PR #200. Before, the row was rebuilt blank. The names the call site
  uses are otherwise unchanged; `FrameResult.schema_version` is still 2 and
  the QA columns are the same, so the tester-report schema and the worker
  are not touched.
- The row sent when a rewrite after star flagging leaves no usable star is
  still the blank skipped record. bandaid never re-flags a frame it has
  written, so it has no line to copy; its other skips of a measured frame
  do keep the numbers. Left as it was on purpose: the case is a guard, and
  the frame's earlier row was built before the flags changed.
- Comments and docs that said the schema has no field for the software: it
  has `photometry_software` now, which bandaid fills with
  `["bandaid <version>"]` and a caller cannot add to, so the two SHAs stay
  in the output file names.
- The form now applies two of the schema's rules before the drop zone is
  enabled: the observer code must be 2 to 7 letters and the site elevation
  between -500 and 9000 m (`validate_metadata`). bandaid does not check
  the code at the start of a run, so without this a mistyped code would
  photometer every frame and then skip every one at write time; at 3ff5ac9
  such a code was written into the files. The rules are not copied: the
  form passes its own fields to the schema's `StarList.model_validate`
  and keeps the errors that name them (latitude and longitude too, which
  were hand copies before), with its own wording for the messages. A code
  not typed in ASCII is refused first, since `str.upper()` turns "ß" into
  "SS" and the schema would accept the result. The host test environment
  gained pydantic and numpy, `pytest.ini` imports the schema package from
  the clone, and `pixi run test` checks the clone out at the pinned tag
  first (it contacts GitHub only when the clone or the tag is missing, so
  the tests run offline once the clone is there). The watch
  notebook runs its `USER_META` through the same check. The tester
  report's own note about an observer code it cannot take (1 to 10 letters
  or digits) now shows only for a code the form accepted, which the form's
  stricter rule makes unreachable; it stays as a guard. This was added
  after the LS Psc runs below, whose form values pass both rules. A
  browser build at 0af8bf6 (headless Chrome, feedback URL unset) was made
  for the schema call: a blank form never calls the schema, so the page
  reaches the form in the same time as with the copied rules (5.5 to 5.9 s
  over two runs each), and the first value typed pays the import of
  pydantic and the schema package, 0.55 s (two runs). A one-letter code, a
  code with a digit, "aß", "ſt" and elevations 9000.1 and -501 kept the
  drop zone off; "wcr" and "WCR" with 300.0 turned it on, and the first 5
  LS Psc frames were all photometered and written.

Tests: `pixi run test` 653 passed (26 new: 1 for the write-time skip row,
25 for the form rules), `pixi run test-js` 110 passed, worker tests 81
passed.

LS Psc, 155 frames, at 702c844:

- Native (`bandaid process`, default flags, a scratch pixi environment:
  numpy 2.5.4, astropy 7.2.0, scipy 1.18.1, photutils 3.1.1, pydantic
  2.14.4, twirl 0.6.0, eloy a056c91; bandaid pip-installed from a clone,
  because it now imports the `_version.py` hatch-vcs writes): 155/155
  written, 0 skipped, 194 s, of which 64 s photometry and about 126 s the
  Gaia query: vizier.cds.unistra.fr answered 404, the IDIA and CfA mirrors
  timed out, and GAVO answered. Kept as
  `~/Downloads/ls_psc_reference_star_702c844/`.
- Against the 3ff5ac9 reference: the same rows in all four filters (10037
  TR, 7738 TB, 13185 TG, 15157 L4), none one-sided, per-list fwhm
  identical, but not bit for bit: ra/dec differ by up to 1.4e-9 deg, x/y
  by up to 3.6e-6 px, tot_count by up to 2.9e-6 relative, count_err by up
  to 7.4e-7, and the L4 egain by about 1e-8 in 94 lists. That is the
  catalog server, not bandaid: 3ff5ac9 run the same day against the same
  GAVO answer matches 702c844 row for row and value for value in all four
  filters, egain included.
- File differences, old to new: `schema_version` "0.1.dev73+gaddd8f13e" ->
  "1.0.0"; each list gains `photometry_software`
  (`["bandaid 0.1.dev1046+g702c844fb"]`), `absolute_focus` (1622.0 on the
  first frame) and `bias` (null); each star gains `fwhm` (null). Nothing
  removed. All 155 files pass the schema package's `validate_file`.
- Browser (built from this branch at aaa366c with the feedback URL unset,
  headless system Chrome driven by Playwright): 155/155 photometered, 0
  skipped, median 0.6 s/frame, 218 s from drop to done. Of that about 62 s
  was the Gaia query (CDS failed at once, the IDIA mirror hung, the CfA
  mirror answered). All 155 files pass `validate_file` and carry the same
  `schema_version` and `photometry_software` as the native ones. Against
  the native run: row counts identical in all four filters with no
  one-sided rows; max |dx|, |dy| 1.22e-4 px; fwhm max 2.2e-5 relative;
  tot_count max 6.1e-3 (TG -045725); count_err max 1.1e-2 (TB -041108).
  The same figures as at 3ff5ac9. No key differs between a browser file
  and its native twin; of the values outside the star rows only the
  per-list fwhm (the round-off above) and the L4 egain (about 1e-8, the
  two catalog servers) differ.
- `~/Downloads/ls_psc_compare_star.py` stops on the new files with
  `KeyError: 'fwhm'` (the per-star fwhm is new, and null). A copy with a
  four-line guard for a field that is absent or null on either side made
  the comparisons above.

Seen on the way, not part of this change: vizier.cds.unistra.fr answered
404 to the Gaia query from both the native run and the browser on
2026-12-17, so the first server in bandaid's list cost nothing but the
second cost a minute.

# Developer notebooks removed; the dashboard is the only front end (2026-12-17)

Removed every notebook except `content/photometry_dashboard.ipynb`, with
the code and docs that existed only for them. The last commit that has
them is e10a4e8, the merge of PR #47.

Removed:

- Notebooks `demo`, `local_images`, `spike_comm`, `watch_photometry`,
  `watch_uploads`; `content/helper.py`; `content/incoming/`;
  `scripts/local_helper.py`; a stray tracked
  `scripts/__pycache__/cors_proxy.cpython-310.pyc`; `docs/notebooks.md`.
- pixi tasks `build`, `serve`, `helper`, `fetch-astrowidgets` (also taken
  out of `build-dash`'s `depends-on`).
- From `environment.yml`: the `./astrowidgets-src` clone and the packages
  only astrowidgets needed (`ipyevents`, `bqplot`, `bqplot-gl`,
  `bqplot-image-gl`, `astro-image-display-api`), and the `matplotlib` and
  `pillow` lines, which were there only for the deleted notebooks and
  astrowidgets. Nothing on the dashboard's path imports either (twirl
  0.5.2, unpacked from the build, imports neither; a desktop bandaid run
  on 3 LS Psc frames with both blocked gave identical starlists). Both
  still reach the kernel as requirements of scikit-image: the new build
  has `matplotlib-base` 3.11.2 and `pillow` 13.0.0, and only the thin
  `matplotlib` wrapper package is gone.
- The `on_prep`, `cnn` and `retry_hint` options of
  `make_bandaid_processor`. Only the watch notebook used them differently
  from the dashboard: `on_prep` for its stage timer and target star, `cnn`
  for its pre-loaded weights, `retry_hint` for its own wording. The tests'
  stand-in CNN already comes from their stub `ballet_sgemm`, and the
  dashboard's hint ("drop the folder or files again to retry now") is now
  written into the cooldown log line itself, unchanged word for word.
- The rest of the options only the notebooks needed: the
  `incremental_star_flags` switch of `make_bandaid_processor` (the
  dashboard always builds the star-flag list as frames arrive, as it did
  with the switch on, and `dashboard_view.INCREMENTAL_STAR_FLAGS` is gone),
  the `log=print` defaults of `make_bandaid_processor` and `load_cnn`, the
  plain-path form of `results_dir` (it is now always a callable), and every
  parameter of `run_dashboard`. `on_result(name, by_filter, prep)` is now
  `on_result(by_filter)`. One test of the switch left off is gone.
- `PLAN.md` and `docs/filesystem-access-notes.md`; the last commit that
  has them is 8635869.
- The "Developer notebooks" link on `pages/index.html`.

Kept on purpose:

- pixi `[dependencies]` (`jupyterlite-core`, `jupyter_server`, `pip`) and
  the `[feature.dash]` split, so neither environment's solve changes; only
  the comment changed. `pixi.lock` is unchanged.
- `.gitignore` entries `dist/` and `astrowidgets-src/`, for old checkouts.
- `docs/speedup-plan-2026-08.md` as history, with a short note that the
  files it names were removed. It is still the source of the dashboard's
  7x hidden-tab figure.
- `docs/dashboard.md` §8 (the comm-throughput measurement behind
  `CHUNK_BYTES`), shortened to the 2026-08-22 table and its conclusion;
  the section numbers are unchanged. §9's "comm throughput (still open)" now
  agrees with §8 that the 2026-08-22 rerun settled it.

Comments and docs that described the notebooks, the lab site or the helper
as current were rewritten; where a design reason was given by contrast
with the old drive-polling notebook, the reason stays.

Tests: `pixi run test` 626 passed (627 before; the one test of a
caller-supplied `retry_hint` is gone), `pixi run test-js` 110 passed,
worker tests 81 passed.

Browser build (bandaid 3ff5ac9, feedback URL unset, built on the scratch
drive): `voici/render/` holds only `photometry_dashboard.html`, `files/`
only the dashboard's modules, 179 MB against 365 MB for the 2026-12-01
build. The kernel went from 110 to 101 packages; 10 left: astrowidgets,
astro_image_display_api, bqplot, bqplot-gl, bqplot_image_gl, bqscales,
ipyevents, traittypes, matplotlib (the wrapper) and pandas (pandas came in
only for bqplot; nothing in `content/`, bandaid, eloy or twirl imports
it), and lazy-importer arrived. Five LS Psc frames in headless Chrome:
the form came up with no Python error and no ImportError for matplotlib
or PIL in the console, 5/5 photometered, 0 skipped, median 0.7 s/frame.
Against the native 3ff5ac9 reference the rows match
one for one in all four filters (380 TR, 272 TB, 487 TG, 553 L4), max
|dx|, |dy| 1.2e-4 px, tot_count max 2.1e-3 relative (a 5-frame run has
no static replacement map, so small differences against the 155-frame
reference are expected). The code changes after this run only removed the
two unused options `cnn` and `retry_hint`, and trimmed comments and docs;
the run was not repeated.

Rebased on 2026-12-18 onto main after the 702c844 pin bump (PR #47) and
the worker test change (PR #49). PR #47's edits to
`content/watch_photometry.ipynb` and `docs/notebooks.md` went with the
files, and its one sentence in `docs/dashboard.md` about the watch
notebook's metadata check was removed. Tests after the rebase:
`pixi run test` 652 passed (653 on main, minus the one removed test),
`pixi run test-js` 110 passed, worker tests 81 passed with the worker's
packages reinstalled (`npm ci`).

The browser build and the 5-frame run were then repeated on the rebased
branch (6ff0bfe, bandaid 702c844, feedback URL unset, built on the scratch
drive). The build is the same as above: only `photometry_dashboard.html`
under `voici/render/`, 179 MB, 101 kernel packages, the same set with only
bandaid and the schema package changed (pydantic 2.14.2, numpy 2.5.5,
twirl 0.5.2, aavso_starlist_schema 1.0.0rc1). The same five LS Psc frames
in headless Chrome: the form came up with no Python error, the drop zone
turned on once the form was filled (so pydantic and the schema package
import in the kernel), no ImportError in the console, 5/5 photometered,
0 skipped, median 0.7 s/frame, every file stating `schema_version`
"1.0.0". Against the native 702c844 reference the rows match one for one
in all four filters (380 TR, 272 TB, 487 TG, 553 L4), max |dx| 6.1e-5 px,
|dy| 1.2e-4 px, tot_count max 2.1e-3 relative (TB; the others within
3.8e-4), fwhm within 2.8e-6 relative, ra/dec within 1.4e-9 deg (the
browser's Gaia answer came from a different server than the
reference's).

A last review, looking only for more to remove, led to the further cuts
listed above (the `incremental_star_flags` switch, the plain-path
`results_dir`, the `log=print` defaults, `on_result`'s extra arguments,
`run_dashboard`'s parameters, `PLAN.md`, `docs/filesystem-access-notes.md`,
the earlier-pin paragraphs of the comment above `fetch-bandaid`, and most
of `docs/dashboard.md` §8). Tests after them: `pixi run test` 651 passed
(652 minus the one test of the switch left off), `pixi run test-js` 110
passed, worker tests 81 passed. The five-frame browser run was repeated on
a build of a08848e: same build size and package set, 5/5 photometered,
0 skipped, the same log-panel lines, and the five `.star` files are
byte-identical to those of the 6ff0bfe run above. `pixi run -e dash
build-dash`, the task the Pages workflow runs, was also run end to end in
a clean checkout of 8635869 with fresh clones, and built the same site.

# browser-photom's version listed in each starlist's `photometry_software` (2026-12-18)

Each `.star` now names this repo beside bandaid in the schema's
`photometry_software` list. bandaid 702c844 sets that list to
`["bandaid <version>"]` itself (`eloy_to_starlist`, overwriting any value
a caller passes) and has no hook for adding an entry, so the dashboard adds
its own after bandaid's writer has run: `add_software_entry` reads the file
as JSON, appends the entry to every list in the set (once), validates the
result with the schema package's `StarListSet`, and writes it back with
`model_dump_json(indent=2)`, bandaid's own serialisation.
`make_bandaid_processor` calls it after every first write and every
rewrite once the star flags settle. The schema allows up to 100 entries
of 1 to 63 characters each, with no pattern and no uniqueness rule.

The entry is `browser-photom <version>`, where the version is the
`pixi.toml` `version` (now 0.1.0) with the build's commit as a PEP 440 local
label, the form bandaid's hatch-vcs version takes: a file from this repo at
848936b says `["bandaid 0.1.dev1046+g702c844fb", "browser-photom
0.1.0+g848936b"]`; a dirty checkout gives `+g<sha>.dirty`; without
`build_info` the entry is `browser-photom unknown`.
`scripts/write_build_info.py` now also writes `VERSION` from `pixi.toml`
(`--pixi-toml`, default this repo's) and fails without one. The SHA tags in
the file and zip names are unchanged.

Checks: read back through the schema and written again, all 155 LS Psc
files of the native 702c844 reference come back byte for byte; with the
entry added, all 155 still validate and differ from the reference only in
the added entry line of each list. Tests: `pixi run test` 664 passed (651
before; 13 new), `pixi run test-js` 110 passed, worker tests 81 passed. The
worker's report schema and the report viewer do not read
`photometry_software`.

Browser check (2026-12-18), on a build of c78a19e made with
`BROWSER_PHOTOM_FEEDBACK_URL` unset: the 155 LS Psc frames in headless
Chrome, twice. Both runs finished with 155 of 155 photometered, and their
`.star` files are byte-identical to each other. All 155 files validate, and
every one of the 620 lists (155 files, 4 filters) reads `["bandaid
0.1.dev1046+g702c844fb", "browser-photom 0.1.0+gc78a19e"]`, the 20 files
written again at frame 20 included (one entry each, not two). Against the
native 702c844 reference the agreement is that of the 702c844 browser run
above: the same rows in every filter (10037 TR, 7738 TB, 13185 TG, 15157
L4), max x and y difference 1.22e-4 px, `fwhm` 2.2e-5 relative; the only
header differences are `photometry_software` and the `egain` and position
differences at the 1e-8 level that the Gaia server causes. Median 0.6 s per
frame, as before; the rewrite at frame 20 took 0.33 s.
