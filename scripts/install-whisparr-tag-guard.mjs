import { readFile, writeFile, copyFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

// Patch only the known hook entry point; preserve all other local customizations.
const configDir = process.env.STASH_CONFIG_DIR || path.join(process.env.USERPROFILE, "stash-config");
const target = path.join(configDir, "plugins", "whisparrUpdate", "whisparrUpdate.py");
const snippet = await readFile(path.join(path.dirname(fileURLToPath(import.meta.url)), "whisparr-tag-guard.txt"), "utf8");
const source = await readFile(target, "utf8");
const normalized = source.replace(/\r\n/g, "\n");
if (normalized.includes(snippet.trimEnd())) {
  console.log("Whisparr tag-only guard already installed.");
} else {
  const anchor = '    hook = ARGS.get("hookContext") or {}\n';
  if (normalized.split(anchor).length !== 2 || normalized.includes("DuplicateScorer:tag-only")) {
    throw new Error("Whisparr hook source changed; review before applying the guard.");
  }
  const backup = target + "." + Date.now() + ".bak";
  await copyFile(target, backup);
  await writeFile(target, normalized.replace(anchor, anchor + snippet.trimEnd() + "\n"));
  console.log("Installed Whisparr tag-only guard. Backup: " + backup);
}
