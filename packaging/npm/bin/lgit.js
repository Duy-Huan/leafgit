#!/usr/bin/env node
"use strict";

const { runLeafgit } = require("../lib/launcher");

try {
  const code = runLeafgit(process.argv.slice(2));
  process.exit(code);
} catch (err) {
  process.stderr.write(`leafgit: ${err && err.message ? err.message : String(err)}\n`);
  process.exit(1);
}
