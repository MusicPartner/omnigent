import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {
  followUpstreamMerge,
  ROLLING_REF,
  RollingProfileError,
} from "./follow-rolling-upstream.mjs";

const SCRIPT_DIRECTORY = path.dirname(fileURLToPath(import.meta.url));
const profiles = JSON.parse(
  readFileSync(path.join(SCRIPT_DIRECTORY, "release-profiles.json"), "utf8"),
);
const MERGE = "1".repeat(40);
const FORK_SIDE = "2".repeat(40);
const UPSTREAM = "3".repeat(40);
const OLDER_MERGE = ["4".repeat(40), "5".repeat(40), "6".repeat(40)];

function rollingProfile(data) {
  return data.profiles.find((profile) => profile.ref === ROLLING_REF);
}

test("the rolling profile follows the merged upstream commit and only that profile changes", () => {
  const updated = followUpstreamMerge(
    profiles,
    [[MERGE, FORK_SIDE, UPSTREAM], OLDER_MERGE],
    UPSTREAM,
  );
  assert.deepEqual(rollingProfile(updated), {
    ...rollingProfile(profiles),
    targetStableSHA: UPSTREAM,
    baselineSHA: FORK_SIDE,
  });
  assert.deepEqual(
    updated.profiles.filter((profile) => profile.ref !== ROLLING_REF),
    profiles.profiles.filter((profile) => profile.ref !== ROLLING_REF),
  );
  assert.equal(followUpstreamMerge(updated, [[MERGE, FORK_SIDE, UPSTREAM]], UPSTREAM), null);
});

test("an upstream commit that no first-parent merge brought in is rejected", () => {
  assert.throws(
    () => followUpstreamMerge(profiles, [OLDER_MERGE, [MERGE, UPSTREAM, FORK_SIDE]], UPSTREAM),
    RollingProfileError,
  );
  const withoutRolling = {
    ...profiles,
    profiles: profiles.profiles.filter((profile) => profile.ref !== ROLLING_REF),
  };
  assert.throws(
    () => followUpstreamMerge(withoutRolling, [[MERGE, FORK_SIDE, UPSTREAM]], UPSTREAM),
    /No release profile has ref/,
  );
});

test("the nightly command records and commits the merge it just made, once", (context) => {
  const repository = mkdtempSync(path.join(os.tmpdir(), "rolling-profile-"));
  context.after(() => rmSync(repository, { recursive: true, force: true }));
  const emptyConfig = path.join(repository, "..", `${path.basename(repository)}.gitconfig`);
  writeFileSync(emptyConfig, "");
  context.after(() => rmSync(emptyConfig, { force: true }));
  const environment = {
    ...process.env,
    GIT_CONFIG_GLOBAL: emptyConfig,
    GIT_CONFIG_NOSYSTEM: "1",
    GIT_AUTHOR_NAME: "Example",
    GIT_AUTHOR_EMAIL: "example@example.com",
    GIT_COMMITTER_NAME: "Example",
    GIT_COMMITTER_EMAIL: "example@example.com",
  };
  const run = (command, args) =>
    execFileSync(command, args, { cwd: repository, env: environment, encoding: "utf8" }).trim();
  const ciDirectory = path.join(repository, ".github", "scripts", "ci");
  mkdirSync(ciDirectory, { recursive: true });
  for (const filename of [
    "follow-rolling-upstream.mjs",
    "release-profiles.mjs",
    "release-profiles.json",
  ]) {
    copyFileSync(path.join(SCRIPT_DIRECTORY, filename), path.join(ciDirectory, filename));
  }
  run("git", ["init", "--quiet", "--initial-branch", "rolling"]);
  run("git", ["add", "."]);
  run("git", ["commit", "--quiet", "--message", "base"]);
  run("git", ["switch", "--quiet", "--create", "upstream"]);
  run("git", ["commit", "--quiet", "--allow-empty", "--message", "upstream change"]);
  const upstream = run("git", ["rev-parse", "HEAD"]);
  run("git", ["switch", "--quiet", "rolling"]);
  run("git", ["commit", "--quiet", "--allow-empty", "--message", "fork change"]);
  const forkSide = run("git", ["rev-parse", "HEAD"]);
  run("git", ["merge", "--quiet", "--no-ff", "--message", "Merge upstream", "upstream"]);

  const command = [".github/scripts/ci/follow-rolling-upstream.mjs", "--upstream-ref", "upstream", "--commit"];
  run("node", command);
  const recorded = rollingProfile(
    JSON.parse(readFileSync(path.join(ciDirectory, "release-profiles.json"), "utf8")),
  );
  assert.equal(recorded.targetStableSHA, upstream);
  assert.equal(recorded.baselineSHA, forkSide);
  assert.equal(
    run("git", ["log", "-1", "--format=%s"]),
    `ci: rolling profile follows upstream ${upstream.slice(0, 10)}`,
  );
  assert.match(run("git", ["log", "-1", "--format=%b"]), /^Signed-off-by: Example/m);
  assert.equal(run("git", ["status", "--porcelain"]), "");

  const head = run("git", ["rev-parse", "HEAD"]);
  assert.match(run("node", command), /already follows/);
  assert.equal(run("git", ["rev-parse", "HEAD"]), head);
});
