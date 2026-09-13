# DuplicateScorer

Stash plugin that finds duplicate scenes, scores them with weighted quality factors, tags losers, and can merge metadata/history into the winner before delete.

## License

Copyright (C) 2026 RyanAtNight. Licensed under the GNU Affero General Public License version 3. See [COPYING](COPYING) for the full terms.

## Development layout

Clone or fork this repository into any directory. The checkout is the development source of truth; run the commands below from its root.

The runtime-only install (no package-manager `manifest`) is separate from the checkout, under the configured Stash directory:

```text
plugins/DuplicateScorer/
├── DuplicateScorer.yml
├── duplicate_scorer.py
├── DuplicateScorer.js
├── DuplicateScorer.css
└── assets/                 # created on deploy; results.json written by tasks
```

Copy only runtime files into the target Stash plugins directory, then reload plugins. Keep repository file references relative so the checkout remains portable.

## Commands

```bash
npm test
npm run check
npm run deploy:local
# or
./deploy.sh
```

`deploy:local`:

1. Copies the four runtime plugin files into `plugins/DuplicateScorer` under the configured Stash directory
2. Ensures `assets/` exists and preserves any existing `results.json`
3. Removes a leftover package-managed copy under `plugins/local/DuplicateScorer` if present
4. Calls Stash `reloadPlugins`
5. Confirms the plugin is loaded (re-enables if needed)
6. Shows a Windows toast on success

Set `STASH_CONFIG_DIR` to your Stash configuration directory and `STASH_URL` to your Stash server URL before deploying. The script reads `api_key` from `config.yml` in that directory. If unset, these options default to a `stash-config` directory under the current user home and `http://localhost:9999`; override them to match your installation.

Development checks require Node.js/npm and Python available as `python`. The `deploy.sh` wrapper requires Bash. The deploy script currently invokes `powershell.exe` for its Windows toast and reports a notification failure when it is unavailable, even if deployment succeeded. On other platforms, copy the four runtime files listed above into the target plugin directory, create `assets/` if needed, and reload plugins through Stash. A running Stash instance is only needed for deployment and runtime verification.

## Reviewing duplicates

Open **DuplicateScorer** from the main navigation, or **View Results** beside its tasks.
Dry Run and both Scan buttons track the task through completion and load its new report automatically. If the
connection fails, use **Check task again** to resume checking without starting another scan.
Returning to the page also resumes a task started there in the same browser tab.
Scans reserve the last part of progress for applying tags and saving the report.
Scene-update hooks in other plugins can make tagging take several minutes.
If your Stash installation uses the Whisparr Update plugin, run `node scripts/install-whisparr-tag-guard.mjs`
to install the targeted tag-only guard. It backs up the existing script and skips
Whisparr network requests only for marked DuplicateScorer tag changes. Normal
scene edits and merges still run the hook. Reapply after updating Whisparr Update;
the installer refuses unfamiliar hook layouts rather than overwriting them.
Choose phash or metadata matching beside **Dry Run**. The report labels which method
was used; **Dry Run Report (metadata)** is also available in Stash's task list.

Hover or focus a group title link to see the first organized scene's cover from that group.
The link still opens the winning scene. Groups with no organized cover show a placeholder.
Cover images use the current Stash host so the browser's login works even when the
backend generated its image URL using a different hostname.

Metadata matching splits each title/date set into non-overlapping duration groups:
the longest and shortest video must differ by no more than the configured threshold.
Missing or invalid durations are excluded. During merging, the winner's metadata is
read again before each merge so additions from earlier duplicates are preserved.
Each real scan saves its matching method, settings, and chosen keep/delete pairs in
`assets/scan_plan.json`. Merge & Delete rechecks those pairs with the saved matching
method and keeps the saved winner. It skips a pair if that winner is missing, tagged
for deletion, or no longer matches. Previews never overwrite the saved merge plan.
After upgrading from a version without saved plans, run a real scan before merging.

Each real scan replaces the `DupScorer:Delete` tag set with that scan's current losers.
That includes removing obsolete tags from newly selected winners, skipped groups, and
scenes no longer matched. Switching scan methods also replaces the previous method's choices.
Dry Run never changes tags; its report lists obsolete tags that a real scan would remove.
A scan with no duplicates writes an empty report; a real scan also clears the old tag set.

Run `npm test` for the Python and dependency-free Node tests. Run one UI test with
`node --test --test-name-pattern="finished job" test_duplicate_scorer_ui.cjs`.

## Manual verification

1. `npm run deploy:local`
2. In Stash: Settings → Tasks → run **Dry Run Report**
3. Open the plugin UI page and confirm results load
4. Prefer dry-run before any merge/delete task
