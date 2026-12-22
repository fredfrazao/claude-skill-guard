// skill-guard browser scanner: the same checks as review_skill_before_use.py and check_skill_concealment.py,
// run on files you paste or pick. Nothing is sent anywhere: it only reads the bytes it is given.
// Patterns come from skill-guard-patterns.js (generated from the Python scripts); tests/test_web_parity.py
// checks that this file and the Python scripts give the same result on the same skill.
//
// API: SkillGuardScanner.analyze(files) -> Promise<result>; SkillGuardScanner.accepts(path) -> bool (worth reading?)
//   files:  [{ path: "scripts/install.sh", bytes: Uint8Array }]   every file of the skill (images and binaries
//           too: they count in the SHA-256), paths relative to the skill folder, "/" separators
//   result: { sha, files, scripts, signals: [[label, "file:line"]], domains, hits, notes, readNotes, complete,
//             description, allowedTools, whenToUse }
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
  var HIDDEN_ASTRAL = rx(P.hiddenAstral, "g");
  // as_latin(): look-alike Cyrillic and Greek letters as the Latin ones, one for one.
  var LOOKALIKE = new Map(Array.from(P.lookalikeFrom).map(function (ch, i) { return [ch, P.lookalikeTo[i]]; }));
  var LOOKALIKE_RE = new RegExp("[" + P.lookalikeFrom + "]", "g");
  function asLatin(text) { return text.replace(LOOKALIKE_RE, function (ch) { return LOOKALIKE.get(ch); }); }
  var SIGNALS = P.signals.map(function (s) { return { label: s.label, re: rx(s) }; });
  var DOMAIN = rx(P.domain, "g");
  var SAVES = P.saves.map(function (p) { return rx(p, "g"); });
  var RUNS_FILE = P.runsFile.map(function (p) { return rx(p, "g"); });
  var ASSIGNS = P.assigns.map(function (p) { return rx(p, "g"); });
  var VAR = rx(P.var, "g");
  function each(re, text, fn) {
    re.lastIndex = 0;
    var m;
    while ((m = re.exec(text)) !== null) { fn(m); if (m[0].length === 0) re.lastIndex++; }
  }
  function unquote(t) { return t.replace(/^['"]+|['"]+$/g, ""); }
  // _file_key(): the last part of a file named in a command, without quotes; ${f} is $f.
  function fileKey(token) {
    var name = unquote(token).split("${").join("$").split("}").join("").split(/[\/\\]/).pop();
    return name && ["-", ".", "..", "null", "$"].indexOf(name) < 0 && name.charAt(0) !== "-" ? name : null;
  }
  // _keys(): the last parts a file can have, as written and with the file's variables put in.
  function keysOf(token, assigns) {
    var names = [token], todo = [token];
    for (var round = 0; round < 4; round++) {
      var next = [];
      todo.forEach(function (t) {
        var subs = (assigns.get(unquote(t)) || []).slice();
        each(VAR, t, function (m) {
          (assigns.get(m[1]) || []).forEach(function (v) {
            subs.push(t.slice(0, m.index) + unquote(v) + t.slice(m.index + m[0].length));
          });
        });
        subs.forEach(function (n) {
          if (names.indexOf(n) < 0 && names.length < 32) { names.push(n); next.push(n); }
        });
      });
      todo = next;
    }
    var keys = new Set();
    names.forEach(function (n) { var k = fileKey(n); if (k) keys.add(k); });
    return keys;
  }
  // _saves(): what one file saves (first save end per file), and its variables.
  function savesOf(text) {
    var assigns = new Map(), saved = new Map();
    ASSIGNS.forEach(function (re) {
      each(re, text, function (m) {
        if (!assigns.has(m[1])) assigns.set(m[1], []);
        if (assigns.get(m[1]).length < 8) assigns.get(m[1]).push(m[2]);
      });
    });
    SAVES.forEach(function (re) {
      each(re, text, function (m) {
        var end = m.index + m[0].length;
        keysOf(m[1], assigns).forEach(function (k) { if (!saved.has(k) || end < saved.get(k)) saved.set(k, end); });
      });
    });
    return { saved: saved, assigns: assigns };
  }
  // _runs(): where each run starts in one file, and its files.
  function runsOf(text, assigns) {
    var runs = [], cache = new Map();  // a name written many times is expanded once
    RUNS_FILE.forEach(function (re) {
      each(re, text, function (m) {
        if (!cache.has(m[1])) cache.set(m[1], keysOf(m[1], assigns));
        runs.push([m.index + m[0].length - m[1].length, cache.get(m[1])]);
      });
    });
    return runs;
  }
  function fileLike(k) { return k.indexOf(".") >= 0 && k.indexOf("$") < 0; }
  // _first_run(): the first run of a file saved earlier in the same file, or in another file of the skill.
  function firstRun(steps) {
    var where = new Map();
    steps.forEach(function (st, i) {
      st.saved.forEach(function (_, k) {
        if (fileLike(k)) { if (!where.has(k)) where.set(k, new Set()); where.get(k).add(i); }
      });
    });
    for (var i = 0; i < steps.length; i++) {
      var st = steps[i], first = null;
      st.runs.forEach(function (r) {
        var hit = Array.from(r[1]).some(function (k) {
          if (st.saved.has(k) && st.saved.get(k) <= r[0]) return true;
          var w = where.get(k);
          return !!w && (w.size > 1 || !w.has(i));
        });
        if (hit && (first === null || r[0] < first)) first = r[0];
      });
      if (first !== null) return st.shown + ":" + lineAt(st.text, first);
    }
    return null;
  }
  var FIELD_KEY = new RegExp("^(?:" + P.fieldKey.source + ")", P.fieldKey.flags);  // Python re.match
  var JS_WS = new Set(P.jsWhitespace);
  var NAME_OPEN = rx(P.nameOpen, "y");
  var NAME_LINE = new RegExp("^(?:" + P.nameLine.source + ")$", P.nameLine.flags);  // Python fullmatch
  // _blank_name(): the first plain name line of a closed frontmatter, blanked in one pass.
  function blankName(text) {
    NAME_OPEN.lastIndex = 0;
    var m = NAME_OPEN.exec(text);
    if (!m) return text;
    var pos = m[0].length, found = null;
    for (;;) {
      var end = text.indexOf("\n", pos);
      if (end < 0) return text;
      var line = text.slice(pos, end);
      if (line.slice(0, 3) === "---") return found ? text.slice(0, found[0]) + " ".repeat(found[1] - found[0]) + text.slice(found[1]) : text;
      var bare = line.slice(-1) === "\r" ? line.slice(0, -1) : line;
      if (!found && NAME_LINE.test(bare)) found = [pos, pos + bare.length];
      pos = end + 1;
    }
  }
  var TEXT = new Set(P.textSuffixes), CODE = new Set(P.codeSuffixes), SCRIPT = new Set(P.scriptSuffixes);
  var SKIP = new Set(P.skipDirs);
  // Python's \s and str.split() also treat \x1c-\x1f and \x85 as whitespace.
  var WS = /[\s\x1c-\x1f\x85]/g, WS_RUN = /[\s\x1c-\x1f\x85]+/;
  var decoder = new TextDecoder("utf-8", { ignoreBOM: true });  // the BOM is dropped below, as in Python

  // Like decode_kept() in Python: U+FFFD kept, a leading BOM dropped. Used to find the frontmatter.
  var keptDecoder = new TextDecoder("utf-8", { ignoreBOM: true });
  function decodeKept(bytes) {
    var text = keptDecoder.decode(bytes);
    return text.charCodeAt(0) === 0xfeff ? text.slice(1) : text;
  }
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
    var chars = Array.from(text.replace(/[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]/g, "?"));  // code points, as Python counts
    return chars.length <= limit ? chars.join("") : chars.slice(0, limit - 1).join("") + "...";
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

  // The Python hooks prefer the canonical spelling, then choose a case variant by code point.
  function rootSkillFile(files) {
    var matches = files.filter(function (f) { return f.path.indexOf("/") < 0 && f.path.toLowerCase() === "skill.md"; });
    matches.sort(function (a, b) {
      var ac = a.path === "SKILL.md", bc = b.path === "SKILL.md";
      return ac !== bc ? (ac ? -1 : 1) : byCodePoint(a.path, b.path);
    });
    return matches[0] || null;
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
      if (cur === tree && cur.files["SKILL.md"] && !cur.dirs["SKILL.md"]) {  // canonical skill file first
        names = ["SKILL.md"].concat(names.filter(function (n) { return n !== "SKILL.md"; }));
      }
      names.forEach(function (name) {
        if (cur.dirs[name]) stack.push(cur.dirs[name]);
        else out.push(cur.files[name]);
      });
    }
    return out;
  }
  var UNREAD = "unknown (written in a way the guard does not read for sure: check the file)";
  // fm_block() and fm_fields() in check_skill_concealment.py, line for line.
  function fmBlock(head) {
    if (head.slice(0, 3) !== "---") return null;
    var j = 3;
    while (j < head.length && JS_WS.has(head[j])) j++;
    var start = head.lastIndexOf("\n", j - 1) + 1;
    if (start <= 3) return null;
    var end = head.indexOf("---", start);
    return end < 0 ? false : head.slice(start, end);
  }
  // Python's str.strip(): its whitespace, which is not JavaScript's (no BOM, but \x1c-\x1f and \x85).
  var PY_WS = "[\\t\\n\\v\\f\\r\\x1c-\\x1f \\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]";
  var PY_STRIP = new RegExp("^" + PY_WS + "+|" + PY_WS + "+$", "g");
  function pyStrip(s) { return s.replace(PY_STRIP, ""); }
  // _value_over_lines(), _scalar() and their helpers in check_skill_concealment.py.
  var BLOCK_SCALAR = /^[|>](?:[1-9][-+]?|[-+][1-9]?)?$/;
  var COMMENT = /(?:^|[ \t])#/;
  var QUOTED_END = /^[ \t]*(?:[ \t]#.*)?$/;
  var NULLS = ["", "~", "null", "Null", "NULL"];
  function hasComment(value) {  // _has_comment()
    if (value[0] !== "'" && value[0] !== '"') return COMMENT.test(value);
    var q = value[0], i = 1;
    while (i < value.length) {
      if (value[i] === "\\" && q === '"') { i += 2; continue; }
      if (value[i] === q) {
        if (q === "'" && value[i + 1] === "'") { i += 2; continue; }
        return value.slice(i + 1).indexOf("#") >= 0;
      }
      i++;
    }
    return false;
  }
  function uncomment(value) {
    var m = COMMENT.exec(value);
    return m ? value.slice(0, m.index).replace(new RegExp(PY_WS + "+$"), "") : value;
  }
  function allRead(values) { return values.indexOf(undefined) >= 0 ? undefined : values; }
  function flowList(text) {  // _flow()
    var items = [], current = "", quote = "", i = 1;
    while (i < text.length - 1) {
      var ch = text[i];
      if (quote) {
        current += ch;
        if (ch === "\\" && quote === '"') { current += text.slice(i + 1, i + 2); i++; }
        else if (ch === quote) quote = "";
      } else if (ch === "'" || ch === '"') { quote = ch; current += ch; }
      else if ("[]{}".indexOf(ch) >= 0) return undefined;
      else if (ch === ",") { items.push(current); current = ""; }
      else current += ch;
      i++;
    }
    if (quote) return undefined;
    items.push(current);
    return allRead(items.filter(function (x) { return pyStrip(x); }).map(function (x) { return scalar(pyStrip(x)); }));
  }
  function valueOverLines(value, more) {
    var items = more.filter(function (m) { return m[0] !== "#"; });
    if (!value && items.length && items.every(function (m) { return m.indexOf("- ") === 0; }))
      return allRead(items.map(function (m) { return scalar(pyStrip(m.slice(2))); }));
    if (BLOCK_SCALAR.test(uncomment(value))) return more.join(" ");
    if (more.some(function (m) { return m[0] === "#"; })) return undefined;
    var flow = more.join(" ");
    if (!value && flow[0] === "[" && uncomment(flow).slice(-1) === "]") return flowList(uncomment(flow));
    var parts = (value ? [value] : []).concat(more);
    if (parts[0][0] === "'" || parts[0][0] === '"') {
      var joined = parts[0];
      for (var p = 1; p < parts.length; p++) {
        var trail = joined.length - joined.replace(/\\+$/, "").length;
        joined = parts[0][0] === '"' && trail % 2 === 1 ? joined.slice(0, -1) + parts[p] : joined + " " + parts[p];
      }
      return scalar(joined);
    }
    if (value && "*&!".indexOf(value[0]) >= 0 || more.some(function (m) {
      var k = FIELD_KEY.exec(m);
      return (k && k[0].length === m.length) || /^(?:- |[\[{&*!|>])/.test(m);
    })) return undefined;
    var plain = pyStrip(parts.join(" "));
    return COMMENT.test(plain) ? undefined : plain;
  }
  var ESCAPES = { "0": "\0", a: "\x07", b: "\b", t: "\t", "\t": "\t", n: "\n", v: "\v", f: "\f", r: "\r",
    e: "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\", N: "\x85", _: "\xa0", L: "\u2028", P: "\u2029" };
  var HEX = { x: 2, u: 4, U: 8 };
  function has(obj, key) { return Object.prototype.hasOwnProperty.call(obj, key); }
  function scalar(value) {
    if (value && "*&!".indexOf(value[0]) >= 0) return undefined;
    if (value[0] !== "'" && value[0] !== '"') {
      var plain = uncomment(value);
      return NULLS.indexOf(plain) >= 0 ? "" : plain;
    }
    var q = value[0], out = "", i = 1;
    while (i < value.length) {
      var ch = value[i];
      if (ch === q) {
        if (q === "'" && value[i + 1] === "'") { out += "'"; i += 2; continue; }
        return QUOTED_END.test(value.slice(i + 1)) ? out : undefined;
      }
      if (q === "'" || ch !== "\\") { out += ch; i++; continue; }
      var next = value.slice(i + 1, i + 2);
      if (next && has(ESCAPES, next)) { out += ESCAPES[next]; i += 2; }
      else if (next && has(HEX, next)) {
        var digits = value.slice(i + 2, i + 2 + HEX[next]);
        if (digits.length !== HEX[next] || !/^[0-9A-Fa-f]+$/.test(digits)) return undefined;
        var code = parseInt(digits, 16);
        if (code > 0x10ffff || (code >= 0xd800 && code <= 0xdfff)) return undefined;
        out += String.fromCodePoint(code);
        i += 2 + HEX[next];
      } else return undefined;
    }
    return undefined;
  }
  function fmFields(head) {
    var body = fmBlock(head);
    if (body === null) return {};
    if (body === false) return null;
    body = body.replace(/\r\n/g, "\n");
    if (/[\r\x85\u2028\u2029]/.test(body) || /^[ ]*\t/m.test(body)) return null;
    var lines = [], crossedAt = [], afterComment = false;
    body.split("\n").forEach(function (ln) {
      if (ln[0] === "#") afterComment = true;
      else if (pyStrip(ln)) { lines.push(ln); crossedAt.push(afterComment); afterComment = false; }
    });
    if (lines.length && lines[0][0] === " ") return null;
    var out = Object.create(null), i = 0;
    while (i < lines.length) {
      var k = FIELD_KEY.exec(lines[i]);
      if (!k || k[0].length !== lines[i].length || k[2] in out) return null;
      var value = pyStrip(k[3] || ""), more = [], crossed = false;
      i++;
      while (i < lines.length && (lines[i][0] === " " || !value && lines[i].indexOf("- ") === 0)) {
        more.push(pyStrip(lines[i]));
        crossed = crossed || crossedAt[i];
        i++;
      }
      var bare = uncomment(value);
      if (more.length && value && crossed) value = undefined;  // a value begun on the key's line, with a "#" line inside it
      else if (more.length) value = valueOverLines(value, more);
      else if (hasComment(value) && !BLOCK_SCALAR.test(bare)) { /* the whole line, comment included */ }
      else if (BLOCK_SCALAR.test(bare)) value = "";
      else if (bare[0] === "[" && bare.slice(-1) === "]") value = flowList(bare);
      else value = scalar(value);
      out[k[2]] = value;
    }
    return out;
  }
  function frontmatter(files) {
    var md = rootSkillFile(files);
    if (!md) return {};
    var fields = fmFields(decodeKept(md.bytes.subarray(0, 65536)));
    var out = {};
    ["description", "allowed-tools", "when_to_use"].forEach(function (key) {
      var value = fields === null ? UNREAD : (key in fields ? fields[key] : "");
      if (Array.isArray(value)) {
        var items = value.filter(Boolean);
        value = items.slice(0, 50).join(", ") + (items.length > 50 ? " (+" + (items.length - 50) + " more)" : "");
      }
      if (value === undefined) value = UNREAD;
      if (value) out[key] = value;
    });
    return out;
  }

  // Python counts characters where JavaScript counts UTF-16 units, so an emoji would take two places in a
  // bounded gap such as {0,300}. Each one is read as U+FFFF, which no pattern names and which, like an emoji,
  // is not a letter, a space or a line break. Only file:line and ASCII text come out of these searches.
  // One unit per code point, as Python counts. The characters "hides content" flags outside the BMP become
  // U+2064, which it also flags, so they are still found and on the right line.
  function codePoints(text) {
    return text.replace(HIDDEN_ASTRAL, function (m) { return "\u2064".repeat(m.length / 2); })
      .replace(/[\uD800-\uDBFF][\uDC00-\uDFFF]/g, "\uFFFF");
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
      if (f.bytes.length > P.maxFileBytes) notes.push(show(f.path) + " (only its first 1 MB)");
      var text = asLatin(codePoints(decode(raw).normalize("NFKC").replace(NOISE, "")));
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
    var steps = [], chunks = [], scripts = [], signals = [], seen = new Set(), domains = [], seenDomains = new Set(), notes = [], onlyHashed = [];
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
      if (f.bytes.length > P.maxFileBytes) {
        notes.push(shown + " (only its first 1 MB checked)");
        complete = false;
      }
      var text = codePoints(decode(raw).normalize("NFKC"));
      if (f.path === "SKILL.md") text = blankName(text);
      var latin = asLatin(text);
      SIGNALS.forEach(function (s) {
        if (seen.has(s.label)) return;
        var source = s.label === "hides content" ? text : latin;  // before look-alikes become Latin
        var m = s.re.exec(source);
        // Like Python's m.start(1) when the pattern has a group, which always ends the match.
        var at = m && m.length > 1 && m[1] != null ? m.index + m[0].length - m[1].length : m && m.index;
        if (m) { seen.add(s.label); signals.push([s.label, shown + ":" + lineAt(source, at)]); }
      });
      var two = savesOf(latin);
      steps.push({ shown: shown, text: latin, saved: two.saved, assigns: two.assigns });
      DOMAIN.lastIndex = 0;
      var d;
      while ((d = DOMAIN.exec(text)) !== null) {
        var host = d[1].toLowerCase();
        if (!seenDomains.has(host)) { seenDomains.add(host); domains.push(host); }
      }
    }
    if (truncated) notes.push("files after the first 10,000 entries");
    if (!seen.has("runs downloaded or decoded code") && steps.some(function (st) { return st.saved.size > 0; })) {
      steps.forEach(function (st) { st.runs = runsOf(st.text, st.assigns); });  // saved, then run here or elsewhere
      var first = firstRun(steps);
      if (first) { seen.add("runs downloaded or decoded code"); signals.push(["runs downloaded or decoded code", first]); }
    }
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
      description: fm.description || null, allowedTools: fm["allowed-tools"] || null, whenToUse: fm.when_to_use || null,
    };
  }

  return { analyze: analyze, accepts: accepts,
           limits: { maxFileBytes: P.maxFileBytes, maxFiles: P.maxFiles, maxEntries: P.maxEntries, maxHashBytes: P.maxHashBytes } };
});
