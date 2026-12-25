"use strict";

const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const MIN_PYTHON = [3, 11];
const READY_MARKER = ".leafgit-ready";

function parsePythonVersion(text) {
  const match = String(text || "").match(/(\d+)\.(\d+)/);
  if (!match) return null;
  return [Number(match[1]), Number(match[2])];
}

function isSupportedVersion(version) {
  if (!version) return false;
  return (
    version[0] > MIN_PYTHON[0] ||
    (version[0] === MIN_PYTHON[0] && version[1] >= MIN_PYTHON[1])
  );
}

function defaultPythonCandidates(env = process.env) {
  const list = [];
  if (env.LEAFGIT_PYTHON) list.push(env.LEAFGIT_PYTHON);
  list.push("python3", "python3.13", "python3.12", "python3.11");
  return list;
}

function probePython(cmd, run = spawnSync) {
  const res = run(cmd, ["-c", "import sys; print(f'{sys.version_info[0]}.{sys.version_info[1]}')"], {
    encoding: "utf8",
    stdio: ["ignore", "pipe", "ignore"],
  });
  if (!res || res.error || res.status !== 0) return null;
  return parsePythonVersion(res.stdout);
}

function findPython(candidates = defaultPythonCandidates(), probe = probePython) {
  for (const cmd of candidates) {
    const version = probe(cmd);
    if (isSupportedVersion(version)) return cmd;
  }
  return null;
}

function venvDir(version, env = process.env, homedir = os.homedir()) {
  if (env.LEAFGIT_NPM_VENV) return env.LEAFGIT_NPM_VENV;
  const appDir = env.LEAFGIT_APP_DIR || path.join(homedir, ".local", "share", "leafgit");
  return path.join(appDir, "npm-venv", String(version));
}

function venvPythonPath(venvPath) {
  return path.join(venvPath, "bin", "python");
}

// A system upgrade (say 3.13 to 3.14) leaves the libraries where the new Python does not look.
function librariesMatch(venvPath) {
  const python = path.basename(fs.realpathSync(venvPythonPath(venvPath)));
  return !/^python3\.\d+$/.test(python) || fs.existsSync(path.join(venvPath, "lib", python));
}

function ensureVenv({
  pkgRoot,
  version,
  venvPath,
  env = process.env,
  run = spawnSync,
  log = (msg) => process.stderr.write(`${msg}\n`),
  findPythonFn = () => findPython(defaultPythonCandidates(env)),
}) {
  const marker = path.join(venvPath, READY_MARKER);
  const pyBin = venvPythonPath(venvPath);
  if (fs.existsSync(pyBin) && fs.existsSync(marker)) {
    try {
      if (fs.readFileSync(marker, "utf8").trim() === String(version) && librariesMatch(venvPath)) {
        return pyBin;
      }
    } catch {
      // fall through and rebuild the venv
    }
  }

  const hostPython = findPythonFn();
  if (!hostPython) {
    throw new Error(
      "LeafGit requires Python 3.11 or newer on PATH (or set LEAFGIT_PYTHON). " +
        "Install Python 3.11+ and retry."
    );
  }

  const requirements = path.join(pkgRoot, "lib", "requirements.txt");
  if (!fs.existsSync(requirements)) {
    throw new Error(`Missing LeafGit requirements file: ${requirements}`);
  }

  log(`Setting up LeafGit ${version} Python environment (first run only)...`);
  fs.mkdirSync(path.dirname(venvPath), { recursive: true });
  const mk = run(hostPython, ["-m", "venv", venvPath], { stdio: "inherit" });
  if (!mk || mk.error || mk.status !== 0) {
    throw new Error(`Failed to create Python virtual environment at ${venvPath}.`);
  }

  const pip = run(
    pyBin,
    ["-m", "pip", "install", "--quiet", "--disable-pip-version-check", "-r", requirements],
    { stdio: "inherit" }
  );
  if (!pip || pip.error || pip.status !== 0) {
    throw new Error("Failed to install LeafGit Python dependencies.");
  }

  fs.writeFileSync(marker, `${version}\n`, "utf8");
  return pyBin;
}

function runLeafgit(argv, opts = {}) {
  const pkgRoot = opts.pkgRoot || path.resolve(__dirname, "..");
  const pkg = JSON.parse(fs.readFileSync(path.join(pkgRoot, "package.json"), "utf8"));
  const env = opts.env || process.env;
  const run = opts.run || spawnSync;
  const venvPath = opts.venvPath || venvDir(pkg.version, env, opts.homedir);
  const pyBin = ensureVenv({
    pkgRoot,
    version: pkg.version,
    venvPath,
    env,
    run,
    log: opts.log,
    findPythonFn: opts.findPythonFn,
  });
  const entry = path.join(pkgRoot, "lib", "lgit.py");
  const res = run(pyBin, ["-P", entry, ...argv], { stdio: "inherit", env });
  if (res && res.error) throw res.error;
  if (res && res.signal) return 128;
  return res && typeof res.status === "number" ? res.status : 1;
}

module.exports = {
  MIN_PYTHON,
  READY_MARKER,
  defaultPythonCandidates,
  ensureVenv,
  findPython,
  isSupportedVersion,
  parsePythonVersion,
  probePython,
  runLeafgit,
  venvDir,
  venvPythonPath,
};
