# Developer notebooks

These are the developer notebooks in the JupyterLite site (`pixi run build` /
`pixi run serve`), not the photometry dashboard; for the dashboard see
[using-the-dashboard.md](using-the-dashboard.md).

A [JupyterLite](https://jupyterlite.readthedocs.io/) site with an
[xeus-python](https://github.com/jupyterlite/xeus) (WebAssembly) kernel that has
[astrowidgets](https://github.com/astropy/astrowidgets) installed from the tip of `main`,
for experimenting with image-display-widget notebooks entirely in the browser.

## Usage

```sh
pixi run build   # clone/update astrowidgets, solve the WASM env, build the site into dist/
pixi run serve   # serve dist/ at http://localhost:8000
```

Then open <http://localhost:8000>, open `demo.ipynb`, and run it.

## Local images (any browser)

The **local helper** serves a directory of FITS files over localhost HTTP so
notebooks can list and open them in any browser — no File System Access API, no
extension, no per-session permission grants. Run it in a second terminal:

```sh
pixi run helper ~/Downloads/ey_uma   # image server + CORS proxy on http://localhost:8001
```

then in a notebook (see `local_images.ipynb` for the full flow):

```py
import helper
helper.list_images()
hdul = helper.open_fits("ey-uma-S001-R001-C001-rp.fit")
```

Only requests from the site origin (`http://localhost:8000` by default; see
`--allow-origin`) are served, so other websites can't read your files while the
helper runs. An earlier approach using the `jupyterlab-filesystem-access`
extension was removed; see `docs/filesystem-access-notes.md` for what was
learned.

## Local images by drag-and-drop (no helper)

An alternative to the helper that needs **no background service**: drop files
straight into the file browser and let a running notebook process and delete
them as they arrive, so browser storage only ever holds a file or two.

1. `pixi run build` + `pixi run serve` (the helper is *not* needed).
2. Open `watch_uploads.ipynb` and run all cells; the last cell polls the
   `incoming/` folder once a second.
3. In the file browser, open `incoming/` and drag a **folder** of FITS files
   into it. Files inside a dropped folder upload sequentially, which keeps
   storage bounded; loose files dropped together would upload in parallel, so
   one notebook cell installs a page-level guard (JS run on the main thread)
   that rejects loose-file drops on the file browser with a warning.
4. Each image prints one line (filename + header cards) and then disappears
   from the file browser. Stop the loop by creating a file named `STOP` in
   `incoming/`, or let the idle timeout expire.

Unlike the helper this works on a static deployment (GitHub Pages etc.), at
the cost of copying each image through browser storage once.

## Real photometry on dropped folders

`watch_photometry.ipynb` is the drag-and-drop loop above with the simulated
processing step replaced by the actual
[bandaid](https://github.com/mwcraig/bandaid) pipeline (pinned to commit `702c844`,
the bandaid PR #211 merge; photutils >= 3.1.1; its numpy-only Ballet
centroider needs no jax): the first uploaded frame
that yields an FWHM drives batch prep (source detection, Gaia-DR3-via-VizieR query, contamination
flagging), then every frame is plate-solved, photometered, written to a
per-frame `.star` file in `results/`, and deleted from `incoming/`. A final
cell plots the light curve of a target star from the accumulated results.
Before the processor is built, `USER_META` goes through the dashboard
form's check (`validate_metadata`), so an observer code or site elevation
the starlist schema refuses stops that cell instead of skipping every
frame after photometering it.

The ~39 MB Ballet CNN weights are downloaded from HuggingFace on first run and
cached in browser storage (IndexedDB), so later sessions skip the download.
All the network calls (VizieR or, as a last resort, GAVO for Gaia;
HuggingFace for the weights) are CORS-clean — no helper or proxy
is needed. Note `results/` also lives in browser storage; delete it from the
file browser when done to reclaim space.

Two operational rules matter for timing here (measurements in
`docs/speedup-plan-2026-08.md`): keep the browser tab in its own **visible**
window — a backgrounded tab is throttled by Chrome and runs about 7x slower,
because all contents-drive I/O is brokered on the (throttled) main thread —
and keep the dropped folder **closed** in the file browser, which is 6.5 vs
3.4 s/frame: an open listing makes JupyterLab re-poll the drive on every
tick. The photometry dashboard ([using-the-dashboard.md](using-the-dashboard.md))
removes the second rule; the visible-window rule still applies there too, but
the dashboard now warns about it itself (see
[using-the-dashboard.md](using-the-dashboard.md)).

## astroquery (through the same helper)

astroquery is installed in the kernel, but astronomy services (SIMBAD, VizieR, Gaia,
MAST, ...) don't send CORS headers, so the browser blocks direct responses. The
helper proxies them at `/proxy/<full-url>`:

```py
import helper
helper.use_proxy()   # routes SIMBAD + VizieR through the proxy

from astroquery.simbad import Simbad
Simbad.query_object("M31")
```

**Caveat:** the helper only exists locally. A static deployment (GitHub Pages etc.)
would need a hosted CORS proxy instead.

## Notes

- Only the **bqplot** backend of astrowidgets works in the browser. The ginga backend needs
  `aggdraw`, a compiled C extension with no emscripten-forge build.
