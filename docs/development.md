# Development

How to run the tests and a file-by-file map of the repo. The full tests table
(what each test file covers) is in
[dashboard.md section 10](dashboard.md#10-testing); build and deploy are in
[dashboard.md section 7](dashboard.md#7-build-and-environment).

## Tests

```sh
pixi run test      # host-side pytest over content/photom_dashboard.py
pixi run test-js   # Node's built-in test runner over content/dropzone.js
```

`pixi run test` needs neither astropy nor bandaid — the
photometry step is injected into `PhotometryDashboard` as a plain
`process_frame(path, name)` callable, so the tests exercise metadata
validation, chunk assembly, run-state bookkeeping, zip building, and the full
message-handler protocol against a fake widget. `tests/test_dashboard_view.py`
also builds the real ipywidgets view headlessly to check the tab-visibility
notice and banner; it needs ipywidgets and anywidget, which the default pixi
environment has (anywidget is pinned there for the build).
`pixi run test-js` has no npm dependencies; it runs directly against
`content/dropzone.js` with `node --test`.

The metadata form's check (`validate_metadata`) calls the AAVSO starlist
schema package, so the default pixi environment has pydantic and numpy,
`pytest.ini` puts the package's source
(`aavso-public-utils-src/schemas/starlist/src`) on `pythonpath`, and
`pixi run test` runs `fetch-starlist-schema` first to check out the
pinned tag. That task contacts GitHub only when the clone or the tag is
missing, so the tests run offline once the clone is there.

## Layout

- `environment.yml` — the WASM kernel environment (emscripten-forge + conda-forge noarch).
  The local clones (bandaid, eloy, the starlist schema) and twirl are installed via the
  `pip:` section; jupyterlite-xeus's pip support does **not** resolve dependencies, so
  every runtime dep must be listed as a conda package here. Uses `astropy-base` (full
  astropy, none of the metapackage's "recommended" extras like pandas/pyarrow/dask).
- `content/photometry_dashboard.ipynb` — the Voici dashboard as one cell: calls
  `photom_dashboard.run_dashboard()` and lets the widgets do the rest. Rendered at
  `/voici/render/photometry_dashboard.html`.
- `content/photom_dashboard.py` — kernel-side logic for the dashboard: metadata
  validation, run bookkeeping (`RunState`), chunked-upload assembly straight into MEMFS
  (`ChunkAssembler`), per-frame processing (`FrameProcessor`), the `.star` zip builder,
  and the widget message handler (`PhotometryDashboard`); `make_bandaid_processor()`
  lazily builds the real bandaid pipeline, and is the one place this repo calls it.
  The centroid policy comes from bandaid
  itself (CNN for the brightest ~30 stars, a WCS offset plane for the rest; bandaid
  PR #147), so the dashboard and the bandaid CLI share one policy; `docs/dashboard.md`
  describes it and what still separates their outputs. Everything above that function is
  import-free beyond the standard library, except that `validate_metadata` imports the
  starlist schema package when called, so the tests need neither astropy nor bandaid.
- `content/dashboard_view.py` — the ipywidgets shell: one `VBox` with three panels
  (setup form, running progress, done/download) that are shown and hidden rather than
  swapped in and out of `children`, so the drop zone's front end is never torn down
  mid-upload.
- `content/dropzone.py` / `content/dropzone.js` — the three anywidgets (`DropZone`,
  `ZipDownload`, and the tester-report opt-in `ConsentCheckbox`, which confirms in a
  dialog before it ticks) sharing one ESM front end; the JS enumerates a dropped folder itself
  and streams each FITS file to the kernel over the widget comm in `CHUNK_BYTES`-sized
  (1 MiB) chunks, so images never touch the contents drive — only the `.star` outputs do.
- `content/ballet_sgemm.py` — the Ballet CNN loader (weights download/cache plus the
  sgemm-routed `SgemmBallet`), imported by the dashboard.
- `bandaid-src/`, `eloy-src/`, `aavso-public-utils-src/` — clones fetched by
  `pixi run build-dash` (bandaid pinned to commit `702c844`, the bandaid PR #211
  merge, which writes starlists to AAVSO starlist schema 1.0.0 and includes the Seestar core-pixel flag of PR #183 and its static list built as frames arrive; photutils >= 3.1.1; eloy pinned to the commit bandaid pins; the starlist schema package is the `schemas/starlist` subdirectory of AAVSO/public-utils at the tag `aavso-starlist-schema-v1.0.0rc1`, which bandaid pins too), installed into the kernel via the `pip:`
  section.
- `scripts/write_build_info.py` — the `build-info` pixi task (a dependency of
  `build-dash`): writes the gitignored `content/build_info.py` with the
  bandaid and browser-photom SHAs that the dashboard stamps into every `.star` and
  zip name (`-dirty` appended for a checkout with tracked changes).
- `docs/filesystem-access-notes.md` — record of the abandoned
  jupyterlab-filesystem-access approach to local file access.
- `docs/dashboard.md` — the photometry dashboard's architecture, wire protocol, and
  known limits.
- `docs/using-the-dashboard.md`: short user guide for the dashboard (the Pages URL,
  local build, the form, dropping frames, and keeping the tab visible).
- `docs/development.md`: this file (running the tests and the repo layout).
- `docs/speedup-plan-2026-08.md` — performance facts and the next optimization plan for
  in-browser photometry (per-stage profile, the original plane-fit design, since
  retired here in favour of bandaid's own position policy); newer than `PROGRESS.md`'s
  performance sections and referenced from them.
- `pytest.ini` — points `pytest` at `tests/` and puts `content/` on `pythonpath`, since
  the kernel imports these modules by sitting in the same directory rather than as an
  installed package; the starlist schema clone's `src` is on it too.
- `tests/` — host-side tests (`pixi run test`), covering
  `content/photom_dashboard.py`'s metadata validation, chunk assembly, run-state
  bookkeeping, zip building, the provenance stamp in output names (and its
  generator script), and the full message-handler flow including the
  `hidden_episode` message (all against a fake widget and an injected
  `process_frame` callable).
- `tests/test_tab_visibility.py`, `tests/test_dashboard_view.py` — the
  tab-visibility warnings' kernel side: the banner/notice text builders, and the
  `DashboardView` built headlessly (needs ipywidgets and anywidget, both in the
  default pixi env) with messages injected through the drop zone's comm handler.
- `tests/js/dropzone.test.mjs` — tests (`pixi run test-js`, Node's built-in test
  runner, no npm dependencies) for `content/dropzone.js`'s FITS-name filtering,
  folder-entry collection, chunk slicing, the drop-validation rules
  (`validateFound`: flat-folder-only, empty-file filtering), and the
  tab-visibility helpers (hidden-episode timing, tab title, the dialog's
  "Don't show this again" storage).
- `pixi.toml` — host-side tooling (the test runners, jupyterlite-xeus for the kernel
  build); also the `dash` feature environment (`voici`, pinned `anywidget`) used by `pixi run build-dash`.
- `PLAN.md` — the original three-step plan (trim the WASM env, local file access,
  astroquery) this repo started from; historical, kept as written, superseded in part
  per its own header note. The JupyterLite lab site, astrowidgets and the local helper
  it describes have since been removed.
- `PROGRESS.md` — dated log of what's been built and browser-verified, in the order it
  happened; the primary record of what's done vs. still open.

