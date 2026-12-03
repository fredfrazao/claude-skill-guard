#!/usr/bin/env node
// Runs web/scanner.js on a skill folder the way the site does (relative paths, bytes, no symlinks, no
// executable bit) and prints the result as JSON. Used by tests/test_web_parity.py.
"use strict";
const fs = require("fs");
const path = require("path");
const scanner = require("../web/scanner.js");

function walk(root, rel, out) {
  for (const entry of fs.readdirSync(path.join(root, rel), { withFileTypes: true })) {
    const child = rel ? rel + "/" + entry.name : entry.name;
    if (entry.isDirectory()) walk(root, child, out);
    else if (entry.isFile()) out.push({ path: child, bytes: new Uint8Array(fs.readFileSync(path.join(root, child))) });
  }
  return out;
}

scanner.analyze(walk(process.argv[2], "", [])).then((r) => process.stdout.write(JSON.stringify(r)));
