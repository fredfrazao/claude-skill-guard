// skill-guard browser scanner: the same checks as review_skill_before_use.py and check_skill_concealment.py,
// run on files you paste or pick. Nothing is sent anywhere: it only reads the bytes it is given.
// Patterns come from skill-guard-patterns.js (generated from the Python scripts); tests/test_web_parity.py
// checks that this file and the Python scripts give the same result on the same skill.
//
// API: SkillGuardScanner.analyze(files) -> Promise<result>; SkillGuardScanner.accepts(path) -> bool (worth reading?)
//   files:  [{ path: "scripts/install.sh", bytes: Uint8Array }]   paths relative to the skill folder, "/" separators
//   result: { sha, files, scripts, signals: [[label, "file:line"]], domains, hits, notes, description, allowedTools }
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
  var TEXT = new Set(P.textSuffixes), CODE = new Set(P.codeSuffixes), SCRIPT = new Set(P.scriptSuffixes);
  var SKIP = new Set(P.skipDirs);
  // Python's \s and str.split() also treat \x1c-\x1f and \x85 as whitespace.
  var WS = /[\s\x1c-\x1f\x85]/g, WS_RUN = /[\s\x1c-\x1f\x85]+/;
  var decoder = new TextDecoder("utf-8");

  function decode(bytes) { return decoder.decode(bytes).replace(/�/g, ""); }  // like errors="ignore"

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
    return !SKIP.has(parts[parts.length - 1]) && TEXT.has(suffix(path));
  }

  function textFiles(files) {
    return files.filter(function (f) { return accepts(f.path); });
  }

  // _files() order: depth-first with a stack; each folder's entries sorted, files yielded as they come.
  function walkOrder(files) {
    var tree = { dirs: {}, files: {} };
    files.forEach(function (f) {
      var parts = f.path.split("/"), node = tree;
      for (var i = 0; i < parts.length - 1; i++) node = node.dirs[parts[i]] = node.dirs[parts[i]] || { dirs: {}, files: {} };
      node.files[parts[parts.length - 1]] = f;
    });
    var out = [], stack = [tree];
    while (stack.length) {
      var node = stack.pop();
      var names = Object.keys(node.dirs).concat(Object.keys(node.files)).sort();
      names.forEach(function (name) {
        if (node.dirs[name]) stack.push(node.dirs[name]);
        else out.push(node.files[name]);
      });
    }
    return out;
  }

  function frontmatter(files) {
    var md = files.find(function (f) { return f.path === "SKILL.md"; });
    if (!md) return {};
    var head = decode(md.bytes).slice(0, 8000);
    FRONTMATTER.lastIndex = 0;
    var m = FRONTMATTER.exec(head);
    if (!m) return {};
    var out = {};
    ["description", "allowed-tools"].forEach(function (key) {
      var k = new RegExp("^" + key + ":\\s*(.+)$", "m").exec(m[1]);
      if (k) out[key] = k[1].trim().replace(/^['"]+|['"]+$/g, "");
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
        var phrase = m[0].split(WS_RUN).filter(Boolean).join(" ");
        hits.push(show(f.path) + ":" + lineAt(text, m.index) + ' "' + phrase + '"');
      }
    }
    return { hits: hits, notes: notes };
  }

  async function inspect(files) {
    var sorted = files.slice().sort(function (a, b) { return a.path < b.path ? -1 : a.path > b.path ? 1 : 0; });
    var enc = new TextEncoder(), chunks = [], scripts = [], signals = [], seen = new Set(), domains = [], count = 0;
    for (var n = 0; n < sorted.length; n++) {
      var f = sorted[n];
      chunks.push(enc.encode("file\0" + f.path + "\0"));
      count++;
      if (count > P.maxFiles) break;
      var raw = f.bytes.subarray(0, P.maxFileBytes);
      chunks.push(raw);
      var text = decode(raw);
      if (SCRIPT.has(suffix(f.path))) scripts.push(show(f.path, 40));
      SIGNALS.forEach(function (s) {
        if (seen.has(s.label)) return;
        var m = s.re.exec(text);
        // Like Python's m.start(1) when the pattern has a group, which always ends the match.
        var at = m && m.length > 1 && m[1] != null ? m.index + m[0].length - m[1].length : m && m.index;
        if (m) { seen.add(s.label); signals.push([s.label, show(f.path, 40) + ":" + lineAt(text, at)]); }
      });
      DOMAIN.lastIndex = 0;
      var d;
      while ((d = DOMAIN.exec(text)) !== null) {
        var host = d[1].toLowerCase();
        if (domains.indexOf(host) < 0) domains.push(host);
      }
    }
    var size = chunks.reduce(function (a, c) { return a + c.length; }, 0), all = new Uint8Array(size), at = 0;
    chunks.forEach(function (c) { all.set(c, at); at += c.length; });
    var digest = new Uint8Array(await webcrypto.subtle.digest("SHA-256", all));
    var sha = Array.prototype.map.call(digest, function (b) { return ("0" + b.toString(16)).slice(-2); }).join("");
    return { sha: sha, files: count, scripts: scripts, signals: signals, domains: domains };
  }

  async function analyze(input) {
    var files = textFiles(input);
    var info = await inspect(files);
    var found = concealment(files);
    var fm = frontmatter(files);
    return {
      sha: info.sha, files: info.files, scripts: info.scripts, signals: info.signals, domains: info.domains,
      hits: found.hits, notes: found.notes,
      description: fm.description || null, allowedTools: fm["allowed-tools"] || null,
    };
  }

  return { analyze: analyze, accepts: accepts, limits: { maxFileBytes: P.maxFileBytes, maxFiles: P.maxFiles } };
});
