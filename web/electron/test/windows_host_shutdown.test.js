const { it } = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { createRequire } = require("node:module");
const cli = require("../src/omnigent_cli");
const { ownedHostStops } = require("../src/windows_host_shutdown");

const { errorText, quit } = ownedHostStops();

it("words a rejected stop by its message", () => {
  assert.equal(errorText(new Error("did not exit")), "did not exit");
  assert.equal(errorText("refused"), "refused");
});

const stopped = async () => ({ ok: true });
for (const { name, exit, stopServer, failures } of [
  { name: "everything stops", stopServer: stopped, failures: [] },
  { name: "no server was started", stopServer: null, failures: [] },
  { name: "a host does not exit", exit: "stuck", stopServer: stopped, failures: ["stuck"] },
  {
    name: "the server refuses to stop",
    stopServer: async () => ({ ok: false }),
    failures: ["Local server shutdown failed"],
  },
  {
    name: "both stops fail",
    exit: "stuck",
    stopServer: async () => {
      throw new Error("no CLI");
    },
    failures: ["stuck", "no CLI"],
  },
]) {
  it(`at quit, forgets the hosts and reports failures when ${name}`, async () => {
    const hosts = new Set([{}]);
    const logged = [];
    const done = quit(
      [exit ? Promise.reject(new Error(exit)) : Promise.resolve()],
      [hosts],
      stopServer,
      { error: (error) => logged.push(error) },
    );
    if (failures.length) {
      await assert.rejects(done, (error) => {
        assert.deepEqual(
          error.errors.map((failure) => failure.message),
          failures,
        );
        return error === logged[0];
      });
    } else {
      await done;
      assert.equal(logged.length, 0);
    }
    assert.equal(hosts.size, 0);
  });
}

function helperFixture(execute, { shortTimeout = false } = {}) {
  const calls = [];
  const errors = [];
  const child = Object.assign(new EventEmitter(), {
    pid: 789,
    exitCode: null,
    signalCode: null,
    kill(signal) {
      calls.push(signal);
      if (!shortTimeout) {
        child.signalCode = signal;
        child.emit("exit", null, signal);
      }
    },
  });
  const module = { exports: {} };
  vm.runInNewContext(
    fs.readFileSync(path.join(__dirname, "../src/windows_host_shutdown.js"), "utf8"),
    {
      module,
      console: { error: (error) => errors.push(error.message) },
      setTimeout: shortTimeout ? (fn) => setTimeout(fn, 1) : setTimeout,
      clearTimeout,
      require(name) {
        if (name === "./omnigent_cli") return cli;
        if (name === "child_process") {
          return { execFile: (...args) => execute(child, calls, ...args) };
        }
        throw new Error(`Unexpected require: ${name}`);
      },
    },
  );
  return { child, calls, errors, stop: module.exports.stopOwnedHost };
}

it("shares one stop per tracked child and never replays a finished one", async () => {
  const calls = [];
  const stops = ownedHostStops((child, command, createdBeforeMs) => {
    calls.push({ child, command, createdBeforeMs });
    return calls.length === 1 ? Promise.reject(new Error("did not exit")) : Promise.resolve();
  });
  const child = {};
  stops.track(child, "omnigent");
  const first = stops.stop(child);
  assert.equal(stops.stop(child), first);
  await assert.rejects(first, /did not exit/);
  await stops.stop(child);
  await stops.stop(null);
  assert.equal(calls.length, 2);
  assert.equal(calls[0].command, "omnigent");
  assert.ok(Number.isInteger(calls[0].createdBeforeMs));
});

it("invokes native shutdown without a shell using the original CLI descriptor", async () => {
  const fixture = helperFixture((child, calls, executable, args, options, callback) => {
    calls.push({ executable, args, options });
    child.exitCode = 0;
    child.emit("exit", 0, null);
    callback(null, "", "");
  });
  await fixture.stop(
    fixture.child,
    {
      executable: "uv.exe",
      prefixArgs: ["run", "omnigent"],
    },
    123456,
  );
  const call = fixture.calls[0];
  assert.equal(call.executable, "uv.exe");
  assert.deepEqual(Array.from(call.args), [
    "run",
    "omnigent",
    "_internal",
    "windows-shutdown",
    "789",
    "--grace-seconds",
    "30",
    "--created-before-ms",
    "123456",
  ]);
  assert.equal(call.options.windowsHide, true);
  assert.equal(call.options.timeout, 45000);
  assert.equal(call.options.shell, undefined);
  assert.equal(fixture.child.listenerCount("exit"), 0);
});

it("waits for the original child exit after the native requester completes", async () => {
  const fixture = helperFixture((_child, _calls, _executable, _args, _options, callback) => {
    callback(null, "", "");
  });
  let completed = false;
  const stopping = fixture.stop(fixture.child, "omnigent.exe").then(() => {
    completed = true;
  });
  await Promise.resolve();
  assert.equal(completed, false);
  fixture.child.exitCode = 0;
  fixture.child.emit("exit", 0, null);
  await stopping;
});

it("allows native descendant cleanup to finish after the original child exits", async () => {
  let finishRequest;
  const fixture = helperFixture((_child, _calls, _executable, _args, _options, callback) => {
    finishRequest = callback;
  });
  let completed = false;
  const stopping = fixture.stop(fixture.child, "omnigent.exe", 123456).then(() => {
    completed = true;
  });
  fixture.child.exitCode = 0;
  fixture.child.emit("exit", 0, null);
  await Promise.resolve();
  assert.equal(completed, false);
  finishRequest(null, "", "");
  await stopping;
  assert.equal(fixture.child.listenerCount("exit"), 0);
});

it("kills the root process when an old CLI helper fails", async () => {
  const fixture = helperFixture((_child, _calls, _executable, _args, _options, callback) => {
    callback(new Error("command failed"), "", "unknown command");
  });
  await fixture.stop(fixture.child, "omnigent.exe");
  assert.deepEqual(fixture.calls, [undefined]);
  assert.match(fixture.errors[0], /unknown command/);
});

it("kills the root process when the CLI helper is missing", async () => {
  const fixture = helperFixture((_child, _calls, _executable, _args, _options, callback) => {
    callback(Object.assign(new Error("ENOENT"), { code: "ENOENT" }), "", "");
  });
  await fixture.stop(fixture.child, "omnigent.exe");
  assert.deepEqual(fixture.calls, [undefined]);
  assert.equal(fixture.child.listenerCount("exit"), 0);
});

it("still rejects when the fallback kill does not end the root process", async () => {
  const fixture = helperFixture(
    (_child, _calls, _executable, _args, _options, callback) => {
      callback(new Error("command failed"), "", "unknown command");
    },
    { shortTimeout: true },
  );
  await assert.rejects(fixture.stop(fixture.child, "omnigent.exe"), /did not exit/);
  assert.deepEqual(fixture.calls, [undefined]);
});

it("bounds the wait if a successful native request produces no original child exit", async () => {
  const fixture = helperFixture(
    (_child, _calls, _executable, _args, _options, callback) => {
      callback(null, "", "");
    },
    { shortTimeout: true },
  );
  await assert.rejects(fixture.stop(fixture.child, "omnigent.exe"), /did not exit/);
  assert.deepEqual(fixture.calls, []);
  assert.equal(fixture.child.listenerCount("exit"), 0);
});

it("does not request shutdown for an already exited or never spawned child", async () => {
  const fixture = helperFixture(() => {
    throw new Error("Unexpected requester");
  });
  fixture.child.signalCode = "SIGTERM";
  await fixture.stop(fixture.child, "omnigent.exe");
  fixture.child.signalCode = null;
  fixture.child.pid = undefined;
  await fixture.stop(fixture.child, "omnigent.exe");
  assert.equal(fixture.calls.length, 0);
});

it("does not kill an original child that exited while the requester was starting", async () => {
  const fixture = helperFixture((child, _calls, _executable, _args, _options, callback) => {
    child.exitCode = 0;
    child.emit("exit", 0, null);
    callback(Object.assign(new Error("ENOENT"), { code: "ENOENT" }), "", "");
  });
  await fixture.stop(fixture.child, "omnigent.exe", 123456);
  assert.equal(fixture.calls.length, 0);
});

for (const [platform, expectedTimeout] of [
  ["win32", 45000],
  ["linux", 15000],
]) {
  it(`allows the host stop grace period on ${platform}`, async () => {
    const sourcePath = path.join(__dirname, "../src/omnigent_cli.js");
    const sourceRequire = createRequire(sourcePath);
    const calls = [];
    const module = { exports: {} };
    vm.runInNewContext(fs.readFileSync(sourcePath, "utf8"), {
      module,
      process: { ...process, platform },
      require(name) {
        if (name === "child_process") {
          return {
            execFile(executable, args, options, callback) {
              calls.push({ executable, args, options });
              callback(null, "Stopped", "");
            },
          };
        }
        return sourceRequire(name);
      },
    });
    const result = await module.exports.stopHost(
      { executable: "uv.exe", prefixArgs: ["run", "omnigent"] },
      "https://app.example.com",
    );
    assert.equal(result.ok, true);
    assert.equal(calls[0].executable, "uv.exe");
    assert.deepEqual(Array.from(calls[0].args), [
      "run",
      "omnigent",
      "host",
      "stop",
      "--server",
      "https://app.example.com",
    ]);
    assert.equal(calls[0].options.timeout, expectedTimeout);
  });
}
