import fs from "node:fs";
import path from "node:path";

import { parse as parseSvelte } from "svelte/compiler";
import ts from "typescript";
import { describe, expect, it } from "vitest";

import messageCatalog from "@/i18n/messages.json";

const WEB_ROOT = path.resolve(import.meta.dirname, "..");
const SRC_ROOT = path.join(WEB_ROOT, "src");
const TEMPLATES_ROOT = path.join(WEB_ROOT, "templates");
const EXCLUDED_SRC_PREFIXES: readonly string[] = ["src/generated/", "src/components/ui/"];
const ROOT_CONFIG_FILES: readonly string[] = [
  "eslint.config.js",
  "vite.config.ts",
  "svelte.config.js",
];
const TRIPLE_SLASH_REF_RE = /^\/\/\/\s*<reference\b/;
const MESSAGE_TOKEN_RE = /\{([a-zA-Z0-9_]+)\}/g;
const SCRIPT_TAG_RE = /<script\b[^>]*>([\s\S]*?)<\/script>/gi;

function lineNumberAt(source: string, offset: number): number {
  let line = 1;
  const limit = Math.min(offset, source.length);
  for (let i = 0; i < limit; i += 1) {
    if (source.charCodeAt(i) === 10) {
      line += 1;
    }
  }
  return line;
}

function collectFiles(rootDir: string, baseDir: string): string[] {
  if (!fs.existsSync(rootDir)) {
    return [];
  }
  const results: string[] = [];
  const entries = fs
    .readdirSync(rootDir, { withFileTypes: true })
    .toSorted((a, b) => a.name.localeCompare(b.name));
  for (const entry of entries) {
    const fullPath = path.join(rootDir, entry.name);
    const relPath = path.relative(baseDir, fullPath).split(path.sep).join("/");
    if (entry.isDirectory()) {
      const dirRel = `${relPath}/`;
      if (EXCLUDED_SRC_PREFIXES.some((prefix) => dirRel.startsWith(prefix))) {
        continue;
      }
      results.push(...collectFiles(fullPath, baseDir));
    } else if (entry.isFile()) {
      results.push(fullPath);
    }
  }
  return results;
}

function findTsComments(
  relPath: string,
  source: string,
  lineOffset = 0,
  allowTripleSlash = false,
): string[] {
  const sf = ts.createSourceFile(relPath, source, ts.ScriptTarget.Latest, true);
  const seen = new Set<string>();
  const hits: Array<{ pos: number; message: string }> = [];

  const recordRange = (pos: number, end: number): void => {
    const key = `${pos}:${end}`;
    if (seen.has(key)) {
      return;
    }
    seen.add(key);
    const raw = source.slice(pos, end);
    if (allowTripleSlash && TRIPLE_SLASH_REF_RE.test(raw)) {
      return;
    }
    const line = lineOffset + lineNumberAt(source, pos);
    hits.push({ pos, message: `${relPath}:${line} comment: ${raw.split("\n")[0] ?? raw}` });
  };

  const visit = (node: ts.Node): void => {
    for (const range of ts.getLeadingCommentRanges(source, node.pos) ?? []) {
      recordRange(range.pos, range.end);
    }
    for (const range of ts.getTrailingCommentRanges(source, node.end) ?? []) {
      recordRange(range.pos, range.end);
    }
    for (const child of node.getChildren(sf)) {
      visit(child);
    }
  };

  visit(sf);
  return hits.toSorted((a, b) => a.pos - b.pos).map((hit) => hit.message);
}

function findCssComments(relPath: string, source: string, lineOffset = 0): string[] {
  const violations: string[] = [];
  let quote: string | null = null;
  for (let i = 0; i < source.length; i += 1) {
    const ch = source[i];
    if (quote !== null) {
      if (ch === "\\") {
        i += 1;
      } else if (ch === quote) {
        quote = null;
      }
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
      continue;
    }
    if (ch === "/" && source[i + 1] === "*") {
      const end = source.indexOf("*/", i + 2);
      const sliceEnd = end === -1 ? source.length : end + 2;
      const raw = source.slice(i, sliceEnd);
      const line = lineOffset + lineNumberAt(source, i);
      violations.push(`${relPath}:${line} css comment: ${raw.split("\n")[0] ?? raw}`);
      i = sliceEnd - 1;
    }
  }
  return violations;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function getNumericRange(node: unknown): { start: number; end: number } | null {
  if (!isRecord(node)) {
    return null;
  }
  const start = node["start"];
  const end = node["end"];
  if (typeof start !== "number" || typeof end !== "number") {
    return null;
  }
  return { start, end };
}

function findSvelteComments(relPath: string, source: string): string[] {
  const ast = parseSvelte(source, { modern: true, filename: relPath });
  const violations: string[] = [];

  for (const script of [ast.module, ast.instance]) {
    const range = getNumericRange(script?.content);
    if (!range) {
      continue;
    }
    const content = source.slice(range.start, range.end);
    const lineOffset = lineNumberAt(source, range.start) - 1;
    violations.push(...findTsComments(relPath, content, lineOffset, false));
  }

  if (ast.css) {
    const content = source.slice(ast.css.content.start, ast.css.content.end);
    const lineOffset = lineNumberAt(source, ast.css.content.start) - 1;
    violations.push(...findCssComments(relPath, content, lineOffset));
  }

  const seenOffsets = new Set<number>();
  const walk = (node: unknown): void => {
    if (Array.isArray(node)) {
      for (const item of node) {
        walk(item);
      }
      return;
    }
    if (!isRecord(node)) {
      return;
    }
    if (node["type"] === "Comment" && typeof node["start"] === "number") {
      const start = node["start"];
      if (!seenOffsets.has(start)) {
        seenOffsets.add(start);
        const line = lineNumberAt(source, start);
        const data = typeof node["data"] === "string" ? node["data"].trim() : "";
        violations.push(`${relPath}:${line} html comment: <!-- ${data} -->`);
      }
    }
    for (const key of ["leadingComments", "trailingComments"] as const) {
      const attached = node[key];
      if (!Array.isArray(attached)) {
        continue;
      }
      for (const comment of attached) {
        if (isRecord(comment) && typeof comment["start"] === "number") {
          const start = comment["start"];
          if (!seenOffsets.has(start)) {
            seenOffsets.add(start);
            const line = lineNumberAt(source, start);
            const value = typeof comment["value"] === "string" ? comment["value"].trim() : "";
            violations.push(`${relPath}:${line} expression comment: ${value}`);
          }
        }
      }
    }
    for (const [key, value] of Object.entries(node)) {
      if (key === "leadingComments" || key === "trailingComments") {
        continue;
      }
      walk(value);
    }
  };

  walk(ast.fragment);
  return violations;
}

function findJinjaComments(relPath: string, source: string): string[] {
  const violations: string[] = [];
  for (const [marker, label] of [
    ["{#", "jinja comment"],
    ["<!--", "html comment"],
  ] as const) {
    let idx = source.indexOf(marker);
    while (idx !== -1) {
      const line = lineNumberAt(source, idx);
      violations.push(`${relPath}:${line} ${label}`);
      idx = source.indexOf(marker, idx + marker.length);
    }
  }
  for (const match of source.matchAll(SCRIPT_TAG_RE)) {
    const body = match[1] ?? "";
    const bodyStart = match.index + match[0].indexOf(body);
    const lineOffset = lineNumberAt(source, bodyStart) - 1;
    violations.push(...findTsComments(relPath, body, lineOffset, false));
  }
  return violations;
}

function extractPlaceholders(value: string): string[] {
  const tokens = new Set<string>();
  for (const match of value.matchAll(MESSAGE_TOKEN_RE)) {
    const name = match[1];
    if (name !== undefined) {
      tokens.add(name);
    }
  }
  return [...tokens].toSorted();
}

interface LocalizedPair {
  readonly en: string;
  readonly zhHans: string;
}

function collectLocalizedPairs(value: unknown, prefix = ""): Map<string, LocalizedPair> {
  if (!isRecord(value)) {
    throw new Error(`Expected object in messages.json at ${prefix || "<root>"}`);
  }
  const entries = Object.entries(value);
  if (entries.length === 0) {
    throw new Error(`Empty object in messages.json at ${prefix || "<root>"}`);
  }
  const hasLocaleKey = Object.hasOwn(value, "en") || Object.hasOwn(value, "zh-Hans");
  if (hasLocaleKey) {
    const keys = Object.keys(value).toSorted();
    if (keys.length !== 2 || keys[0] !== "en" || keys[1] !== "zh-Hans") {
      throw new Error(
        `Localized leaf at ${prefix || "<root>"} must have exact keys ["en", "zh-Hans"], got ${JSON.stringify(keys)}`,
      );
    }
    const enVal = value["en"];
    const zhVal = value["zh-Hans"];
    const out = new Map<string, LocalizedPair>();
    if (typeof enVal === "string" && typeof zhVal === "string") {
      out.set(prefix, { en: enVal, zhHans: zhVal });
      return out;
    }
    if (Array.isArray(enVal) && Array.isArray(zhVal)) {
      if (enVal.length === 0 || enVal.length !== zhVal.length) {
        throw new Error(
          `Localized list at ${prefix} must be non-empty with equal length (en=${enVal.length}, zh-Hans=${zhVal.length})`,
        );
      }
      for (let i = 0; i < enVal.length; i += 1) {
        const enItem: unknown = enVal[i];
        const zhItem: unknown = zhVal[i];
        if (typeof enItem !== "string" || typeof zhItem !== "string") {
          throw new Error(`Localized list item must be string at ${prefix}[${i}]`);
        }
        out.set(`${prefix}[${i}]`, { en: enItem, zhHans: zhItem });
      }
      return out;
    }
    throw new Error(`Mismatched or unsupported localized leaf types at ${prefix}`);
  }
  const out = new Map<string, LocalizedPair>();
  for (const [key, nested] of entries) {
    const nextPrefix = prefix ? `${prefix}.${key}` : key;
    for (const [leafKey, pair] of collectLocalizedPairs(nested, nextPrefix)) {
      out.set(leafKey, pair);
    }
  }
  return out;
}

describe("web architecture", () => {
  it("forbids comments in web source, config, and template files", () => {
    const targets: string[] = [
      ...collectFiles(SRC_ROOT, WEB_ROOT),
      ...collectFiles(TEMPLATES_ROOT, WEB_ROOT),
      ...ROOT_CONFIG_FILES.map((name) => path.join(WEB_ROOT, name)).filter((p) => fs.existsSync(p)),
    ];
    expect(targets.length).toBeGreaterThan(0);

    const violations: string[] = [];
    for (const filePath of targets) {
      const relPath = path.relative(WEB_ROOT, filePath).split(path.sep).join("/");
      const source = fs.readFileSync(filePath, "utf8");
      if (relPath.endsWith(".svelte")) {
        violations.push(...findSvelteComments(relPath, source));
      } else if (
        relPath.endsWith(".ts") ||
        relPath.endsWith(".mts") ||
        relPath.endsWith(".js") ||
        relPath.endsWith(".mjs")
      ) {
        violations.push(...findTsComments(relPath, source, 0, relPath.endsWith(".d.ts")));
      } else if (relPath.endsWith(".css")) {
        violations.push(...findCssComments(relPath, source));
      } else if (relPath.endsWith(".j2")) {
        violations.push(...findJinjaComments(relPath, source));
      }
    }

    expect(violations).toEqual([]);
  });

  it("detects comments accurately without flagging strings or regexes", () => {
    const cleanTs = [
      'const url = "https://example.com/*not-a-comment*/";',
      "const re = /https?:\\/\\/foo\\/\\*bar/;",
      "const tpl = `// also not a comment`;",
    ].join("\n");
    expect(findTsComments("sample.ts", cleanTs)).toEqual([]);
    expect(
      findTsComments("sample.d.ts", '/// <reference types="vite/client" />\n', 0, true),
    ).toEqual([]);
    expect(findTsComments("sample.ts", "// forbidden\nconst x = 1;")).toHaveLength(1);

    const svelteWithComments = [
      '<script lang="ts">',
      "// script comment",
      "const x = 1;",
      "</script>",
      "<!-- html comment -->",
      "<div>{/* expr comment */ x}</div>",
      "<style>/* css comment */ div { color: red; }</style>",
    ].join("\n");
    expect(findSvelteComments("Sample.svelte", svelteWithComments)).toHaveLength(4);

    expect(findCssComments("a.css", 'a::after { content: "/* keep */"; }')).toEqual([]);
    expect(findCssComments("a.css", "/* ban */ a { color: red; }")).toHaveLength(1);

    expect(
      findJinjaComments("a.j2", "{# ban #}<!-- ban --><script>// ban\n</script>"),
    ).toHaveLength(3);
  });

  it("keeps messages.json localized leaves non-empty with matching placeholders", () => {
    const pairs = collectLocalizedPairs(messageCatalog);
    expect(pairs.size).toBeGreaterThan(0);

    for (const [key, pair] of pairs) {
      expect(pair.en.trim().length, `empty en i18n value at ${key}`).toBeGreaterThan(0);
      expect(pair.zhHans.trim().length, `empty zh-Hans i18n value at ${key}`).toBeGreaterThan(0);
      expect(extractPlaceholders(pair.zhHans), `placeholder mismatch at ${key}`).toEqual(
        extractPlaceholders(pair.en),
      );
    }
  });
});
