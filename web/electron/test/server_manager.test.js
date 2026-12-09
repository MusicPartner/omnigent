// Tests for desktop-owned Windows host cleanup and the auth gate in
// src/server_manager.js (`ensureServerAuth`), run with `node --test`. Spawned
// processes are fakes; authentication covers loopback skip → /v1/me probe →
// (idempotent) login → error, then the login failure copy against fixture CLIs.
//
// `server_manager` captures the `omnigent_cli` module object once at require
// time, so mocking methods on that same shared object (via `mock.method`) is
// seen by the code under test.

const { describe, it, mock, before, after, afterEach } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const vm = require("node:vm");
const { setImmediate: setImmediatePromise } = require("node:timers/promises");

const cli = require("../src/omnigent_cli");
const { ensureServerAuth, runningWork, _hostChildren } = require("../src/server_manager");

const SERVER = "https://app.example.com";
const CLI_PATH = "/bin/omnigent";

function windowsManager({
  connected = false,
  autoConnect = true,
  failSpawn = false,
  serverStops = [],
  rejectStop = false,
} = {}) {
  const children = [];
  const requests = [];
  const spawnOptions = [];
  const serverStopCalls = [];
  const errors = [];
  const command = { executable: "uv.exe", prefixArgs: ["run", "omnigent"] };
  const managerCli = {
    cliCommandParts: cli.cliCommandParts,
    normalizeServerUrl: (value) => value.replace(/\/+$/, ""),
    getHostConnectionFast: async () => ({ connected }),
    localServerHealthy: async () => null,
    startLocalServer: async () => ({
      ok: true,
      url: "http://localhost:6767",
      port: 6767,
      pid: 9876,
    }),
    stopLocalServer: async (ownCommand) => {
      serverStopCalls.push(ownCommand);
      return serverStops.shift() || { ok: true };
    },
    stopHost: async () => {
      throw new Error("An owned host must not use target-based stop");
    },
  };
  const module = { exports: {} };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, "../src/server_manager.js"), "utf8"), {
    module,
    console: { error: (error) => errors.push(error) },
    process: { platform: "win32" },
    setTimeout,
    clearTimeout,
    require(name) {
      if (name === "./omnigent_cli") return managerCli;
      if (name === "./windows_host_shutdown") {
        return {
          stopOwnedHost(child, ownCommand, createdBeforeMs) {
            if (rejectStop) {
              requests.push({ child, command: ownCommand, createdBeforeMs });
              return Promise.reject(new Error("Windows host did not exit"));
            }
            if (!child || child.exitCode !== null || !child.pid) return Promise.resolve();
            let finish;
            const promise = new Promise((resolve) => {
              finish = () => {
                child.exitCode = 0;
                child.emit("exit", 0, null);
                resolve();
              };
            });
            requests.push({ child, command: ownCommand, createdBeforeMs, finish });
            return promise;
          },
        };
      }
      if (name === "child_process") {
        return {
          spawn(_executable, _args, options) {
            const child = Object.assign(new EventEmitter(), {
              pid: failSpawn ? undefined : 1234 + children.length,
              exitCode: null,
              killed: false,
              stdout: new EventEmitter(),
              stderr: new EventEmitter(),
              kill() {
                throw new Error("Windows shutdown must use the native helper");
              },
            });
            children.push(child);
            spawnOptions.push(options);
            queueMicrotask(() => {
              if (failSpawn) child.emit("error", new Error("ENOENT"));
              else if (autoConnect) child.stdout.emit("data", Buffer.from("✓ Connected"));
            });
            return child;
          },
        };
      }
      throw new Error(`Unexpected require: ${name}`);
    },
  });
  return {
    manager: module.exports,
    children,
    requests,
    spawnOptions,
    command,
    serverStopCalls,
    errors,
  };
}

describe("Windows desktop-owned host shutdown", () => {
  it("uses the exact spawned command and waits for native cleanup before returning", async () => {
    const fixture = windowsManager();
    await fixture.manager.ensureHostConnected(fixture.command, SERVER);
    assert.equal(fixture.spawnOptions[0].windowsHide, true);
    let completed = false;
    const shutdown = fixture.manager.shutdown(null).then(() => {
      completed = true;
    });
    assert.equal(fixture.requests.length, 1);
    assert.equal(fixture.requests[0].command, fixture.command);
    assert.ok(Number.isInteger(fixture.requests[0].createdBeforeMs));
    assert.equal(fixture.requests[0].child, fixture.children[0]);
    await Promise.resolve();
    assert.equal(completed, false);
    fixture.requests[0].finish();
    await shutdown;
    assert.equal(fixture.manager.ownsLiveHost(SERVER), false);
  });

  it("covers a spawned host before its connected marker and deduplicates overlapping cleanup", async () => {
    const fixture = windowsManager({ autoConnect: false });
    const connecting = fixture.manager.ensureHostConnected(fixture.command, SERVER);
    await new Promise(setImmediate);
    const shutdown = fixture.manager.shutdown(null);
    const secondShutdown = fixture.manager.shutdown(null);
    assert.equal(fixture.requests.length, 1);
    fixture.requests[0].finish();
    await Promise.all([shutdown, secondShutdown]);
    const result = await connecting;
    assert.equal(result.ok, false);
    assert.equal(fixture.requests.length, 1);
  });

  it("leaves a reused host alone at quit", async () => {
    const fixture = windowsManager({ connected: true });
    const result = await fixture.manager.ensureHostConnected(fixture.command, SERVER);
    assert.equal(result.ownedByDesktop, false);
    await fixture.manager.shutdown(null);
    assert.equal(fixture.children.length, 0);
    assert.equal(fixture.requests.length, 0);
  });

  it("settles spawn errors without requesting shutdown of an unknown PID", async () => {
    const fixture = windowsManager({ failSpawn: true });
    const result = await fixture.manager.ensureHostConnected(fixture.command, SERVER);
    assert.equal(result.ok, false);
    await fixture.manager.shutdown(null);
    assert.equal(fixture.requests.length, 0);
  });

  it("returns a failed connect result when cleanup of the failed host rejects", async () => {
    const fixture = windowsManager({ failSpawn: true, rejectStop: true });
    const result = await fixture.manager.ensureHostConnected(fixture.command, SERVER);
    assert.equal(result.ok, false);
    assert.match(result.error, /ENOENT.*did not exit/);
  });

  it("reports a failed server stop and retains ownership until a successful retry", async () => {
    const fixture = windowsManager({ serverStops: [{ ok: false }, { ok: true }] });
    await fixture.manager.startLocalServer(fixture.command);
    await assert.rejects(fixture.manager.shutdown(fixture.command), (error) => {
      assert.equal(error.message, "Desktop shutdown failed");
      assert.equal(error.errors[0].message, "Local server shutdown failed");
      return true;
    });
    assert.equal(fixture.errors.length, 1);
    assert.equal(fixture.serverStopCalls.length, 1);
    const retry = await fixture.manager.stopOwnedLocalServer(fixture.command);
    assert.equal(retry.ok, true);
    assert.equal(fixture.serverStopCalls.length, 2);
    assert.equal(fixture.serverStopCalls[1], fixture.command);
    const skipped = await fixture.manager.stopOwnedLocalServer(fixture.command);
    assert.equal(skipped.skipped, true);
    assert.equal(fixture.serverStopCalls.length, 2);
  });
});

describe("ensureServerAuth", () => {
  it("prepares managed-host credentials even when a legacy token passes the probe", async () => {
    mock.method(cli, "probeServerAuth", async () => ({ authed: true, reachable: true }));
    const login = mock.method(cli, "loginServer", async () => ({ ok: false, output: "SECRET" }));
    const command = { executable: "/bin/isaac", prefixArgs: ["omni"], displayName: "Custom label" };
    const result = await ensureServerAuth(command, "https://account.databricks.com/omnigent?o=123");
    assert.equal(result.authError, true);
    assert.equal(login.mock.callCount(), 1);
    assert.doesNotMatch(result.error, /SECRET/);
  });
  it("does not infer managed-host auth from a cosmetic label", async () => {
    mock.method(cli, "probeServerAuth", async () => ({ authed: true, reachable: true }));
    const login = mock.method(cli, "loginServer", async () => ({ ok: true }));
    const command = { executable: CLI_PATH, displayName: "isaac omni" };
    assert.deepEqual(await ensureServerAuth(command, SERVER), { ok: true });
    assert.equal(login.mock.callCount(), 0);
  });
  afterEach(() => {
    mock.restoreAll();
  });

  it("skips auth entirely for a loopback server (no probe, no login)", async () => {
    mock.method(cli, "isLoopbackServer", () => true);
    const probe = mock.method(cli, "probeServerAuth", async () => ({
      authed: false,
      reachable: true,
    }));
    const login = mock.method(cli, "loginServer", async () => ({ ok: false, output: "" }));

    const res = await ensureServerAuth(CLI_PATH, "http://localhost:6767");

    assert.deepEqual(res, { ok: true });
    assert.equal(probe.mock.callCount(), 0);
    assert.equal(login.mock.callCount(), 0);
  });

  it("skips login when the probe reports already authed", async () => {
    mock.method(cli, "isLoopbackServer", () => false);
    mock.method(cli, "probeServerAuth", async () => ({ authed: true, reachable: true }));
    const login = mock.method(cli, "loginServer", async () => ({ ok: false, output: "" }));
    const onLogin = mock.fn();

    const res = await ensureServerAuth(CLI_PATH, SERVER, { onLogin });

    assert.deepEqual(res, { ok: true });
    assert.equal(login.mock.callCount(), 0);
    assert.equal(onLogin.mock.callCount(), 0);
  });

  it("skips login (defers to the connect attempt) when the server is unreachable", async () => {
    mock.method(cli, "isLoopbackServer", () => false);
    mock.method(cli, "probeServerAuth", async () => ({ authed: false, reachable: false }));
    const login = mock.method(cli, "loginServer", async () => ({ ok: false, output: "" }));

    const res = await ensureServerAuth(CLI_PATH, SERVER);

    assert.deepEqual(res, { ok: true });
    assert.equal(login.mock.callCount(), 0);
  });

  it("runs login when not authed, and returns ok on success", async () => {
    mock.method(cli, "isLoopbackServer", () => false);
    mock.method(cli, "probeServerAuth", async () => ({ authed: false, reachable: true }));
    const login = mock.method(cli, "loginServer", async () => ({ ok: true, output: "Logged in." }));
    const onLogin = mock.fn();

    const res = await ensureServerAuth(CLI_PATH, SERVER, { onLogin });

    assert.deepEqual(res, { ok: true });
    assert.equal(login.mock.callCount(), 1);
    assert.equal(onLogin.mock.callCount(), 1);
    assert.deepEqual(login.mock.calls[0].arguments, [CLI_PATH, SERVER]);
  });

  it("passes an isaac omni descriptor through login and names it in the safe error", async () => {
    mock.method(cli, "isLoopbackServer", () => false);
    mock.method(cli, "probeServerAuth", async () => ({ authed: false, reachable: true }));
    const login = mock.method(cli, "loginServer", async () => ({ ok: false, output: "SECRET" }));
    const command = {
      executable: "/usr/local/bin/isaac",
      prefixArgs: ["omni"],
      displayName: "isaac omni",
    };

    const res = await ensureServerAuth(command, SERVER);

    assert.deepEqual(login.mock.calls[0].arguments, [command, SERVER]);
    assert.equal(res.authError, true);
    assert.match(res.error, /isaac omni login https:\/\/app\.example\.com/);
    assert.doesNotMatch(res.error, /SECRET/);
  });

  it("returns an authError with a generic message and does NOT surface raw login output", async () => {
    mock.method(cli, "isLoopbackServer", () => false);
    mock.method(cli, "probeServerAuth", async () => ({ authed: false, reachable: true }));
    // `omnigent login` stdout on the OIDC path can carry the login-ticket URL
    // (auth material); it must never reach the renderer via the error string.
    mock.method(cli, "loginServer", async () => ({
      ok: false,
      output: "Opening browser for login: https://app.example.com/auth/login?ticket=SECRET123",
    }));

    const res = await ensureServerAuth(CLI_PATH, SERVER);

    assert.equal(res.ok, false);
    assert.equal(res.authError, true);
    assert.equal(
      res.errorMessage,
      "Sign-in to https://app.example.com didn't complete. A browser window should have opened.",
    );
    assert.equal(
      res.errorAction,
      "Finish signing in and try again (or run `omnigent login https://app.example.com` in a terminal).",
    );
    assert.equal(res.error, `${res.errorMessage} ${res.errorAction}`);
    assert.doesNotMatch(res.error, /ticket=|SECRET123/);
    assert.match(res.error, /omnigent login https:\/\/app\.example\.com/);
  });

  it("uses the same generic message when login fails with no output", async () => {
    mock.method(cli, "isLoopbackServer", () => false);
    mock.method(cli, "probeServerAuth", async () => ({ authed: false, reachable: true }));
    mock.method(cli, "loginServer", async () => ({ ok: false, output: "" }));

    const res = await ensureServerAuth(CLI_PATH, SERVER);

    assert.equal(res.ok, false);
    assert.equal(res.authError, true);
    assert.match(res.error, /omnigent login https:\/\/app\.example\.com/);
  });

  for (const [name, probe] of [
    ["an authenticated server", { authed: true, reachable: true }],
    ["an unreachable server", { authed: false, reachable: false }],
    ["a server that needs sign-in", { authed: false, reachable: true }],
  ]) {
    it(`cancelled during the probe of ${name} neither succeeds nor starts a login`, async () => {
      mock.method(cli, "isLoopbackServer", () => false);
      let finishProbe;
      mock.method(
        cli,
        "probeServerAuth",
        () =>
          new Promise((resolve) => {
            finishProbe = () => resolve(probe);
          }),
      );
      const login = mock.method(cli, "loginServer", async () => ({ ok: true }));
      const onLogin = mock.fn();
      const controller = new AbortController();

      const pending = ensureServerAuth(CLI_PATH, SERVER, { onLogin, signal: controller.signal });
      controller.abort();
      finishProbe();

      assert.deepEqual(await pending, { ok: false, canceled: true });
      assert.equal(login.mock.callCount(), 0);
      assert.equal(onLogin.mock.callCount(), 0);
    });
  }

  it("is already cancelled on entry: nothing is probed", async () => {
    const probe = mock.method(cli, "probeServerAuth", async () => ({ authed: true }));
    const controller = new AbortController();
    controller.abort();
    assert.deepEqual(await ensureServerAuth(CLI_PATH, SERVER, { signal: controller.signal }), {
      ok: false,
      canceled: true,
    });
    assert.equal(probe.mock.callCount(), 0);
  });

  it("stops the login when its signal aborts, and reports a cancel rather than a failure", async () => {
    mock.method(cli, "isLoopbackServer", () => false);
    mock.method(cli, "probeServerAuth", async () => ({ authed: false, reachable: true }));
    const controller = new AbortController();
    const login = mock.method(cli, "loginServer", async (_cli, _url, options) => {
      await new Promise((resolve) => {
        options.signal.addEventListener("abort", resolve);
      });
      return { ok: false, output: "", failure: { kind: "timed-out" } };
    });

    const pending = ensureServerAuth(CLI_PATH, SERVER, { signal: controller.signal });
    await setImmediatePromise(); // let the login start before aborting it
    assert.equal(login.mock.callCount(), 1);
    controller.abort();

    assert.deepEqual(await pending, { ok: false, canceled: true });
    assert.equal(login.mock.calls[0].arguments[2].signal, controller.signal);
  });

  it("points an unclassified login failure at the terminal without claiming a browser opened", async () => {
    mock.method(cli, "isLoopbackServer", () => false);
    mock.method(cli, "probeServerAuth", async () => ({ authed: false, reachable: true }));
    mock.method(cli, "loginServer", async () => ({
      ok: false,
      output: "",
      failure: { kind: "failed" },
    }));

    const res = await ensureServerAuth(CLI_PATH, SERVER);

    assertLoginFailure(res, {
      errorMessage: "Sign-in to https://app.example.com didn't complete.",
      errorAction:
        "Run `omnigent login https://app.example.com` in a terminal to see the details, then try again.",
      failure: { kind: "failed" },
    });
  });
});

/** The full failure shape: legacy `error` is exactly the message and action joined. */
function assertLoginFailure(res, { errorMessage, errorAction, failure }) {
  assert.deepEqual(res, {
    ok: false,
    authError: true,
    error: `${errorMessage} ${errorAction}`,
    errorMessage,
    errorAction,
    failure,
  });
}

// The real login subprocess path (loginServer → runCli → execFile) against tiny
// fixture CLIs, so each process-level failure is observed rather than simulated.
describe("ensureServerAuth with a real login subprocess", () => {
  const SECRET_TICKET_URL = "https://example.test/auth/login?ticket=SECRET123";
  const FAKE_TOKEN = "example-token";
  const FIXTURE_SCRIPTS = {
    "succeeds.js": 'console.log("Logged in.");',
    "exits-3.js": "process.exit(3);",
    "prints-secrets.js": [
      `console.log("Opening browser for login: ${SECRET_TICKET_URL}");`,
      `console.error("Authorization: Bearer ${FAKE_TOKEN}");`,
      "process.exit(1);",
    ].join("\n"),
    "hangs.js": "setTimeout(() => {}, 20000);",
    "killed-by-signal.js": 'process.kill(process.pid, "SIGKILL");',
  };
  const RERUN = "`fixture-cli login https://app.example.com`";
  const NOT_FOUND_COPY = {
    errorMessage:
      "Couldn't start sign-in to https://app.example.com: `fixture-cli` or the interpreter it runs with wasn't found.",
    errorAction:
      "Check that it's installed and on your PATH (or at the configured CLI path). If it is, reinstall it to repair it, then try again.",
  };
  let fixtureDir;

  const fixtureCommand = (script) => ({
    executable: process.execPath,
    prefixArgs: [path.join(fixtureDir, script)],
    displayName: "fixture-cli",
  });

  before(() => {
    fixtureDir = fs.mkdtempSync(path.join(os.tmpdir(), "omnigent-login-fixture-"));
    for (const [name, source] of Object.entries(FIXTURE_SCRIPTS)) {
      fs.writeFileSync(path.join(fixtureDir, name), source);
    }
    fs.writeFileSync(path.join(fixtureDir, "not-executable"), "#!/bin/sh\nexit 0\n", {
      mode: 0o644,
    });
    fs.writeFileSync(path.join(fixtureDir, "missing-interpreter"), "#!/nonexistent/interpreter\n", {
      mode: 0o755,
    });
  });
  after(() => {
    fs.rmSync(fixtureDir, { recursive: true, force: true });
  });
  afterEach(() => {
    mock.restoreAll();
  });

  async function loginWith(cliCommand, opts) {
    mock.method(cli, "probeServerAuth", async () => ({ authed: false, reachable: true }));
    return ensureServerAuth(cliCommand, SERVER, opts);
  }

  it("returns ok when the login command succeeds", async () => {
    assert.deepEqual(await loginWith(fixtureCommand("succeeds.js")), { ok: true });
  });

  it("reports a fast non-zero exit with its exit code without claiming a browser opened", async () => {
    const res = await loginWith(fixtureCommand("exits-3.js"));

    assertLoginFailure(res, {
      errorMessage:
        "Sign-in to https://app.example.com failed: `fixture-cli login` exited with code 3.",
      errorAction: `Try again and complete any browser sign-in that appears; if it still fails, run ${RERUN} in a terminal to see the details.`,
      failure: { kind: "exited", exitCode: 3 },
    });
  });

  it("never returns the login output's ticket URL or token in any field", async () => {
    const res = await loginWith(fixtureCommand("prints-secrets.js"));

    assertLoginFailure(res, {
      errorMessage:
        "Sign-in to https://app.example.com failed: `fixture-cli login` exited with code 1.",
      errorAction: `Try again and complete any browser sign-in that appears; if it still fails, run ${RERUN} in a terminal to see the details.`,
      failure: { kind: "exited", exitCode: 1 },
    });
    for (const field of [res.errorMessage, res.errorAction, res.error, JSON.stringify(res)]) {
      assert.doesNotMatch(field, /ticket=|SECRET123|example-token|Bearer|example\.test/);
      assert.ok(!field.includes(fixtureDir));
    }
  });

  it("names a missing CLI without its path or a browser claim", async () => {
    const missing = path.join(fixtureDir, "missing-cli");
    const res = await loginWith({ executable: missing, displayName: "fixture-cli" });

    assertLoginFailure(res, {
      ...NOT_FOUND_COPY,
      failure: { kind: "cli-not-found", errorCode: "ENOENT" },
    });
    assert.ok(!JSON.stringify(res).includes(fixtureDir));
  });

  it(
    "reports a CLI whose interpreter is missing with the same not-found copy",
    { skip: process.platform === "win32" && "POSIX shebangs" },
    async () => {
      const res = await loginWith({
        executable: path.join(fixtureDir, "missing-interpreter"),
        displayName: "fixture-cli",
      });

      assertLoginFailure(res, {
        ...NOT_FOUND_COPY,
        failure: { kind: "cli-not-found", errorCode: "ENOENT" },
      });
      assert.ok(!JSON.stringify(res).includes(fixtureDir));
    },
  );

  it(
    "reports a CLI that can't be executed as a spawn failure without its path",
    { skip: process.platform === "win32" && "POSIX file modes" },
    async () => {
      const res = await loginWith(path.join(fixtureDir, "not-executable"));

      assertLoginFailure(res, {
        errorMessage:
          "Couldn't start sign-in to https://app.example.com: `omnigent` couldn't be run (EACCES).",
        errorAction:
          "Check that it's installed and executable, on your PATH or at the configured CLI path, then try again.",
        failure: { kind: "spawn-failed", errorCode: "EACCES" },
      });
      assert.ok(!JSON.stringify(res).includes(fixtureDir));
    },
  );

  it(
    "reports a login killed by a signal",
    { skip: process.platform === "win32" && "POSIX signals" },
    async () => {
      const res = await loginWith(fixtureCommand("killed-by-signal.js"));

      assertLoginFailure(res, {
        errorMessage:
          "Sign-in to https://app.example.com stopped unexpectedly: `fixture-cli login` was terminated by SIGKILL.",
        errorAction: `Try again, or run ${RERUN} in a terminal.`,
        failure: { kind: "signal", signal: "SIGKILL" },
      });
    },
  );

  it("reports a login that outlived its timeout", { timeout: 10000 }, async () => {
    const res = await loginWith(fixtureCommand("hangs.js"), { loginTimeoutMs: 300 });

    assertLoginFailure(res, {
      errorMessage:
        "Sign-in to https://app.example.com wasn't finished within 0.3 seconds, so it was stopped.",
      errorAction: `Try again and finish any browser sign-in promptly, or run ${RERUN} in a terminal.`,
      failure: { kind: "timed-out", signal: "SIGTERM" },
    });
  });

  it(
    "keeps the timeout diagnosis when the login answers the kill with an exit code",
    { skip: process.platform === "win32" && "POSIX signals", timeout: 10000 },
    async () => {
      const trapsSigterm = path.join(__dirname, "fixtures", "traps-sigterm.sh");
      const res = await loginWith(
        { executable: "/bin/sh", prefixArgs: [trapsSigterm], displayName: "fixture-cli" },
        { loginTimeoutMs: 1000 },
      );

      assertLoginFailure(res, {
        errorMessage:
          "Sign-in to https://app.example.com wasn't finished within 1 second, so it was stopped.",
        errorAction: `Try again and finish any browser sign-in promptly, or run ${RERUN} in a terminal.`,
        failure: { kind: "timed-out", exitCode: 7 },
      });
    },
  );
});

describe("runningWork", () => {
  afterEach(() => {
    _hostChildren.clear();
  });

  it("counts only live host children and reports no owned local server", () => {
    assert.deepEqual(runningWork(), { hosts: 0, localServer: false });

    const live = { exitCode: null, killed: false };
    _hostChildren.set("https://one.example", { child: live });
    _hostChildren.set("https://two.example", { child: { exitCode: 0, killed: false } });
    _hostChildren.set("https://three.example", { child: { exitCode: null, killed: true } });

    assert.deepEqual(runningWork(), { hosts: 1, localServer: false });
  });
});
