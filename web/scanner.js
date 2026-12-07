// skill-guard browser scanner: the same checks as review_skill_before_use.py and check_skill_concealment.py,
// run on files you paste or pick. Nothing is sent anywhere: it only reads the bytes it is given.
// Patterns come from skill-guard-patterns.js (generated from the Python scripts); tests/test_web_parity.py
// checks that this file and the Python scripts give the same result on the same skill.
//
// API: SkillGuardScanner.analyze(files) -> Promise<result>; SkillGuardScanner.accepts(path) -> bool (worth reading?)
//   files:  [{ path: "scripts/install.sh", bytes: Uint8Array }]   every file of the skill (images and binaries
//           too: they count in the SHA-256), paths relative to the skill folder, "/" separators
//   result: { sha, files, scripts, signals: [[label, "file:line"]], domains, hits, notes, readNotes, complete,
//             description, allowedTools }
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("./skill-guard-patterns.js"), require("crypto").webcrypto);
  } else {
    root.SkillGuardScanner = factory(root.SKILL_GUARD_PATTERNS, root.crypto);
  }
})(this, function (P, webcrypto) {
  "use strict";

  function rx(p, extra) { return new RegExp(p.source, p.flags + (extra || "")); }

  var PHRASES = rx(P.phrases, "g");
  var PHRASES_CODE = rx(P.phrasesCode, "g");
  var NEGATED = rx(P.negated);
  var NOISE = rx(P.noise, "g");
  var SIGNALS = P.signals.map(function (s) { return { label: s.label, re: rx(s) }; });
  var DOMAIN = rx(P.domain, "g");
  var FRONTMATTER = rx(P.frontmatter, "y");  // Python re.match: anchored at the start
  var NAME_LINE = rx(P.nameLine);
  var TEXT = new Set(P.textSuffixes), CODE = new Set(P.codeSuffixes), SCRIPT = new Set(P.scriptSuffixes);
  var SKIP = new Set(P.skipDirs);
  // Python's \s and str.split() also treat \x1c-\x1f and \x85 as whitespace.
  var WS = /[\s\x1c-\x1f\x85]/g, WS_RUN = /[\s\x1c-\x1f\x85]+/;
  var decoder = new TextDecoder("utf-8", { ignoreBOM: true });  // the BOM is dropped below, as in Python

  // Like decode() in Python: invalid bytes and U+FFFD dropped; TextDecoder already drops a leading BOM.
  function decode(bytes) {
    var text = decoder.decode(bytes).replace(/\uFFFD/g, "");
    return text.charCodeAt(0) === 0xfeff ? text.slice(1) : text;
  }

  function utf8(text) { return new TextEncoder().encode(text); }

  // Python sorts strings by code point; JavaScript's < compares UTF-16 units.
  function byCodePoint(a, b) {
    var i = 0, j = 0;
    while (i < a.length && j < b.length) {
      var x = a.codePointAt(i), y = b.codePointAt(j);
      if (x !== y) return x < y ? -1 : 1;
      i += x > 0xffff ? 2 : 1;
      j += y > 0xffff ? 2 : 1;
    }
    return (a.length - i) - (b.length - j) < 0 ? -1 : (a.length - i) === (b.length - j) ? 0 : 1;
  }

  function hex(buf) {
    return Array.prototype.map.call(new Uint8Array(buf), function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
  }

  function suffix(path) {  // pathlib's PurePath.suffix
    var name = path.split("/").pop();
    var i = name.lastIndexOf(".");
    return i > 0 && i < name.length - 1 ? name.slice(i).toLowerCase() : "";
  }

  function show(text, limit) {  // _show(): no control characters, bounded length
    limit = limit || 80;
    text = text.replace(/[\x00-\x1f\x7f]/g, "?");
    return text.length <= limit ? text : text.slice(0, limit - 1) + "...";
  }

  function lineAt(text, index) {
    var n = 1;
    for (var i = 0; i < index; i++) if (text.charCodeAt(i) === 10) n++;
    return n;
  }

  // The skill's text files, as _files() yields them: skip dirs pruned, text suffixes only.
  function accepts(path) {
    var parts = path.split("/");
    for (var i = 0; i < parts.length - 1; i++) if (SKIP.has(parts[i])) return false;
    var name = parts[parts.length - 1];
    return !SKIP.has(name) && TEXT.has(suffix(path));
  }

  function textFiles(files) {
    return files.filter(function (f) { return accepts(f.path); });
  }

  // _files() order: depth-first with a stack; each folder's entries sorted, files yielded as they come.
  function walkOrder(files) {
    // Object.create(null): a file or folder named "constructor" or "__proto__" is just a name here.
    function node() { return { dirs: Object.create(null), files: Object.create(null) }; }
    var tree = node();
    files.forEach(function (f) {
      var parts = f.path.split("/"), node2 = tree;
      for (var i = 0; i < parts.length - 1; i++) node2 = node2.dirs[parts[i]] = node2.dirs[parts[i]] || node();
      node2.files[parts[parts.length - 1]] = f;
    });
    var out = [], stack = [tree];
    while (stack.length) {
      var cur = stack.pop();
      var names = Object.keys(cur.dirs).concat(Object.keys(cur.files)).sort(byCodePoint);
      if (cur === tree && cur.files["SKILL.md"] && !cur.dirs["SKILL.md"]) {  // the skill's own SKILL.md first
        names = ["SKILL.md"].concat(names.filter(function (n) { return n !== "SKILL.md"; }));
      }
      names.forEach(function (name) {
        if (cur.dirs[name]) stack.push(cur.dirs[name]);
        else out.push(cur.files[name]);
      });
    }
    return out;
  }
  function frontmatter(files) {
    var md = files.find(function (f) { return f.path === "SKILL.md"; });
    if (!md) return {};
    var head = decode(md.bytes.subarray(0, 65536));
    FRONTMATTER.lastIndex = 0;
    var m = FRONTMATTER.exec(head);
    if (!m) return {};
    var out = {};
    ["description", "allowed-tools"].forEach(function (key) {
      var k = new RegExp("^" + key + ":[ \\t]*(.*)$", "m").exec(m[1]);
      if (!k) return;
      var value = k[1].trim();
      if (!value) {  // a YAML list on the next lines: "  - Read"
        var items = [], rest = m[1].slice(k.index + k[0].length).split("\n").slice(1, 51);
        for (var i = 0; i < rest.length; i++) {
          var s = rest[i].trim();
          if (s.indexOf("- ") !== 0) break;
          items.push(s.slice(2).trim().replace(/^['"]+|['"]+$/g, ""));
        }
        value = items.join(", ");
      }
      if (value) out[key] = value.replace(/^['"]+|['"]+$/g, "");
    });
    return out;
  }

  function concealment(files) {  // scan()
    var hits = [], notes = [], count = 0, total = 0;
    var ordered = walkOrder(files);
    for (var n = 0; n < ordered.length; n++) {
      var f = ordered[n];
      count++;
      if (count > P.maxFiles || total > P.maxTotalBytes) {
        notes.push("files after the first " + (count - 1) + " (" + total.toLocaleString("en-US") + " bytes)");
        break;
      }
      var raw = f.bytes.subarray(0, P.maxFileBytes);
      total += raw.length;
      var text = decode(raw).replace(NOISE, "");
      var flat = text.replace(WS, " ");
      var pattern = CODE.has(suffix(f.path)) ? PHRASES_CODE : PHRASES;
      pattern.lastIndex = 0;
      var m;
      while ((m = pattern.exec(flat)) !== null) {
        if (m[0].length === 0) { pattern.lastIndex++; continue; }
        if ("sq".indexOf(m[0].charAt(0).toLowerCase()) >= 0 &&
            NEGATED.test(flat.slice(Math.max(0, m.index - 12), m.index))) continue;
        var phrase = show(m[0].split(WS_RUN).filter(Boolean).join(" "), 60);
        hits.push(show(f.path) + ":" + lineAt(text, m.index) + ' "' + phrase + '"');
      }
    }
    return { hits: hits, notes: notes };
  }

  // _inspect_one(): SHA-256 of every file, framed (kind, path length, path, the file's own SHA-256);
  // signals and domains from the text files only.
  async function inspect(files) {
    var sorted = files.slice().sort(function (a, b) {
      var sa = a.path !== "SKILL.md", sb = b.path !== "SKILL.md";
      return sa !== sb ? (sa ? 1 : -1) : byCodePoint(a.path, b.path);
    });
    var chunks = [], scripts = [], signals = [], seen = new Set(), domains = [], notes = [], onlyHashed = [];
    var count = 0, scanned = 0, scannedBytes = 0, hashed = 0, complete = true, scanFull = false;
    // The plugin counts folders as entries too.
    var folders = new Set();
    sorted.forEach(function (f) {
      var parts = f.path.split("/");
      for (var i = 1; i < parts.length; i++) folders.add(parts.slice(0, i).join("/"));
    });
    var truncated = sorted.length + folders.size > P.maxEntries;
    if (truncated) {
      sorted = sorted.slice(0, P.maxEntries);
      complete = false;
    }
    for (var n = 0; n < sorted.length; n++) {
      var f = sorted[n], shown = show(f.path, 40);
      hashed += f.bytes.length;
      if (hashed > P.maxHashBytes) {
        notes.push("files after the first " + count + ": over " + Math.floor(P.maxHashBytes / 1e6) + " MB, or out of time");
        complete = false;
        break;
      }
      count++;
      var name = utf8(f.path);
      chunks.push(utf8("file\0" + name.length + "\0"), name, utf8("\0"),
                  new Uint8Array(await webcrypto.subtle.digest("SHA-256", f.bytes)));
      if (SCRIPT.has(suffix(f.path)) || (f.bytes[0] === 35 && f.bytes[1] === 33)) scripts.push(shown);  // "#!"
      if (!accepts(f.path)) { onlyHashed.push(shown); continue; }
      var raw = f.bytes.subarray(0, P.maxFileBytes);
      scanned++;
      scannedBytes += raw.length;
      if (scanned > P.maxFiles || scannedBytes > P.maxTotalBytes) {
        if (!scanFull) {
          notes.unshift("text files after the first " + (scanned - 1) + ": hashed, not checked");
          scanFull = true;
          complete = false;
        }
        continue;
      }
      var text = decode(raw);
      if (f.path === "SKILL.md") text = text.replace(NAME_LINE, function (all, before, line) { return before + " ".repeat(line.length); });
      SIGNALS.forEach(function (s) {
        if (seen.has(s.label)) return;
        var m = s.re.exec(text);
        // Like Python's m.start(1) when the pattern has a group, which always ends the match.
        var at = m && m.length > 1 && m[1] != null ? m.index + m[0].length - m[1].length : m && m.index;
        if (m) { seen.add(s.label); signals.push([s.label, shown + ":" + lineAt(text, at)]); }
      });
      DOMAIN.lastIndex = 0;
      var d;
      while ((d = DOMAIN.exec(text)) !== null) {
        var host = d[1].toLowerCase();
        if (domains.indexOf(host) < 0) domains.push(host);
      }
    }
    if (truncated) notes.push("files after the first 10,000 entries");
    if (onlyHashed.length) {
      notes.push(onlyHashed.length + " file(s) not text, only hashed: " + onlyHashed.slice(0, 3).join(", ")
                 + (onlyHashed.length > 3 ? " (+" + (onlyHashed.length - 3) + " more)" : ""));
    }
    var size = chunks.reduce(function (a, c) { return a + c.length; }, 0), all = new Uint8Array(size), at = 0;
    chunks.forEach(function (c) { all.set(c, at); at += c.length; });
    var sha = hex(await webcrypto.subtle.digest("SHA-256", all));
    return { sha: sha, files: count, scripts: scripts, signals: signals, domains: domains, notes: notes, complete: complete };
  }

  async function analyze(input) {
    var info = await inspect(input);
    var found = concealment(textFiles(input));
    var fm = frontmatter(input);
    return {
      sha: info.sha, files: info.files, scripts: info.scripts, signals: info.signals, domains: info.domains,
      hits: found.hits, notes: found.notes, readNotes: info.notes, complete: info.complete,
      description: fm.description || null, allowedTools: fm["allowed-tools"] || null,
    };
  }

  return { analyze: analyze, accepts: accepts,
           limits: { maxFileBytes: P.maxFileBytes, maxFiles: P.maxFiles, maxEntries: P.maxEntries, maxHashBytes: P.maxHashBytes } };
});
