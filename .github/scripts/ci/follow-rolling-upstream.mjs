// Points the rolling release profile at the upstream commit the nightly merge brought in.
// Usage: node follow-rolling-upstream.mjs --upstream-ref <ref> [--commit]
import { execFileSync } from "node:child_process";
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { validateReleaseProfiles } from "./release-profiles.mjs";

const SCRIPT_PATH = fileURLToPath(import.meta.url);
const PROFILES_PATH = path.join(path.dirname(SCRIPT_PATH), "release-profiles.json");
export const ROLLING_REF = "refs/heads/windows-parity/rolling-upstream";

export class RollingProfileError extends Error {}

/**
 * Returns the profiles with the rolling target set to `upstreamSha` and its contract baseline
 * set to the fork side of the merge that brought it in, or null when they already match.
 * `mergeParents` lists first-parent merges, newest first, as [merge, firstParent, secondParent].
 */
export function followUpstreamMerge(profiles, mergeParents, upstreamSha) {
  validateReleaseProfiles(profiles);
  const index = profiles.profiles.findIndex((profile) => profile.ref === ROLLING_REF);
  if (index === -1) {
    throw new RollingProfileError(`No release profile has ref ${ROLLING_REF}.`);
  }
  const merge = mergeParents.find(([, , secondParent]) => secondParent === upstreamSha);
  if (!merge) {
    throw new RollingProfileError(
      "The upstream commit is not the merged parent of a first-parent merge on HEAD.",
    );
  }
  const current = profiles.profiles[index];
  const updated = { ...current, targetStableSHA: upstreamSha, baselineSHA: merge[1] };
  if (
    current.targetStableSHA === updated.targetStableSHA &&
    current.baselineSHA === updated.baselineSHA
  ) {
    return null;
  }
  const result = {
    ...profiles,
    profiles: profiles.profiles.map((profile, position) =>
      position === index ? updated : profile,
    ),
  };
  return validateReleaseProfiles(result);
}

function git(args) {
  return execFileSync("git", args, { encoding: "utf8" }).trim();
}

function firstParentMerges() {
  return git(["rev-list", "--first-parent", "--merges", "--parents", "HEAD"])
    .split("\n")
    .map((line) => line.split(" "))
    .filter((parents) => parents.length === 3);
}

export function main(argv) {
  const commit = argv.includes("--commit");
  const rest = argv.filter((argument) => argument !== "--commit");
  if (rest.length !== 2 || rest[0] !== "--upstream-ref" || rest[1].startsWith("-")) {
    throw new RollingProfileError(
      "Usage: node follow-rolling-upstream.mjs --upstream-ref <ref> [--commit]",
    );
  }
  const upstreamSha = git(["rev-parse", "--verify", `${rest[1]}^{commit}`]);
  const profiles = JSON.parse(readFileSync(PROFILES_PATH, "utf8"));
  const updated = followUpstreamMerge(profiles, firstParentMerges(), upstreamSha);
  if (updated === null) {
    console.log(`The rolling profile already follows upstream ${upstreamSha}.`);
    return;
  }
  writeFileSync(PROFILES_PATH, `${JSON.stringify(updated, null, 2)}\n`, "utf8");
  console.log(`The rolling profile now follows upstream ${upstreamSha}.`);
  if (commit) {
    git([
      "commit",
      "--signoff",
      "--message",
      `ci: rolling profile follows upstream ${upstreamSha.slice(0, 10)}`,
      "--",
      PROFILES_PATH,
    ]);
  }
}

if (process.argv[1] && path.resolve(process.argv[1]) === path.resolve(SCRIPT_PATH)) {
  try {
    main(process.argv.slice(2));
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    process.exitCode = 1;
  }
}
