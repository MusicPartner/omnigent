"use strict";

const { execFile } = require("child_process");
const cli = require("./omnigent_cli");

const REQUEST_TIMEOUT_MS = 45000;
const EXIT_TIMEOUT_MS = 3000;

function hasExited(child) {
  return child.exitCode !== null || child.signalCode != null;
}

/**
 * Ask the Windows lifecycle helper to stop this exact spawned process tree.
 * The native helper signals graceful listeners and verifies descendant exit.
 */
async function stopOwnedHost(child, command, createdBeforeMs) {
  if (!child || hasExited(child) || !Number.isInteger(child.pid)) return;
  let resolveExit;
  const exited = new Promise((resolve) => {
    resolveExit = resolve;
  });
  child.once("exit", resolveExit);
  try {
    try {
      const { executable, prefixArgs } = cli.cliCommandParts(command);
      await new Promise((resolve, reject) => {
        execFile(
          executable,
          [
            ...prefixArgs,
            "_internal",
            "windows-shutdown",
            String(child.pid),
            "--grace-seconds",
            "30",
            "--created-before-ms",
            String(createdBeforeMs),
          ],
          { timeout: REQUEST_TIMEOUT_MS, windowsHide: true, encoding: "utf8" },
          (error, _stdout, stderr) => {
            if (error) {
              reject(new Error(`Windows host shutdown failed: ${stderr?.trim() || error.message}`));
            } else {
              resolve();
            }
          },
        );
      });
    } catch (error) {
      // Old or missing CLI helper: stop the root process so a failed connect
      // does not leave a live host behind.
      console.error(error);
      if (!hasExited(child)) child.kill();
    }
    if (!hasExited(child)) {
      let timer;
      try {
        await Promise.race([
          exited,
          new Promise((_, reject) => {
            timer = setTimeout(
              () => reject(new Error(`Windows host ${child.pid} did not exit after shutdown`)),
              EXIT_TIMEOUT_MS,
            );
          }),
        ]);
      } finally {
        clearTimeout(timer);
      }
    }
  } finally {
    child.removeListener("exit", resolveExit);
  }
}

/**
 * Stops for the host children the desktop spawned: each child's spawn command is
 * remembered, and overlapping callers share one stop.
 */
function ownedHostStops(stopHost = stopOwnedHost) {
  const spawned = new WeakMap();
  const stopping = new WeakMap();
  return {
    track(child, command) {
      spawned.set(child, { command, createdBeforeMs: Date.now() + 1 });
    },
    stop(child) {
      if (!child) return Promise.resolve();
      const pending = stopping.get(child);
      if (pending) return pending;
      const owned = spawned.get(child);
      const stop = stopHost(child, owned?.command, owned?.createdBeforeMs);
      stopping.set(child, stop);
      // A rejected stop must not be replayed to every later caller.
      const forget = () => stopping.delete(child);
      stop.then(forget, forget);
      return stop;
    },
    errorText,
    quit,
  };
}

/** What a rejected stop says, for the failed connect's result. */
function errorText(error) {
  return error instanceof Error ? error.message : String(error);
}

/**
 * Quit on Windows: await every host stop, forget the hosts, stop the server this app started,
 * then report all that failed. A failed stop does not keep the others from running.
 *
 * @param {Promise<void>[]} exits
 * @param {{ clear: () => void }[]} owned The manager's records of its hosts.
 * @param {(() => Promise<{ ok: boolean }>) | null} stopServer
 * @param {{ error: (error: Error) => void }} log
 */
async function quit(exits, owned, stopServer, log) {
  const results = await Promise.allSettled(exits);
  for (const record of owned) record.clear();
  const failures = results
    .filter((result) => result.status === "rejected")
    .map((result) => result.reason);
  if (stopServer) {
    try {
      if (!(await stopServer()).ok) failures.push(new Error("Local server shutdown failed"));
    } catch (error) {
      failures.push(error);
    }
  }
  if (failures.length) {
    const error = new AggregateError(failures, "Desktop shutdown failed");
    log.error(error);
    throw error;
  }
}

module.exports = { stopOwnedHost, ownedHostStops };
