// Tests for the auth token data directory in src/omnigent_cli.js (the
// OMNIGENT_DATA_DIR override, token expiry and the destination-blind env token),
// run with `node --test`.

const { describe, it, mock, afterEach } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const os = require("os");
const path = require("path");

const {
  daemonRegistryDir,
  probeServerAuth,
  serverAuthed,
  bearerTokenFor,
} = require("../src/omnigent_cli");

describe("auth token data directory", () => {
  const previousDataDir = process.env.OMNIGENT_DATA_DIR;
  const previousRemoteToken = process.env.OMNIGENT_REMOTE_AUTH_TOKEN;
  const serverUrl = "https://auth.example.test";

  afterEach(() => {
    mock.restoreAll();
    if (previousDataDir === undefined) delete process.env.OMNIGENT_DATA_DIR;
    else process.env.OMNIGENT_DATA_DIR = previousDataDir;
    if (previousRemoteToken === undefined) delete process.env.OMNIGENT_REMOTE_AUTH_TOKEN;
    else process.env.OMNIGENT_REMOTE_AUTH_TOKEN = previousRemoteToken;
  });

  function mockTokenFiles(files, reads) {
    mock.method(fs, "readFileSync", (filename) => {
      const file = String(filename);
      reads.push(file);
      if (files.has(file)) return JSON.stringify(files.get(file));
      throw new Error(`unexpected token-file read: ${file}`);
    });
  }

  it("uses the data-dir override instead of conflicting legacy-home credentials", () => {
    const home = path.join(os.tmpdir(), "omnigent-auth-home");
    const dataDir = path.join(os.tmpdir(), "omnigent-auth-data");
    mock.method(os, "homedir", () => home);
    process.env.OMNIGENT_DATA_DIR = dataDir;
    const dataPath = path.join(dataDir, "auth_tokens.json");
    const legacyPath = path.join(home, ".omnigent", "auth_tokens.json");
    const reads = [];
    mockTokenFiles(
      new Map([
        [dataPath, { [serverUrl]: { token: "data-token", expires_at: Date.now() / 1000 + 3600 } }],
        [
          legacyPath,
          { [serverUrl]: { token: "legacy-token", expires_at: Date.now() / 1000 + 3600 } },
        ],
      ]),
      reads,
    );

    assert.equal(serverAuthed(serverUrl), true);
    assert.equal(bearerTokenFor(serverUrl), "data-token");
    assert.deepEqual(reads, [dataPath, dataPath]);
    assert.equal(daemonRegistryDir(), path.join(home, ".omnigent", "daemons"));
  });

  it("does not fall back to a legacy token when the override file is missing", () => {
    const home = path.join(os.tmpdir(), "omnigent-auth-home");
    const dataPath = path.join(os.tmpdir(), "omnigent-empty-data", "auth_tokens.json");
    const legacyPath = path.join(home, ".omnigent", "auth_tokens.json");
    mock.method(os, "homedir", () => home);
    process.env.OMNIGENT_DATA_DIR = path.dirname(dataPath);
    const reads = [];
    mockTokenFiles(new Map([[legacyPath, { [serverUrl]: { token: "legacy-token" } }]]), reads);

    assert.equal(serverAuthed(serverUrl), false);
    assert.equal(bearerTokenFor(serverUrl), null);
    assert.deepEqual(reads, [dataPath, dataPath]);
  });

  it("uses the home token file without an override and preserves expiry and pointer rules", () => {
    const home = path.join(os.tmpdir(), "omnigent-auth-home");
    mock.method(os, "homedir", () => home);
    delete process.env.OMNIGENT_DATA_DIR;
    const tokenPath = path.join(home, ".omnigent", "auth_tokens.json");
    mockTokenFiles(
      new Map([
        [
          tokenPath,
          {
            [serverUrl]: { token: "home-token", expires_at: Date.now() / 1000 + 3600 },
            "https://expired.example.test": { token: "expired", expires_at: 1 },
            "https://db.example.test": {
              auth_type: "databricks",
              workspace_host: "https://workspace.example.test",
            },
          },
        ],
      ]),
      [],
    );

    assert.equal(serverAuthed(serverUrl), true);
    assert.equal(bearerTokenFor(serverUrl), "home-token");
    assert.equal(serverAuthed("https://expired.example.test"), false);
    assert.equal(bearerTokenFor("https://expired.example.test"), null);
    assert.equal(serverAuthed("https://db.example.test"), true);
    assert.equal(bearerTokenFor("https://db.example.test"), null);
  });

  it("keeps existing tilde and relative override path semantics", () => {
    const home = path.join(os.tmpdir(), "omnigent-auth-home");
    mock.method(os, "homedir", () => home);
    const reads = [];
    mockTokenFiles(
      new Map([
        [
          path.resolve(path.join(home, "~/.cache/tokens".slice(1)), "auth_tokens.json"),
          { [serverUrl]: { token: "tilde" } },
        ],
        [
          path.resolve("relative-auth-data", "auth_tokens.json"),
          { [serverUrl]: { token: "relative" } },
        ],
      ]),
      reads,
    );

    process.env.OMNIGENT_DATA_DIR = "~/.cache/tokens";
    assert.equal(bearerTokenFor(serverUrl), "tilde");
    process.env.OMNIGENT_DATA_DIR = "relative-auth-data";
    assert.equal(bearerTokenFor(serverUrl), "relative");
    assert.deepEqual(reads, [
      path.resolve(path.join(home, "~/.cache/tokens".slice(1)), "auth_tokens.json"),
      path.resolve("relative-auth-data", "auth_tokens.json"),
    ]);
  });

  it("does not use the destination-blind environment token", async () => {
    const home = path.join(os.tmpdir(), "omnigent-auth-home");
    mock.method(os, "homedir", () => home);
    delete process.env.OMNIGENT_DATA_DIR;
    process.env.OMNIGENT_REMOTE_AUTH_TOKEN = "synthetic-env-token";
    mockTokenFiles(new Map([[path.join(home, ".omnigent", "auth_tokens.json"), {}]]), []);
    let headers;
    mock.method(globalThis, "fetch", async (_target, init) => {
      headers = init.headers;
      return { status: 401 };
    });

    assert.equal(serverAuthed(serverUrl), false);
    assert.equal(bearerTokenFor(serverUrl), null);
    assert.deepEqual(await probeServerAuth(serverUrl), { authed: false, reachable: true });
    assert.equal(headers.Authorization, undefined);
  });
});
