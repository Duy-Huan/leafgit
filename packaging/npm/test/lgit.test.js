"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const {
  READY_MARKER,
  defaultPythonCandidates,
  ensureVenv,
  findPython,
  isSupportedVersion,
  parsePythonVersion,
  runLeafgit,
  venvDir,
  venvPythonPath,
} = require("../lib/launcher");

test("parsePythonVersion and isSupportedVersion", () => {
  assert.deepEqual(parsePythonVersion("3.12\n"), [3, 12]);
  assert.equal(parsePythonVersion("not-a-version"), null);
  assert.equal(isSupportedVersion([3, 10]), false);
  assert.equal(isSupportedVersion([3, 11]), true);
  assert.equal(isSupportedVersion([4, 0]), true);
  assert.equal(isSupportedVersion(null), false);
});

test("findPython prefers LEAFGIT_PYTHON and skips unsupported versions", () => {
  const candidates = defaultPythonCandidates({ LEAFGIT_PYTHON: "/custom/py" });
  assert.equal(candidates[0], "/custom/py");
  const picked = findPython(["py-old", "py-312", "py-313"], (cmd) =>
    cmd === "py-old" ? [3, 10] : [3, 12]
  );
  assert.equal(picked, "py-312");
  assert.equal(findPython(["py-old"], () => [3, 9]), null);
});

test("venvDir honours LEAFGIT_NPM_VENV and LEAFGIT_APP_DIR", () => {
  assert.equal(venvDir("1.16.0", { LEAFGIT_NPM_VENV: "/tmp/v" }, "/home/u"), "/tmp/v");
  assert.equal(
    venvDir("1.16.0", { LEAFGIT_APP_DIR: "/data/lg" }, "/home/u"),
    path.join("/data/lg", "npm-venv", "1.16.0")
  );
  assert.equal(
    venvDir("1.16.0", {}, "/home/u"),
    path.join("/home/u", ".local", "share", "leafgit", "npm-venv", "1.16.0")
  );
});

test("ensureVenv creates venv once and skips when ready marker matches", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "lg-npm-"));
  const pkgRoot = path.join(tmp, "pkg");
  const venvPath = path.join(tmp, "venv");
  fs.mkdirSync(path.join(pkgRoot, "lib"), { recursive: true });
  fs.writeFileSync(path.join(pkgRoot, "lib", "requirements.txt"), "typer==0.29.3\n");

  const calls = [];
  const fakeRun = (cmd, args) => {
    calls.push([cmd, args]);
    if (args[1] === "venv") {
      fs.mkdirSync(path.join(venvPath, "bin"), { recursive: true });
      fs.writeFileSync(venvPythonPath(venvPath), "");
    }
    return { status: 0 };
  };

  const py = ensureVenv({
    pkgRoot,
    version: "1.16.0",
    venvPath,
    run: fakeRun,
    log: () => {},
    findPythonFn: () => "python3",
  });
  assert.equal(py, venvPythonPath(venvPath));
  assert.equal(calls.length, 2);
  assert.equal(fs.readFileSync(path.join(venvPath, READY_MARKER), "utf8").trim(), "1.16.0");

  // Second call reuses the ready venv without running anything.
  const py2 = ensureVenv({
    pkgRoot,
    version: "1.16.0",
    venvPath,
    run: () => {
      throw new Error("should not run");
    },
    log: () => {},
    findPythonFn: () => "python3",
  });
  assert.equal(py2, py);
});

test("ensureVenv errors cleanly without Python 3.11+", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "lg-npm-nopy-"));
  assert.throws(
    () =>
      ensureVenv({
        pkgRoot: tmp,
        version: "1.16.0",
        venvPath: path.join(tmp, "venv"),
        log: () => {},
        findPythonFn: () => null,
      }),
    /Python 3\.11/
  );
});

test("runLeafgit forwards args and exit status", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "lg-npm-run-"));
  const pkgRoot = path.join(tmp, "pkg");
  const venvPath = path.join(tmp, "venv");
  fs.mkdirSync(path.join(pkgRoot, "lib"), { recursive: true });
  fs.writeFileSync(path.join(pkgRoot, "package.json"), JSON.stringify({ version: "1.16.0" }));
  fs.mkdirSync(path.join(venvPath, "bin"), { recursive: true });
  fs.writeFileSync(venvPythonPath(venvPath), "");
  fs.writeFileSync(path.join(venvPath, READY_MARKER), "1.16.0\n");

  let seen;
  const code = runLeafgit(["--version"], {
    pkgRoot,
    venvPath,
    run: (cmd, args) => {
      seen = { cmd, args };
      return { status: 0 };
    },
  });
  assert.equal(code, 0);
  assert.equal(seen.cmd, venvPythonPath(venvPath));
  assert.deepEqual(seen.args, ["-P", path.join(pkgRoot, "lib", "lgit.py"), "--version"]);
});

test("a system upgrade to another Python sets the environment up again (BH269)", (t) => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "lg-npm-hunt-"));
  t.after(() => fs.rmSync(tmp, { recursive: true, force: true }));
  const pkgRoot = path.join(tmp, "pkg");
  const venvPath = path.join(tmp, "venv");
  fs.mkdirSync(path.join(pkgRoot, "lib"), { recursive: true });
  fs.writeFileSync(path.join(pkgRoot, "lib", "requirements.txt"), "");
  let installs = 0;
  const setUp = () =>
    ensureVenv({
      pkgRoot,
      version: "1.0.0",
      venvPath,
      run: (cmd, args) => {
        if (args[1] === "venv") return require("node:child_process").spawnSync(cmd, [...args, "--without-pip"]);
        installs += 1;
        return { status: 0 };
      },
      log: () => {},
      findPythonFn: () => "python3",
    });
  setUp();
  setUp();
  assert.equal(installs, 1);
  // What the upgrade leaves: bin/python runs the new version, the libraries are the old one's.
  const lib = path.join(venvPath, "lib");
  const [now] = fs.readdirSync(lib).filter((name) => name.startsWith("python3."));
  fs.renameSync(path.join(lib, now), path.join(lib, "python3.10"));
  const python = setUp();
  assert.equal(installs, 2);
  assert.equal(python, venvPythonPath(venvPath));
  assert.ok(fs.existsSync(path.join(lib, now)));
  setUp();
  assert.equal(installs, 2);
});
