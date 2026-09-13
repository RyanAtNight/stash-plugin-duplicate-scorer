import { cp, mkdir, readdir, readFile, rm, stat, writeFile } from "node:fs/promises";
import { spawnSync } from "node:child_process";
import { homedir } from "node:os";
import { fileURLToPath } from "node:url";
import path from "node:path";

const PLUGIN_ID = "DuplicateScorer";
const RUNTIME_FILES = [
  "DuplicateScorer.yml",
  "duplicate_scorer.py",
  "DuplicateScorer.js",
  "DuplicateScorer.css",
];

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const configDir = process.env.STASH_CONFIG_DIR || path.join(homedir(), "stash-config");
const pluginDir = path.join(configDir, "plugins", PLUGIN_ID);
const legacyPluginDir = path.join(configDir, "plugins", "local", PLUGIN_ID);
const stashURL = (process.env.STASH_URL || "http://localhost:9999").replace(/\/$/, "");

const config = await readFile(path.join(configDir, "config.yml"), "utf8");
const apiKey = config.match(/^api_key:\s*(.+)$/m)?.[1]?.trim();
if (!apiKey) throw new Error(`No api_key found in ${path.join(configDir, "config.yml")}`);

for (const name of RUNTIME_FILES) {
  try {
    await stat(path.join(repoRoot, name));
  } catch {
    throw new Error(`Missing runtime file in repo: ${name}`);
  }
}

async function graphql(query, variables) {
  const response = await fetch(`${stashURL}/graphql`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ApiKey: apiKey },
    body: JSON.stringify({ query, variables }),
  });
  if (!response.ok) {
    throw new Error(`Stash GraphQL HTTP ${response.status}`);
  }
  const payload = await response.json();
  if (payload.errors?.length) {
    throw new Error(`Stash GraphQL errors: ${JSON.stringify(payload.errors)}`);
  }
  return payload.data;
}

// Preserve generated dry-run results if present in either install location.
let preservedResults = null;
for (const candidate of [pluginDir, legacyPluginDir]) {
  try {
    preservedResults = await readFile(path.join(candidate, "assets", "results.json"), "utf8");
    break;
  } catch {
    // keep looking
  }
}

await mkdir(pluginDir, { recursive: true });
await Promise.all(
  RUNTIME_FILES.map((name) => cp(path.join(repoRoot, name), path.join(pluginDir, name), { force: true }))
);

const assetsDir = path.join(pluginDir, "assets");
await mkdir(assetsDir, { recursive: true });
if (preservedResults != null) {
  await writeFile(path.join(assetsDir, "results.json"), preservedResults);
}

// Runtime-only install: no package-manager manifest.
try {
  await rm(path.join(pluginDir, "manifest"), { force: true });
} catch {
  // ignore
}

// Drop the old package-managed install path so Stash does not load two copies.
if (path.resolve(legacyPluginDir) !== path.resolve(pluginDir)) {
  await rm(legacyPluginDir, { recursive: true, force: true });
}

const deployed = (await readdir(pluginDir)).sort();
console.log(`Deployed runtime-only ${PLUGIN_ID} to ${pluginDir}`);
console.log(`Files: ${deployed.join(", ")}`);

const reload = await graphql("mutation { reloadPlugins }");
if (reload?.reloadPlugins !== true) {
  throw new Error(`Stash did not confirm plugin reload: ${JSON.stringify(reload)}`);
}
console.log("Stash plugin reload succeeded.");

const plugins = await graphql("query { plugins { id name enabled } }");
const match = (plugins?.plugins || []).find((p) => p.id === PLUGIN_ID);
if (!match) {
  throw new Error(`${PLUGIN_ID} was not present after reloadPlugins.`);
}
console.log(`Loaded: id=${match.id} enabled=${match.enabled}`);

// Best-effort: keep the plugin enabled if Stash left it disabled after path move.
if (match.enabled === false) {
  await graphql(`mutation { setPluginsEnabled(enabledMap: { ${PLUGIN_ID}: true }) }`);
  console.log("Re-enabled plugin after deploy.");
}

const notifier = path.join(repoRoot, "scripts", "notify-deploy.ps1");
const notification = spawnSync(
  "powershell.exe",
  [
    "-NoProfile",
    "-NonInteractive",
    "-ExecutionPolicy",
    "Bypass",
    "-File",
    notifier,
    "-Title",
    "Stash plugin deployed",
    "-Message",
    "DuplicateScorer was copied runtime-only and reloaded successfully.",
  ],
  { encoding: "utf8", windowsHide: true }
);
if (notification.status !== 0) {
  throw new Error(
    `Deployment succeeded, but notification failed: ${(notification.stderr || notification.stdout).trim()}`
  );
}
process.stdout.write(notification.stdout);
