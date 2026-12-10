# DuplicateScorer — Stash Plugin

## What This Is

A Stash plugin that finds duplicate scenes, scores them with a weighted multi-factor system, and automatically keeps the best copy while merging metadata (tags, performers, play/o history) from inferior copies into the winner before deleting them.

## Project Structure

```text
DuplicateScorer.yml      -- Stash plugin manifest (tasks, settings)
duplicate_scorer.py      -- All plugin logic (single file)
DuplicateScorer.js       -- Plugin UI page
DuplicateScorer.css      -- UI styling
scripts/deploy-local.mjs -- Runtime-only deploy into the configured Stash plugins directory
deploy.sh                -- Thin wrapper around npm run deploy:local
test_duplicate_scorer.py -- unittest helpers for scoring
```

**Important:** The yml filename determines the plugin ID. `DuplicateScorer.yml` → plugin ID `DuplicateScorer`.

## Source vs runtime

- **Dev source of truth:** this repository checkout, in any directory.
- **Runtime-only install:** `plugins/DuplicateScorer` under the configured Stash directory, separate from the checkout.
- No package-manager `manifest` on the runtime install.
- Use repository-relative file references rather than machine-specific absolute paths.
- See [README.md](README.md#commands) for environment configuration and deployment requirements.

## Installation / Deployment

```bash
npm run deploy:local
# or
./deploy.sh
```

The deploy script:

1. Copies `DuplicateScorer.yml`, `duplicate_scorer.py`, `DuplicateScorer.js`, `DuplicateScorer.css` into `plugins/DuplicateScorer` under the configured Stash directory
2. Ensures `assets/` exists and preserves any existing `results.json`
3. Removes leftover `plugins/local/DuplicateScorer` if present
4. Calls `reloadPlugins`
5. Confirms the plugin loaded (re-enables if needed)
6. Emits a Windows toast on success

**After runtime code changes:** Re-run `npm run deploy:local` when a configured Stash test environment is available; otherwise report runtime verification as unavailable.

## How It Works

1. **Scan** — finds duplicate groups (via phash or metadata matching), scores each scene, tags losers with `DupScorer:Delete`
2. **Review** — user filters scenes by `DupScorer:Delete` tag in Stash UI to review
3. **Merge & Delete** — merges all metadata/history from losers into winners, then deletes losers via `sceneMerge`

## Scoring

Weighted factors (configurable in plugin settings):
- Bitrate per Megapixel at 30 FPS (default 60) — quality per pixel normalized to a 30 FPS baseline
- Codec rank (default 10) — AV1 > HEVC > VP9 > H.264, but only as a modest tiebreaker versus measured bitrate density, with extra HEVC credit at higher resolutions
- Resolution bonus (default 45) — group-aware 4K uplift: none for 720p vs 1080p, strong for 2160p vs sub-1080p, and only a small bonus for 2160p vs 1080p
- Frame rate (default 26) — strong group-aware 60 fps vs 30 fps bonus, with normal higher-fps preference otherwise
- Duration (default 5)

Each factor is ratio-normalized within the duplicate group (`value / max`), multiplied by weight, and summed to produce a 0-100 score. Highest score wins.

## Plugin Architecture

- **Interface:** raw (JSON via stdin/stdout)
- **Backend:** Python, uses `stashapi` library (bundled with Stash community plugins)
- **API:** Stash GraphQL (findDuplicateScenes, sceneMerge, sceneUpdate, etc.)
- **UI:** PluginApi page at `/duplicate-scorer` (old `/plugin/DuplicateScorer` redirects) reading `assets/results.json`
- **Installed to:** `plugins/DuplicateScorer` under the configured Stash directory.

## Key API Patterns

```python
# Read stdin, init StashInterface
json_input = json.loads(sys.stdin.read())
stash = StashInterface(json_input["server_connection"])
mode = json_input["args"].get("mode")

# Plugin settings
config = stash.find_plugin_config("DuplicateScorer")

# Find-or-create tag
tag = stash.find_tag("DupScorer:Delete", create=True)

# Raw GraphQL for sceneMerge with play/o history
stash.call_GQL(mutation, {"input": merge_input})
```
